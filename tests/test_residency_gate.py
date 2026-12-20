"""Tests for the DPDP residency gate on outbound embedding calls (Phase 6)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.residency_gate import embedding_allowed
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT_ID = "tenant-a"


class _LocalProvider:
    """Provider double that declares itself loopback-local."""

    model_id = "local-embed"
    is_local = True

    def __init__(self) -> None:
        self.calls = 0

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Count calls and return a fixed vector."""
        self.calls += 1
        return (0.5, 0.5, 0.5, 0.5)


class _RemoteProvider:
    """Provider double whose endpoint is not loopback."""

    model_id = "remote-embed"
    is_local = False

    def __init__(self) -> None:
        self.calls = 0

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Count calls and return a fixed vector."""
        self.calls += 1
        return (0.5, 0.5, 0.5, 0.5)


class _UnknownLocalityProvider:
    """Provider double that does not declare is_local at all."""

    model_id = "unknown-embed"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed vector."""
        return (0.5, 0.5, 0.5, 0.5)


def _token(scope: str, *, tenant_id: str = _TENANT_ID) -> str:
    """Sign a test JWT with the given scope."""
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant_id, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, *, tenant_id: str = _TENANT_ID) -> dict[str, str]:
    """Build the Authorization header for a scope and tenant."""
    return {"Authorization": f"Bearer {_token(scope, tenant_id=tenant_id)}"}


def _ctx(provider: object) -> object:
    """Build Shape A context bound to an embedding provider."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def test_local_provider_is_allowed_for_every_residency() -> None:
    """A loopback-local provider passes the gate regardless of tenant policy."""
    local = _LocalProvider()
    for residency in (None, "in-region", "global", "unknown"):
        assert embedding_allowed(provider=local, embedding_residency=residency) is True


def test_remote_provider_is_denied_for_in_region_and_unknown() -> None:
    """A non-local provider fails closed for in-region and unknown tenants."""
    remote = _RemoteProvider()
    for residency in (None, "", "in-region", "IN-REGION", "eu", "unknown"):
        assert embedding_allowed(provider=remote, embedding_residency=residency) is False


def test_remote_provider_is_allowed_for_global_tenant() -> None:
    """Only a tenant with explicit global residency may reach a remote provider."""
    assert embedding_allowed(provider=_RemoteProvider(), embedding_residency="global") is True
    assert embedding_allowed(provider=_RemoteProvider(), embedding_residency=" Global ") is True


def test_provider_without_locality_flag_fails_closed() -> None:
    """A provider missing is_local is treated as remote (deny by default)."""
    provider = _UnknownLocalityProvider()
    assert embedding_allowed(provider=provider, embedding_residency="in-region") is False
    assert embedding_allowed(provider=provider, embedding_residency=None) is False
    assert embedding_allowed(provider=provider, embedding_residency="global") is True


def test_mcp_remember_skips_indexing_for_remote_provider_without_registry() -> None:
    """MCP has no tenant residency record, so a remote provider is denied indexing."""
    import json

    remote = _RemoteProvider()
    server = DashananMCPServer(_ctx(remote), tenant_id="t-mcp")
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "secret note"}},
        }
    )
    assert response is not None
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["indexed"] is False
    assert remote.calls == 0


def test_mcp_remember_indexes_with_local_provider() -> None:
    """A local provider still indexes under the gate."""
    import json

    local = _LocalProvider()
    server = DashananMCPServer(_ctx(local), tenant_id="t-mcp")
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "local note"}},
        }
    )
    assert response is not None
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["indexed"] is True
    assert local.calls == 1


def _write(client: TestClient, *, tenant_id: str = _TENANT_ID) -> int:
    """POST one episodic item; return the status code."""
    response = client.post(
        "/memory/write",
        json={
            "session_id": f"s-{uuid.uuid4().hex[:8]}",
            "content": {"text": "residency gate probe", "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={
            **_auth("memory:write", tenant_id=tenant_id),
            "Idempotency-Key": str(uuid.uuid4()),
        },
    )
    return response.status_code


def test_api_write_denies_remote_embedding_for_unregistered_tenant() -> None:
    """Unregistered tenant (in-region default) never calls a remote provider."""
    remote = _RemoteProvider()
    app = create_app(_ctx(remote))
    with TestClient(app) as client:
        assert _write(client) == 202
    assert remote.calls == 0


def test_api_write_allows_remote_embedding_for_global_tenant() -> None:
    """After PATCH to global residency, the same write calls the remote provider."""
    remote = _RemoteProvider()
    app = create_app(_ctx(remote))
    with TestClient(app) as client:
        created = client.post(
            "/tenants",
            json={"display_name": "Tenant A", "embedding_residency": "in-region"},
            headers=_auth("admin:tenants"),
        )
        assert created.status_code in (200, 201), created.text
        created_json = created.json()
        tenant_id = (created_json.get("data") or created_json).get("tenant_id") or _TENANT_ID
        assert _write(client, tenant_id=tenant_id) == 202
        assert remote.calls == 0
        patched = client.patch(
            f"/tenants/{tenant_id}",
            json={"embedding_residency": "global"},
            headers=_auth("admin:tenants", tenant_id=tenant_id),
        )
        assert patched.status_code == 200, patched.text
        assert _write(client, tenant_id=tenant_id) == 202
    assert remote.calls == 1
