"""Streamable HTTP transport compliance tests for the MCP server."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from dashanan.api.composition import build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.mcp.http_transport import MCPHTTPServer, build_http_server
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _LocalProvider:
    """Local embedding double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed 4-d vector."""
        return (0.25, 0.5, 0.75, 1.0)


@pytest.fixture
def http_server(tmp_path: Path) -> Iterator[tuple[str, DashananMCPServer, MCPHTTPServer]]:
    """Run one MCP HTTP server on an ephemeral port and yield (base_url, mcp, server)."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    mcp = DashananMCPServer(
        ctx, tenant_id="tenant-http", audit_logger=AuditLogger(path=str(tmp_path / "a.jsonl"))
    )
    server: MCPHTTPServer = build_http_server(mcp, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", mcp, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _post(
    base: str,
    payload: dict[str, Any] | list[Any] | bytes,
    *,
    session: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    """POST one JSON-RPC message/batch; return status, headers and parsed body."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request_headers = {"Content-Type": "application/json"}
    if session is not None:
        request_headers["Mcp-Session-Id"] = session
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        base + "/mcp", data=data, headers=request_headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
        response_headers = {k.lower(): v for k, v in response.headers.items()}
        return response.status, response_headers, (json.loads(raw) if raw else None)


def _initialize(base: str) -> str:
    """Initialize a session and return its Mcp-Session-Id."""
    status, headers, body = _post(
        base,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
    )
    assert status == 200 and body is not None
    session = headers.get("mcp-session-id")
    assert session
    assert body["result"]["serverInfo"]["name"] == "dashanan-memory"
    notification_status, _headers, notification_body = _post(
        base, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session
    )
    assert notification_status == 202 and notification_body is None
    return session


def test_http_initialize_then_tools_list_returns_tools(http_server: Any) -> None:
    """initialize + notifications/initialized + tools/list work over HTTP."""
    base, _mcp, _server = http_server
    session = _initialize(base)
    status, _headers, body = _post(base, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session=session)
    assert status == 200 and body is not None and len(body["result"]["tools"]) == 4


def test_http_tool_call_remembers_and_recalls(http_server: Any) -> None:
    """memory_remember works through HTTP."""
    base, _mcp, _server = http_server
    session = _initialize(base)
    status, _headers, body = _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "The launch code is cobalt"}},
        },
        session=session,
    )
    assert status == 200 and body is not None
    payload = json.loads(body["result"]["content"][0]["text"])
    assert payload["indexed"] is True


def test_http_requests_without_session_id_are_rejected(http_server: Any) -> None:
    """A non-initialize request without Mcp-Session-Id gets 400."""
    base, _mcp, _server = http_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(base, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert excinfo.value.code == 400
    body = json.loads(excinfo.value.read())
    assert "Mcp-Session-Id" in body["error"]["message"]


def test_http_unknown_session_id_returns_404(http_server: Any) -> None:
    """A stale or wrong Mcp-Session-Id gets 404."""
    base, _mcp, _server = http_server
    _initialize(base)
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(base, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session="not-a-session")
    assert excinfo.value.code == 404


def test_http_delete_terminates_session(http_server: Any) -> None:
    """DELETE /mcp ends the session; reusing the old id afterwards gets 404."""
    base, _mcp, _server = http_server
    session = _initialize(base)
    request = urllib.request.Request(
        base + "/mcp", headers={"Mcp-Session-Id": session}, method="DELETE"
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 200
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(base, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, session=session)
    assert excinfo.value.code == 404


def test_http_rejects_non_loopback_origin(http_server: Any) -> None:
    """DNS-rebinding guard: a foreign Origin header gets 403."""
    base, _mcp, _server = http_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            base,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Origin": "https://evil.example"},
        )
    assert excinfo.value.code == 403
    status, _headers, _body = _post(
        base,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers={"Origin": "http://localhost:3000"},
    )
    assert status == 200


def test_http_rejects_unacceptable_accept_header(http_server: Any) -> None:
    """Accept must allow JSON; a text-only Accept gets 406."""
    base, _mcp, _server = http_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            base,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Accept": "text/plain"},
        )
    assert excinfo.value.code == 406
    status, _headers, _body = _post(
        base,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert status == 200


def test_http_jsonrpc_batch_returns_response_array(http_server: Any) -> None:
    """A batch of JSON-RPC requests returns an array of responses in order."""
    base, _mcp, _server = http_server
    session = _initialize(base)
    status, _headers, body = _post(
        base,
        [
            {"jsonrpc": "2.0", "id": 10, "method": "ping"},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/list"},
        ],
        session=session,
    )
    assert status == 200
    assert isinstance(body, list) and len(body) == 2
    assert [entry["id"] for entry in body] == [10, 11]
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(base, [], session=session)
    assert excinfo.value.code == 400


def test_http_get_returns_405_with_allow_header(http_server: Any) -> None:
    """GET /mcp is rejected with 405 because no server-initiated stream exists."""
    base, _mcp, _server = http_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(base + "/mcp", timeout=5)
    assert excinfo.value.code == 405
    assert excinfo.value.headers.get("Allow") == "POST"


def test_http_bad_json_returns_400_parse_error(http_server: Any) -> None:
    """Malformed JSON maps to HTTP 400 with a -32700 JSON-RPC error."""
    base, _mcp, _server = http_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(base, b"not json")
    assert excinfo.value.code == 400
    body = json.loads(excinfo.value.read())
    assert body["error"]["code"] == -32700


def test_http_oversized_body_returns_413(http_server: Any) -> None:
    """A body over the cap returns HTTP 413."""
    base, _mcp, server = http_server
    original = server.max_body_bytes
    server.max_body_bytes = 32
    try:
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            _post(base, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"big": "x" * 200}})
        assert excinfo.value.code == 413
    finally:
        server.max_body_bytes = original
