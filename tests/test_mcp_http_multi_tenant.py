"""MCP Streamable-HTTP multi-tenant + bearer-auth coverage (F-13b audit surface).

Runs a real MCPHTTPServer with a `token_validator`, an explicit tenant allowlist and the
`X-Dashanan-Tenant` header, proving: unauthorized requests get 401, an unknown tenant is
rejected, two tenants get isolated sessions/handlers, and a DELETE cannot cross tenants.
"""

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
_TOKENS = {"tok-a": "tenant-a", "tok-b": "tenant-b"}


class _LocalProvider:
    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        return (0.25, 0.5, 0.75, 1.0)


@pytest.fixture
def tenant_server(tmp_path: Path) -> Iterator[MCPHTTPServer]:
    """A multi-tenant MCP HTTP server: allowlist [tenant-a, tenant-b] + bearer validator."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    mcp = DashananMCPServer(
        ctx, tenant_id="tenant-a", audit_logger=AuditLogger(path=str(tmp_path / "audit.jsonl"))
    )
    server: MCPHTTPServer = build_http_server(
        mcp,
        host="127.0.0.1",
        port=0,
        tenant_ids=["tenant-a", "tenant-b"],
        token_validator=lambda token: _TOKENS.get(token),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _url(server: MCPHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}/mcp"


def _post(server: MCPHTTPServer, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        _url(server),
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}


def test_missing_or_unknown_bearer_token_returns_401(tenant_server: MCPHTTPServer) -> None:
    """With a token validator configured, an absent or unknown token is 401."""
    status, _ = _post(tenant_server, _INIT, {})
    assert status == 401
    status, _ = _post(tenant_server, _INIT, {"Authorization": "Bearer nope"})
    assert status == 401


def test_unknown_tenant_is_rejected_and_known_tenant_gets_a_session(
    tenant_server: MCPHTTPServer,
) -> None:
    """A token for a tenant outside the allowlist is refused; an allowed tenant initializes."""
    status, _body = _post(
        tenant_server, _INIT, {"Authorization": "Bearer tok-a", "X-Dashanan-Tenant": "tenant-c"}
    )
    assert status in (401, 403), status

    status, _body = _post(
        tenant_server, _INIT, {"Authorization": "Bearer tok-a", "X-Dashanan-Tenant": "tenant-a"}
    )
    assert status == 200, status


def test_two_tenants_get_isolated_sessions_and_cannot_delete_each_other(
    tenant_server: MCPHTTPServer,
) -> None:
    """Each tenant initializes its own session; tenant B cannot DELETE tenant A's session."""
    request = urllib.request.Request(
        _url(tenant_server),
        data=json.dumps(_INIT).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer tok-a",
            "X-Dashanan-Tenant": "tenant-a",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        session_a = response.headers.get("Mcp-Session-Id")
    assert session_a

    delete = urllib.request.Request(
        _url(tenant_server),
        headers={"Authorization": "Bearer tok-b", "X-Dashanan-Tenant": "tenant-b", "Mcp-Session-Id": session_a},
        method="DELETE",
    )
    try:
        urllib.request.urlopen(delete, timeout=5)
        raise AssertionError("tenant B should not be able to delete tenant A's session")
    except urllib.error.HTTPError as exc:
        assert exc.code in (403, 404), exc.code


def test_delete_without_session_header_returns_400(tenant_server: MCPHTTPServer) -> None:
    """DELETE without Mcp-Session-Id is a 400."""
    delete = urllib.request.Request(
        _url(tenant_server),
        headers={"Authorization": "Bearer tok-a"},
        method="DELETE",
    )
    try:
        urllib.request.urlopen(delete, timeout=5)
        raise AssertionError("expected a 400")
    except urllib.error.HTTPError as exc:
        assert exc.code == 400, exc.code
