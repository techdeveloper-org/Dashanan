"""Streamable HTTP transport for the Dashanan MCP server (stdlib only).

Endpoint: ``/mcp``.

- ``POST /mcp`` accepts a single JSON-RPC 2.0 message or a batch array. The
  response is ``application/json`` (or ``202 Accepted`` with an empty body when
  every message was a notification). Oversized declared bodies are drained and
  answered with 413; malformed JSON with 400 (-32700).
- Sessions: every ``initialize`` request allocates a fresh ``Mcp-Session-Id``
  bound to one tenant and one MCP handler; concurrent clients no longer share
  one global session. Subsequent requests must echo the header (missing ->
  400, unknown -> 404); ``DELETE /mcp`` ends that session only.
- Multi-tenant shared server: when several tenant ids are allowed, the optional
  ``X-Dashanan-Tenant`` header selects the tenant on ``initialize`` (unknown
  tenant -> 403). Later requests with a header that does not match the
  session's tenant get 403.
- DNS-rebinding protection: a request carrying an ``Origin`` header must be a
  loopback origin (localhost/127.0.0.1/::1), otherwise 403.
- ``Accept`` validation: when the header is present it must allow
  ``application/json`` (or ``text/event-stream``/``*/*``), otherwise 406.
- ``GET /mcp`` answers 405 (no server-initiated event stream in this minimal
  transport).
"""

from __future__ import annotations

import json
import ssl
import threading
import uuid
from collections.abc import Callable, Sequence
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
    """ThreadingHTTPServer managing per-client MCP sessions across tenants."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        mcp: Any,
        max_body_bytes: int = MAX_BODY_BYTES,
        tenant_ids: Sequence[str] | None = None,
        token_validator: Callable[[str], str | None] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        """Store the primary handler, body cap, tenant allowlist, auth and TLS context."""
        super().__init__(address, _MCPRequestHandler)
        if ssl_context is not None:
            self.socket = ssl_context.wrap_socket(self.socket, server_side=True)
        self.mcp = mcp
        self.max_body_bytes = max_body_bytes
        self.token_validator = token_validator
        self.session_id = uuid.uuid4().hex
        self.default_tenant = str(getattr(mcp, "tenant_id", "default"))
        self._explicit_tenants = bool(tenant_ids)
        self._tenant_factories: dict[str, Callable[[], Any]] = {}
        if tenant_ids:
            for tenant in [self.default_tenant, *tenant_ids]:
                if tenant and tenant not in self._tenant_factories:

                    def _clone(tenant_name: str = tenant) -> Any:
                        return mcp.clone(tenant_name)

                    self._tenant_factories[tenant] = _clone
        self._tenant_servers: dict[str, Any] = {self.default_tenant: mcp}
        self._sessions: dict[str, tuple[str, Any]] = {}
        self._sessions_lock = threading.Lock()

    def tenant_allowed(self, tenant: str) -> bool:
        """Return True when this server may serve ``tenant``."""
        if not tenant.strip():
            return False
        if self.token_validator is not None and not self._explicit_tenants:
            return True
        if not self._tenant_factories:
            return tenant == self.default_tenant
        return tenant in self._tenant_factories or tenant == self.default_tenant

    def server_for_tenant(self, tenant: str) -> Any | None:
        """Return the MCP handler for ``tenant``, or None when not allowed."""
        if not self.tenant_allowed(tenant):
            return None
        with self._sessions_lock:
            existing = self._tenant_servers.get(tenant)
            if existing is not None:
                return existing
            factory = self._tenant_factories.get(tenant)
            if factory is None:
                if self.token_validator is not None and not self._explicit_tenants:
                    created = self.mcp.clone(tenant)
                    self._tenant_servers[tenant] = created
                    return created
                return None
            created = factory()
            self._tenant_servers[tenant] = created
            return created

    def register_session(self, tenant: str, mcp: Any) -> str:
        """Bind a fresh session id to one tenant and MCP handler."""
        session_id = uuid.uuid4().hex
        with self._sessions_lock:
            self._sessions[session_id] = (tenant, mcp)
            self.session_id = session_id
        return session_id

    def get_session(self, session_id: str) -> tuple[str, Any] | None:
        """Return ``(tenant, mcp)`` for a live session id, or None."""
        with self._sessions_lock:
            return self._sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        """End one session; return False when the session id is unknown."""
        with self._sessions_lock:
            return self._sessions.pop(session_id, None) is not None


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
        session_id: str | None = None,
    ) -> None:
        """Send one JSON response (or an empty body when payload is None)."""
        header_value = session_id or self.server.session_id
        if payload is None:
            self.send_response(status)
            if include_session:
                self.send_header("Mcp-Session-Id", header_value)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if include_session:
            self.send_header("Mcp-Session-Id", header_value)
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

    def _authenticate(self) -> tuple[bool, str | None]:
        """Validate bearer auth when configured; return (ok, token tenant)."""
        if self.server.token_validator is None:
            return True, None
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        tenant = self.server.token_validator(token) if token else None
        if tenant is None:
            if self.command == "POST":
                self._drain_declared_body()
            self._send_json(
                401,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "unauthorized"},
                },
            )
            return False, None
        return True, tenant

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
        authenticated, token_tenant = self._authenticate()
        if not authenticated:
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
        has_initialize = any(
            isinstance(message, dict) and message.get("method") == "initialize"
            for message in messages
        )
        requested_tenant = (self.headers.get("X-Dashanan-Tenant") or "").strip() or None
        session_id: str
        if has_initialize:
            if token_tenant is not None:
                if requested_tenant is not None and requested_tenant != token_tenant:
                    self._send_json(
                        403,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": "tenant header does not match token tenant",
                            },
                        },
                    )
                    return
                tenant = token_tenant
            else:
                tenant = requested_tenant or self.server.default_tenant
            mcp_server = self.server.server_for_tenant(tenant)
            if mcp_server is None:
                self._send_json(
                    403,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "tenant not allowed"},
                    },
                )
                return
            session_id = self.server.register_session(tenant, mcp_server)
        else:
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
                return
            entry = self.server.get_session(provided)
            if entry is None:
                self._send_json(
                    404,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Unknown Mcp-Session-Id"},
                    },
                )
                return
            tenant, mcp_server = entry
            if token_tenant is not None and token_tenant != tenant:
                self._send_json(
                    403,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": "token tenant does not match session",
                        },
                    },
                )
                return
            if requested_tenant is not None and requested_tenant != tenant:
                self._send_json(
                    403,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "tenant does not match session"},
                    },
                )
                return
            session_id = provided
        responses = []
        for message in messages:
            response = mcp_server.handle(message)
            if response is not None:
                responses.append(response)
        if not responses:
            self._send_json(202, None, include_session=True, session_id=session_id)
            return
        if isinstance(parsed, list):
            self._send_json(200, responses, include_session=True, session_id=session_id)
        else:
            self._send_json(200, responses[0], include_session=True, session_id=session_id)

    def do_DELETE(self) -> None:
        """Terminate one MCP session; other sessions stay alive."""
        if not self._path_ok() or not self._check_origin():
            return
        authenticated, token_tenant = self._authenticate()
        if not authenticated:
            return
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
            return
        entry = self.server.get_session(provided)
        if entry is None:
            self._send_json(
                404,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Unknown Mcp-Session-Id"},
                },
            )
            return
        tenant, _mcp = entry
        if token_tenant is not None and token_tenant != tenant:
            self._send_json(
                403,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "token tenant does not match session"},
                },
            )
            return
        requested_tenant = (self.headers.get("X-Dashanan-Tenant") or "").strip() or None
        if requested_tenant is not None and requested_tenant != tenant:
            self._send_json(
                403,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "tenant does not match session"},
                },
            )
            return
        self.server.delete_session(provided)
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
    mcp: Any,
    host: str = "127.0.0.1",
    port: int = 8765,
    tenant_ids: Sequence[str] | None = None,
    token_validator: Callable[[str], str | None] | None = None,
    ssl_context: ssl.SSLContext | None = None,
) -> MCPHTTPServer:
    """Create (but do not start) the Streamable HTTP server for one MCP handler."""
    return MCPHTTPServer(
        (host, port),
        mcp,
        tenant_ids=tenant_ids,
        token_validator=token_validator,
        ssl_context=ssl_context,
    )


def serve_http(
    mcp: Any,
    host: str = "127.0.0.1",
    port: int = 8765,
    tenant_ids: Sequence[str] | None = None,
    token_validator: Callable[[str], str | None] | None = None,
    ssl_context: ssl.SSLContext | None = None,
) -> None:
    """Serve the MCP handler over Streamable HTTP until interrupted."""
    server = build_http_server(
        mcp,
        host=host,
        port=port,
        tenant_ids=tenant_ids,
        token_validator=token_validator,
        ssl_context=ssl_context,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
