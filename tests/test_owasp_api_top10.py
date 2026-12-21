"""OWASP API Security Top 10 (2023) targeted tests, one test per category."""

from __future__ import annotations

import time
import urllib.request
import uuid
from collections.abc import Sequence
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.residency_gate import embedding_allowed
from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))


class _LocalProvider:
    """Local embedding double."""

    is_local = True
    model_id = "fake-embed-v1"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(
    scope: str,
    tenant: str = "tenant-a",
    *,
    exp_delta: int = 300,
    key: bytes = _JWT_KEY,
    aud: str = "dashanan-data-plane",
) -> str:
    """Sign a test JWT with controllable claims."""
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant, "scope": scope, "aud": aud, "iat": now, "exp": now + exp_delta},
        key,
        algorithm="HS256",
    )


def _auth(scope: str, tenant: str = "tenant-a", **kwargs: Any) -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant, **kwargs)}"}


def _app() -> Any:
    """Build a Shape A app with a local provider."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    return create_app(ctx)


def _write(client: TestClient, tenant: str = "tenant-a", text: str = "owasp fact") -> Any:
    """POST one episodic write."""
    return client.post(
        "/memory/write",
        json={
            "session_id": f"s-{uuid.uuid4().hex[:6]}",
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write", tenant), "Idempotency-Key": str(uuid.uuid4())},
    )


def test_api1_bola_cross_tenant_object_access_is_denied() -> None:
    """API1 BOLA: tenant B cannot read tenant A's item by id."""
    app = _app()
    with TestClient(app) as client:
        created = _write(client, "tenant-a", "bola secret")
        assert created.status_code == 202
        item_id = created.json()["write_id"]
        stolen = client.get(f"/items/{item_id}", headers=_auth("context:read", "tenant-b"))
    assert stolen.status_code in (403, 404)
    assert "bola secret" not in stolen.text


def test_api2_broken_auth_rejects_expired_forged_and_malformed_tokens() -> None:
    """API2: expired, wrong-signature and malformed bearer tokens all get 401."""
    app = _app()
    payload = {"session_id": "s", "task": "t", "token_budget": 64}
    with TestClient(app) as client:
        expired = client.post(
            "/context/assemble", json=payload, headers=_auth("context:read", exp_delta=-60)
        )
        forged = client.post(
            "/context/assemble",
            json=payload,
            headers=_auth("context:read", key=bytes(range(40, 72))),
        )
        malformed = client.post(
            "/context/assemble", json=payload, headers={"Authorization": "Bearer not.a.jwt"}
        )
        missing = client.post("/context/assemble", json=payload)
    assert [expired.status_code, forged.status_code, malformed.status_code, missing.status_code] == [
        401,
        401,
        401,
        401,
    ]


def test_api3_bopla_scope_boundaries_are_enforced() -> None:
    """API3 BOPLA: read token cannot write; write token cannot read admin zones."""
    app = _app()
    with TestClient(app) as client:
        write_with_read_scope = client.post(
            "/memory/write",
            json={
                "session_id": "s",
                "content": {"text": "x"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("context:read"), "Idempotency-Key": str(uuid.uuid4())},
        )
        admin_with_write_scope = client.get("/metrics", headers=_auth("memory:write"))
    assert write_with_read_scope.status_code == 403
    assert admin_with_write_scope.status_code == 403


def test_api4_unrestricted_resource_consumption_caps_are_enforced() -> None:
    """API4: token_budget over 262144, oversized batch and deep JSON are rejected."""
    app = _app()
    with TestClient(app) as client:
        too_big = client.post(
            "/context/assemble",
            json={"session_id": "s", "task": "t", "token_budget": 262145},
            headers=_auth("context:read"),
        )
        too_many_items = client.post(
            "/memory/write:batch",
            json={
                "items": [
                    {
                        "session_id": "s",
                        "content": {"text": "x"},
                        "provenance": {"source_type": "user_stated", "purpose": "qa"},
                    }
                    for _ in range(101)
                ]
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
        deep = "[" * 900 + '"x"' + "]" * 900
        deep_body = (
            '{"session_id":"s","content":{"text":'
            + deep
            + '},"provenance":{"source_type":"user_stated","purpose":"qa"}}'
        )
        deep_response = client.post(
            "/memory/write",
            content=deep_body.encode(),
            headers={
                **_auth("memory:write"),
                "Idempotency-Key": str(uuid.uuid4()),
                "Content-Type": "application/json",
            },
        )
    assert too_big.status_code == 422
    assert too_many_items.status_code == 422
    assert 400 <= deep_response.status_code < 500


def test_api5_bfla_admin_routes_reject_data_plane_tokens() -> None:
    """API5 BFLA: data-plane scopes cannot call admin tenant endpoints."""
    app = _app()
    with TestClient(app) as client:
        list_tenants = client.get("/tenants", headers=_auth("memory:write"))
        delete_tenant = client.delete("/tenants/tenant-a", headers=_auth("context:read"))
    assert list_tenants.status_code == 403
    assert delete_tenant.status_code == 403


def test_api6_mass_assignment_cannot_change_tenant_or_item_identity() -> None:
    """API6: extra body fields cannot override tenant_id, item_id or score."""
    app = _app()
    with TestClient(app) as client:
        written = client.post(
            "/memory/write",
            json={
                "tenant_id": "tenant-b",
                "item_id": "forged-item",
                "score": 1.0,
                "session_id": "s1",
                "content": {"text": "mass assignment probe", "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write", "tenant-a"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert written.status_code == 202, written.text
        write_id = written.json()["write_id"]
        assert write_id != "forged-item"
        other_tenant = client.get(f"/items/{write_id}", headers=_auth("context:read", "tenant-b"))
        forged = client.get("/items/forged-item", headers=_auth("context:read", "tenant-b"))
    assert other_tenant.status_code in (403, 404)
    assert forged.status_code == 404


def test_api7_ssrf_remote_embedding_endpoint_blocked_by_residency_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API7: a non-local embedding endpoint is refused for in-region tenants."""
    provider = ArcEmbeddingProvider(base_url="https://attacker.example", retry_backoff_seconds=0.0)

    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("outbound request must not be attempted")

    monkeypatch.setattr(urllib.request, "urlopen", fail_if_called)
    assert embedding_allowed(provider=provider, embedding_residency="in-region") is False
    with pytest.raises(EmbeddingProviderError) as excinfo:
        provider.embed_text("ssrf probe", embedding_residency="in-region")
    assert "residency gate" in str(excinfo.value)


def test_api8_security_misconfiguration_headers_and_no_stack_leak() -> None:
    """API8: security headers on responses; errors carry no stack trace."""
    app = _app()
    with TestClient(app) as client:
        missing_route = client.get("/does-not-exist")
        unauth = client.post("/context/assemble", json={"session_id": "s", "task": "t", "token_budget": 10})
    for response in (missing_route, unauth):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert "Traceback" not in response.text
    assert missing_route.status_code == 404


def test_api9_improper_inventory_metrics_and_admin_surface_are_protected() -> None:
    """API9: operational endpoints demand auth + admin scope (inventory control)."""
    app = _app()
    with TestClient(app) as client:
        anonymous = client.get("/metrics")
        wrong_scope = client.get("/metrics", headers=_auth("context:read"))
        admin = client.get("/metrics", headers=_auth("admin:zones"))
    assert anonymous.status_code == 401
    assert wrong_scope.status_code == 403
    assert admin.status_code == 200 and "dashanan_http_requests_total" in admin.text


def test_api10_unsafe_upstream_consumption_is_validated_and_degraded() -> None:
    """API10: malformed embedding upstream raises typed error and write still succeeds (degraded)."""

    class _BrokenProvider:
        is_local = True
        model_id = "broken"

        def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
            raise EmbeddingProviderError("upstream returned non-JSON body")

    class _BadResponse:
        def read(self) -> bytes:
            return b"not json"

        def __enter__(self) -> _BadResponse:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    # Typed error from malformed upstream payload (no raw JSONDecodeError leak).
    import urllib.request as _request

    original = _request.urlopen
    _request.urlopen = lambda *_a, **_k: _BadResponse()  # type: ignore[assignment]
    try:
        provider = ArcEmbeddingProvider(retry_backoff_seconds=0.0, max_retries=0)
        with pytest.raises(EmbeddingProviderError):
            provider.embed_text("malformed upstream")
    finally:
        _request.urlopen = original  # type: ignore[assignment]

    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_BrokenProvider(),
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        written = _write(client, "tenant-a", "degraded write fact")
        recalled = client.post(
            "/context/assemble",
            json={"session_id": "s", "task": "degraded write fact", "token_budget": 256},
            headers=_auth("context:read"),
        )
    assert written.status_code == 202
    assert recalled.status_code == 200
    assert any("degraded write fact" in item["payload"] for item in recalled.json()["items"])
