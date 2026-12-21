"""Streamable HTTP transport for the Dashanan MCP server (stdlib only).

Endpoint: ``/mcp``.

- ``POST /mcp`` accepts a single JSON-RPC 2.0 message or a batch array. The
  response is ``application/json`` (or ``202 Accepted`` with an empty body when
  every message was a notification). Oversized declared bodies are drained and
  answered with 413; malformed JSON with 400 (-32700).
- Session: ``initialize`` returns an ``Mcp-Session-Id`` header; every other
  request must echo that header (missing -> 400, unknown -> 404). ``DELETE
  /mcp`` ends the session (200), after which the old id is rejected.
- DNS-rebinding protection: a request carrying an ``Origin`` header must be a
  loopback origin (localhost/127.0.0.1/::1), otherwise 403.
- ``Accept`` validation: when the header is present it must allow
  ``application/json`` (or ``text/event-stream``/``*/*``), otherwise 406.
- ``GET /mcp`` answers 405 (no server-initiated event stream in this minimal
  transport).
"""

from __future__ import annotations

import json
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

MAX_BODY_BYTES = 1_048_576
MCP_PATH = "/mcp"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def _origin_allowed(origin: str | None) -> bool:
    """Allow missing Origin or a loopback Origin only (DNS-rebinding guard)."""
    if not origin:
        return True
    host = (urlparse(origin).hostname or "").lower()
    return host in _LOOPBACK_HOSTS


def _accept_allowed(accept: str | None) -> bool:
    """When an Accept header is sent it must allow JSON or event-stream."""
    if not accept:
        return True
    lowered = accept.lower()
    return any(
        token in lowered
        for token in ("application/json", "text/event-stream", "*/*", "application/*")
    )


class MCPHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying one MCP handler and its session id."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self, address: tuple[str, int], mcp: Any, max_body_bytes: int = MAX_BODY_BYTES
    ) -> None:
        """Store the MCP handler, body cap and active session id."""
        super().__init__(address, _MCPRequestHandler)
        self.mcp = mcp
        self.max_body_bytes = max_body_bytes
        self.session_id = uuid.uuid4().hex


class _MCPRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler delegating JSON-RPC messages to the MCP server."""

    server: MCPHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        """Silence default stderr access logs (audit logging is separate)."""
        return

    def _send_json(
        self,
        status: int,
        payload: Any | None,
        *,
        include_session: bool = False,
    ) -> None:
        """Send one JSON response (or an empty body when payload is None)."""
        if payload is None:
            self.send_response(status)
            if include_session:
                self.send_header("Mcp-Session-Id", self.server.session_id)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if include_session:
            self.send_header("Mcp-Session-Id", self.server.session_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drain_declared_body(self) -> None:
        """Discard a declared request body so the client reads the error response."""
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            remaining = 0
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _check_origin(self) -> bool:
        """Reject non-loopback Origin headers; return False after answering 403."""
        if _origin_allowed(self.headers.get("Origin")):
            return True
        if self.command == "POST":
            self._drain_declared_body()
        self._send_json(403, {"error": {"code": -32600, "message": "origin not allowed"}})
        return False

    def _check_session(self, messages: list[Any]) -> bool:
        """Validate Mcp-Session-Id for non-initialize requests."""
        has_initialize = any(
            isinstance(message, dict) and message.get("method") == "initialize"
            for message in messages
        )
        if has_initialize:
            return True
        provided = self.headers.get("Mcp-Session-Id")
        if not provided:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Missing Mcp-Session-Id header"},
                },
            )
            return False
        if provided != self.server.session_id:
            self._send_json(
                404,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Unknown Mcp-Session-Id"},
                },
            )
            return False
        return True

    def _path_ok(self) -> bool:
        """True when the request targets /mcp."""
        if self.path.split("?", 1)[0].rstrip("/") != MCP_PATH:
            if self.command == "POST":
                self._drain_declared_body()
            self._send_json(404, {"error": {"code": -32600, "message": "not found"}})
            return False
        return True

    def do_POST(self) -> None:
        """Handle one JSON-RPC message or batch posted to /mcp."""
        if not self._path_ok() or not self._check_origin():
            return
        if not _accept_allowed(self.headers.get("Accept")):
            self._drain_declared_body()
            self._send_json(
                406, {"error": {"code": -32600, "message": "Accept must allow application/json"}}
            )
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > self.server.max_body_bytes:
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            self._send_json(413, {"error": {"code": -32600, "message": "request body too large"}})
            return
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
            )
            return
        messages = parsed if isinstance(parsed, list) else [parsed]
        if not messages:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Empty JSON-RPC batch"},
                },
            )
            return
        if not self._check_session(messages):
            return
        responses = []
        for message in messages:
            response = self.server.mcp.handle(message)
            if response is not None:
                responses.append(response)
        if not responses:
            self._send_json(202, None, include_session=True)
            return
        if isinstance(parsed, list):
            self._send_json(200, responses, include_session=True)
        else:
            self._send_json(200, responses[0], include_session=True)

    def do_DELETE(self) -> None:
        """Terminate the current MCP session (old session id becomes invalid)."""
        if not self._path_ok() or not self._check_origin():
            return
        provided = self.headers.get("Mcp-Session-Id")
        if provided != self.server.session_id:
            self._send_json(404, {"error": {"code": -32600, "message": "Unknown Mcp-Session-Id"}})
            return
        self.server.session_id = uuid.uuid4().hex
        self._send_json(200, None)

    def do_GET(self) -> None:
        """Reject GET: this transport opens no server-initiated stream."""
        if not self._path_ok() or not self._check_origin():
            return
        body = json.dumps({"error": {"code": -32600, "message": "use POST /mcp"}}).encode("utf-8")
        self.send_response(405)
        self.send_header("Allow", "POST")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def build_http_server(
    mcp: Any, host: str = "127.0.0.1", port: int = 8765
) -> MCPHTTPServer:
    """Create (but do not start) the Streamable HTTP server for one MCP handler."""
    return MCPHTTPServer((host, port), mcp)


def serve_http(mcp: Any, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the MCP handler over Streamable HTTP until interrupted."""
    server = build_http_server(mcp, host=host, port=port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
