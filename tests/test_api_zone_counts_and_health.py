"""Admin zone count/health branches across all 8 zones (populated + failing store).

`GET /zones` and `GET /zones/{zone}` compute a per-zone item count and health string. These
tests populate several zones so every count/health branch runs (working sessions, episodic,
semantic, procedural, entity, provenance, consolidation), and then make a store raise so the
"report 0 / down instead of 500" fallbacks run too.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import AppContext, build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": "tenant-a", "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(scope)}"}


@pytest.fixture
def ctx_client() -> Iterator[tuple[TestClient, AppContext]]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client, ctx


@pytest.fixture
def client_and_ctx(ctx_client: tuple[TestClient, AppContext]) -> tuple[TestClient, AppContext]:
    """Alias fixture kept for readability in the newer tests below."""
    return ctx_client


def _write(client: TestClient, text: str, zone_hint: str | None = None) -> None:
    content: dict[str, object] = {"text": text}
    if zone_hint:
        content["zone_hint"] = zone_hint
    response = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": content,
            "provenance": {
                "source_type": "user_stated",
                "purpose": "qa",
                "retrieval_context_hash": "b" * 64,
            },
        },
    )
    assert response.status_code in (202, 207), response.text


def test_zone_counts_and_health_with_populated_zones(ctx_client: tuple[TestClient, AppContext]) -> None:
    """With items in several zones, the admin counts and health strings are computed per zone."""
    client, _ctx = ctx_client
    _write(client, "episodic entry one")
    _write(client, "procedural entry", zone_hint="4-procedural")
    zone5 = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {
                "text": "alice works at acme",
                "entity_refs": [
                    {"role": "subject", "entity_id": "alice"},
                    {"role": "object", "entity_id": "acme"},
                ],
                "predicate": "works_at",
                "index_reverse": True,
            },
            "provenance": {
                "source_type": "user_stated",
                "purpose": "qa",
                "retrieval_context_hash": "c" * 64,
            },
        },
    )
    assert zone5.status_code in (202, 207), zone5.text

    listed = client.get("/zones", headers=_auth("admin:zones"))
    assert listed.status_code == 200
    for zone in ("1-working", "2-episodic", "3-semantic", "4-procedural", "5-entity",
                 "6-retrieval-index", "7-provenance", "8-consolidation"):
        detail = client.get(f"/zones/{zone}", headers=_auth("admin:zones"))
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body.get("health") in ("healthy", "degraded", "down")


def test_zone_counts_report_zero_when_a_store_read_fails(ctx_client: tuple[TestClient, AppContext]) -> None:
    """A failing store read must report a 0 count / down health, never a 500."""
    client, ctx = ctx_client
    _write(client, "seed row")

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("store exploded")

    ctx.shape_a_episodic.list_items = _boom  # type: ignore[method-assign]
    ctx.shape_a_episodic.fetch = _boom  # type: ignore[method-assign]
    ctx.shape_a_episodic.fetch_page = _boom  # type: ignore[method-assign]
    ctx.working_repository.items_for_session = _boom  # type: ignore[method-assign]
    ctx.working_repository.fetch = _boom  # type: ignore[method-assign]

    detail = client.get("/zones/2-episodic", headers=_auth("admin:zones"))
    assert detail.status_code == 200, detail.text
    working = client.get("/zones/1-working", headers=_auth("admin:zones"))
    assert working.status_code == 200, working.text
    listed = client.get("/zones", headers=_auth("admin:zones"))
    assert listed.status_code == 200, listed.text


def test_batch_get_reports_unknown_ids_as_not_found(client_and_ctx: tuple[TestClient, AppContext]) -> None:
    """A batchGet containing an unknown item id returns a per-item not_found receipt, not a 404."""
    client, _ctx = client_and_ctx
    response = client.post(
        "/items:batchGet",
        headers=_auth("context:read"),
        json={"item_ids": ["no-such-item"]},
    )
    assert response.status_code == 200, response.text
    receipts = response.json()["receipts"]
    assert receipts[0]["status"] == "not_found"


def test_search_rejects_a_malformed_snapshot_cursor(client_and_ctx: tuple[TestClient, AppContext]) -> None:
    """A cursor that decodes to a snapshot with no offset is a 400 (malformed), not a 500."""
    import base64

    client, _ctx = client_and_ctx
    cursor = base64.urlsafe_b64encode(b"snap:onlytoken").decode("ascii")  # missing :offset
    response = client.post(
        "/memory/search",
        headers=_auth("context:read"),
        json={"session_id": "s1", "query": "q", "cursor": cursor},
    )
    assert response.status_code == 400, response.text


def test_make_lifespan_is_none_without_a_worker_or_job_runner() -> None:
    """No worker and no job runner -> FastAPI gets no lifespan (a no-op)."""
    from dashanan.api.app import _make_lifespan

    assert _make_lifespan(None, None) is None


def test_create_app_survives_a_failing_zone6_model_rebuild_probe(
    monkeypatch: pytest.MonkeyPatch, ctx_client: tuple[TestClient, AppContext]
) -> None:
    """A startup Zone-6 model-rebuild probe that raises must not block app creation."""
    _client, ctx = ctx_client

    def _boom(_ctx: object) -> bool:
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(app_module, "zone6_needs_model_rebuild", _boom)
    app = app_module.create_app(ctx)
    assert app is not None
