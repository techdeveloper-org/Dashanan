"""Streamable HTTP transport for the Dashanan MCP server (stdlib only).

One endpoint, ``POST /mcp``, accepts a single JSON-RPC 2.0 message and replies
with ``application/json`` (or ``202 Accepted`` with an empty body for
notifications). ``GET /mcp`` answers 405 because this minimal transport does
not open a server-initiated event stream. A parsed error returns HTTP 400 with
a JSON-RPC ``-32700`` envelope; bodies over the cap return 413.
"""

from __future__ import annotations

import json
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_BODY_BYTES = 1_048_576
MCP_PATH = "/mcp"


class MCPHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying one MCP handler and its session id."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], mcp: Any, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        """Store the MCP handler and body cap on the server instance."""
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

    def _send_json(self, status: int, payload: dict[str, Any] | None) -> None:
        """Send one JSON response (or an empty body when payload is None)."""
        if payload is None:
            self.send_response(status)
            self.send_header("Mcp-Session-Id", self.server.session_id)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", self.server.session_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        """Handle one JSON-RPC message posted to /mcp."""
        if self.path.split("?", 1)[0].rstrip("/") != MCP_PATH:
            self._send_json(404, {"error": {"code": -32600, "message": "not found"}})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > self.server.max_body_bytes:
            # Drain the declared body in chunks before answering so the client
            # finishes writing and reads the 413 instead of hitting a reset.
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
            message = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json(
                400,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
            )
            return
        response = self.server.mcp.handle(message)
        if response is None:
            self._send_json(202, None)
            return
        self._send_json(200, response)

    def do_GET(self) -> None:
        """Reject GET: this transport opens no server-initiated stream."""
        if self.path.split("?", 1)[0].rstrip("/") != MCP_PATH:
            self._send_json(404, {"error": {"code": -32600, "message": "not found"}})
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
    """Create (but do not start) the Streamable HTTP server for one MCP handler.

    Args:
        mcp: Configured `DashananMCPServer`.
        host: Bind address.
        port: Bind port; 0 picks an ephemeral port.

    Returns:
        MCPHTTPServer: Server ready for ``serve_forever()`` or a thread.
    """
    return MCPHTTPServer((host, port), mcp)


def serve_http(mcp: Any, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the MCP handler over Streamable HTTP until interrupted."""
    server = build_http_server(mcp, host=host, port=port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
