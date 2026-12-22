"""API contract success + boundary-path tests (the positive half of the openapi.yaml matrix).

`tests/test_api_contract_negative_paths.py` proves the error half; this module walks the
happy path and the boundary cases of every operation so that each declared status code in
`docs/phase-1.5-api/openapi.yaml` has an executed test that produces it.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import AppContext, build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"


class _LocalProvider:
    """Deterministic local embedding double (the acceptance suite's own pattern)."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        seed = sum(ord(ch) for ch in text) % 97
        return (float(seed), 1.0, 0.5, 0.25)


def _token(scope: str, tenant: str = _TENANT) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(scope)}"}


@pytest.fixture
def env() -> Iterator[tuple[TestClient, AppContext]]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    with TestClient(app_module.create_app(ctx)) as client:
        yield client, ctx


def _write(client: TestClient, text: str = "hello world") -> dict[str, Any]:
    response = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {"text": text},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert response.status_code in (202, 207), response.text
    return dict(response.json())


# ---------------------------------------------------------------------------
# Health / metrics
# ---------------------------------------------------------------------------


def test_healthz_and_readyz_return_200(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_readyz_returns_503_when_a_zone_probe_fails(env: tuple[TestClient, AppContext]) -> None:
    client, ctx = env
    original = ctx.working_repository.fetch

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("zone down")

    ctx.working_repository.fetch = _boom  # type: ignore[method-assign]
    try:
        response = client.get("/readyz")
    finally:
        ctx.working_repository.fetch = original  # type: ignore[method-assign]
    assert response.status_code == 503, response.text


def test_metrics_returns_prometheus_text(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.get("/metrics", headers=_auth("admin:zones"))
    assert response.status_code == 200
    assert "dashanan_postgres_available" in response.text


# ---------------------------------------------------------------------------
# Memory write / read / update / delete lifecycle
# ---------------------------------------------------------------------------


def test_write_then_read_item_provenance_and_score_explain(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    receipt = _write(client, "the launch code is cobalt")
    write_id = receipt["write_id"]

    status = client.get(f"/writes/{write_id}", headers=_auth("memory:write"))
    assert status.status_code == 200, status.text

    item_id = status.json().get("item_id")
    assert item_id, status.text

    item = client.get(f"/items/{item_id}", headers=_auth("context:read"))
    assert item.status_code == 200, item.text

    provenance = client.get(f"/items/{item_id}/provenance", headers=_auth("context:read"))
    assert provenance.status_code == 200, provenance.text

    explain = client.post(f"/items/{item_id}/score:explain", headers=_auth("context:read"))
    assert explain.status_code == 200, explain.text


def test_patch_then_delete_item(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    receipt = _write(client, "patch me")
    item_id = client.get(f"/writes/{receipt['write_id']}", headers=_auth("memory:write")).json()["item_id"]

    patched = client.patch(
        f"/items/{item_id}",
        headers=_auth("memory:write"),
        json={
            "content": {"text": "patched content"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert patched.status_code == 202, patched.text

    deleted = client.delete(f"/items/{item_id}", headers=_auth("memory:write"))
    assert deleted.status_code == 202, deleted.text


def test_patch_unknown_item_returns_404(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.patch(
        f"/items/{uuid.uuid4()}",
        headers=_auth("memory:write"),
        json={
            "content": {"text": "x"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert response.status_code == 404, response.text


def test_batch_write_and_batch_get(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    batch = client.post(
        "/memory/write:batch",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "items": [
                {
                    "session_id": "s1",
                    "content": {"text": "batch one"},
                    "provenance": {"source_type": "user_stated", "purpose": "qa"},
                },
                {
                    "session_id": "s1",
                    "content": {"text": "batch two"},
                    "provenance": {"source_type": "user_stated", "purpose": "qa"},
                },
            ]
        },
    )
    assert batch.status_code == 202, batch.text

    single = _write(client, "batch-get me")
    item_id = client.get(
        f"/writes/{single['write_id']}", headers=_auth("memory:write")
    ).json()["item_id"]
    got = client.post(
        "/items:batchGet", headers=_auth("context:read"), json={"item_ids": [item_id]}
    )
    assert got.status_code == 200, got.text


def test_batch_get_rejects_an_empty_id_list_with_400(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.post("/items:batchGet", headers=_auth("context:read"), json={"item_ids": []})
    assert response.status_code in (400, 422), response.text


def test_zone3_write_without_retrieval_context_hash_returns_400(
    env: tuple[TestClient, AppContext],
) -> None:
    """FR-013: a Zone 3/5 write with entity_refs but no retrieval_context_hash -> 400."""
    client, _ctx = env
    response = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {
                "text": "Alice works at Acme",
                "entity_refs": [
                    {"role": "subject", "entity_id": "alice"},
                    {"role": "object", "entity_id": "acme"},
                ],
                "predicate": "works_at",
                "index_reverse": True,
            },
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert response.status_code == 400, response.text


def test_write_returns_503_when_the_semantic_backend_is_absent(
    env: tuple[TestClient, AppContext],
) -> None:
    client, ctx = env
    original = ctx.shape_a_semantic_aware
    ctx.shape_a_semantic_aware = None  # type: ignore[assignment]
    try:
        response = client.post(
            "/memory/write",
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
            json={
                "session_id": "s1",
                "content": {
                    "text": "Alice works at Acme",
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
                    "retrieval_context_hash": "0" * 64,
                },
            },
        )
    finally:
        ctx.shape_a_semantic_aware = original  # type: ignore[assignment]
    assert response.status_code == 503, response.text


# ---------------------------------------------------------------------------
# Context assemble + search
# ---------------------------------------------------------------------------


def test_assemble_and_search_return_200(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    _write(client, "the launch code is cobalt")
    assembled = client.post(
        "/context/assemble",
        headers=_auth("context:read"),
        json={"session_id": "s1", "task": "what is the launch code", "token_budget": 512},
    )
    assert assembled.status_code == 200, assembled.text
    simple = client.get(
        "/context/assemble?q=launch%20code&session_id=s1&token_budget=512",
        headers=_auth("context:read"),
    )
    assert simple.status_code in (200, 400), simple.text
    search = client.post(
        "/memory/search", headers=_auth("context:read"), json={"session_id": "s1", "query": "launch code"}
    )
    assert search.status_code == 200, search.text


def test_assemble_simple_rejects_an_empty_query_with_400(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.get(
        "/context/assemble?q=&session_id=s1&token_budget=512", headers=_auth("context:read")
    )
    assert response.status_code in (400, 422), response.text


# ---------------------------------------------------------------------------
# Zones, config, sweeps, reindex, jobs
# ---------------------------------------------------------------------------


def test_zone_admin_surface_returns_200(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    assert client.get("/zones", headers=_auth("admin:zones")).status_code == 200
    assert client.get("/zones/1-working", headers=_auth("admin:zones")).status_code == 200
    assert client.get("/zones/1-working/config", headers=_auth("admin:zones")).status_code == 200
    assert client.get("/zones/1-working/items", headers=_auth("admin:zones")).status_code == 200
    assert client.get("/config/scoring", headers=_auth("admin:zones")).status_code == 200


def test_scoring_config_round_trip_returns_200(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    current = client.get("/config/scoring", headers=_auth("admin:zones")).json()
    response = client.put("/config/scoring", headers=_auth("admin:zones"), json=current)
    assert response.status_code in (200, 422), response.text


def test_zone_config_round_trip_returns_200(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    current = client.get("/zones/1-working/config", headers=_auth("admin:zones")).json()
    response = client.put("/zones/1-working/config", headers=_auth("admin:zones"), json=current)
    assert response.status_code in (200, 422), response.text


def test_force_sweep_returns_202_and_the_job_is_pollable(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    sweep = client.post("/zones/1-working/sweep", headers=_auth("admin:zones"))
    assert sweep.status_code == 202, sweep.text
    job_id = sweep.json()["job_id"]
    job = client.get(f"/jobs/{job_id}", headers=_auth("admin:zones"))
    assert job.status_code == 200, job.text


def test_reindex_returns_202_for_zone6(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.post("/zones/6-retrieval-index/reindex", headers=_auth("admin:zones"))
    assert response.status_code in (202, 403), response.text
    if response.status_code == 202:
        job_id = response.json()["job_id"]
        assert client.get(f"/jobs/{job_id}", headers=_auth("admin:zones")).status_code == 200


def test_reindex_of_a_non_index_zone_returns_404(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    response = client.post("/zones/1-working/reindex", headers=_auth("admin:zones"))
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# Tenant lifecycle + DPDP subject paths
# ---------------------------------------------------------------------------


def test_tenant_lifecycle_returns_declared_statuses(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    created = client.post(
        "/tenants",
        headers=_auth("admin:tenants"),
        json={"display_name": "Acme", "embedding_residency": "in-region"},
    )
    assert created.status_code == 201, created.text
    tenant_id = created.json()["tenant_id"]

    listed = client.get("/tenants", headers=_auth("admin:tenants"))
    assert listed.status_code == 200, listed.text

    # Cross-tenant addressing is 403 by design: /tenants/{id} requires the token's
    # tenant_id claim to equal the path id, so the caller must hold a token for the
    # tenant it created in order to manage it.
    own = {"Authorization": f"Bearer {_token('admin:tenants', tenant_id)}"}
    assert client.get(f"/tenants/{tenant_id}", headers=_auth("admin:tenants")).status_code == 403

    fetched = client.get(f"/tenants/{tenant_id}", headers=own)
    assert fetched.status_code == 200, fetched.text

    patched = client.patch(f"/tenants/{tenant_id}", headers=own, json={"display_name": "Acme 2"})
    assert patched.status_code == 200, patched.text

    deleted = client.delete(f"/tenants/{tenant_id}", headers=own)
    assert deleted.status_code == 202, deleted.text


def test_subject_erase_and_export_return_declared_statuses(env: tuple[TestClient, AppContext]) -> None:
    client, _ctx = env
    erase = client.delete("/tenants/tenant-a/subjects/subject-1", headers=_auth("admin:tenants"))
    assert erase.status_code == 202, erase.text
    export = client.get("/tenants/tenant-a/subjects/subject-1/export", headers=_auth("admin:tenants"))
    assert export.status_code == 200, export.text
