"""Zone admin error paths that the spec now declares (drift found by scripts/api_drift_probe.py).

Before this file the spec declared only 200/401/403 for the `/zones/{zone}/...` family,
while the handlers answer 404 (unknown zone), 400 (invalid cursor), 422 (page_size out of
range) and 503 (storage / queue / provider unavailable). Each case below asserts the status
AND that the status is declared in docs/phase-1.5-api/openapi.yaml.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import build_app_context

_SPEC = Path(__file__).resolve().parents[1] / "docs" / "phase-1.5-api" / "openapi.yaml"
_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _declared(method: str, template: str) -> set[int]:
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    op = spec["paths"][template][method.lower()]
    return {int(code) for code in op["responses"] if str(code).isdigit()}


def _auth(scope: str) -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "tenant_id": "tenant-a",
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


@pytest.fixture
def ctx_client() -> Iterator[tuple[TestClient, Any]]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client, ctx


def test_zone_config_unknown_zone_is_404(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    body = {
        "zone": "9-no-such-zone",
        "promote_threshold": 0.7,
        "compress_threshold": 0.4,
        "archive_threshold": 0.2,
        "capacity_cap": 1000,
        "adapter_binding": "in-memory",
    }
    for method in ("get", "put"):
        response = client.request(
            method.upper(),
            "/zones/9-no-such-zone/config",
            headers=_auth("admin:zones"),
            json=body,
        )
        assert response.status_code == 404, response.text
        assert 404 in _declared(method, "/zones/{zone}/config")


def test_zone_items_unknown_zone_is_404(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    response = client.get("/zones/9-no-such-zone/items", headers=_auth("admin:zones"))
    assert response.status_code == 404
    assert 404 in _declared("get", "/zones/{zone}/items")


@pytest.mark.parametrize("page_size", [0, 501])
def test_zone_items_out_of_range_page_size_is_422(
    ctx_client: tuple[TestClient, Any], page_size: int
) -> None:
    client, _ctx = ctx_client
    response = client.get(
        f"/zones/2-episodic/items?page_size={page_size}", headers=_auth("admin:zones")
    )
    assert response.status_code == 422, response.text
    assert 422 in _declared("get", "/zones/{zone}/items")


def test_zone_items_bad_cursor_is_400(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    response = client.get(
        "/zones/2-episodic/items?cursor=not-a-valid-cursor", headers=_auth("admin:zones")
    )
    assert response.status_code == 400, response.text
    assert 400 in _declared("get", "/zones/{zone}/items")


def test_zone_items_storage_failure_is_503(ctx_client: tuple[TestClient, Any]) -> None:
    client, ctx = ctx_client
    episodic = ctx.shape_a_episodic
    original = episodic.list_items

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("episodic storage down")

    episodic.list_items = _boom  # type: ignore[method-assign]
    try:
        response = client.get("/zones/2-episodic/items", headers=_auth("admin:zones"))
    finally:
        episodic.list_items = original  # type: ignore[method-assign]
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "ZONE_UNAVAILABLE"
    assert 503 in _declared("get", "/zones/{zone}/items")


def test_zone_sweep_unknown_zone_is_404(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    response = client.post("/zones/9-no-such-zone/sweep", headers=_auth("admin:zones"))
    assert response.status_code == 404
    assert 404 in _declared("post", "/zones/{zone}/sweep")


def test_zone_reindex_non_index_zone_is_404(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    response = client.post("/zones/1-working/reindex", headers=_auth("admin:zones"))
    assert response.status_code == 404
    assert 404 in _declared("post", "/zones/{zone}/reindex")


def test_zone_reindex_without_embedding_provider_is_503(ctx_client: tuple[TestClient, Any]) -> None:
    client, _ctx = ctx_client
    response = client.post("/zones/6-retrieval-index/reindex", headers=_auth("admin:zones"))
    assert response.status_code == 503, response.text
    assert 503 in _declared("post", "/zones/{zone}/reindex")


def test_item_provenance_storage_failure_is_503(ctx_client: tuple[TestClient, Any]) -> None:
    """A provenance read failure maps to 503 (ZoneRepositoryError), on a real written item."""
    from dashanan.domain.exceptions import ZoneRepositoryError

    client, ctx = ctx_client
    write = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": "prov-503-key"},
        json={
            "session_id": "s-prov",
            "content": {"text": "item whose provenance lookup will fail"},
            "provenance": {"source_type": "user_stated", "purpose": "contract"},
        },
    )
    assert write.status_code in (202, 207), write.text
    listing = client.get("/zones/1-working/items", headers=_auth("admin:zones"))
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert items, "expected the written item to be listed in Zone 1"
    item_id = items[0]["item_id"]

    provenance = ctx.shape_a_provenance
    original = provenance.find_by_item_id

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise ZoneRepositoryError("provenance store down", "zone 7 unavailable")

    provenance.find_by_item_id = _boom  # type: ignore[method-assign]
    try:
        response = client.get(f"/items/{item_id}/provenance", headers=_auth("context:read"))
    finally:
        provenance.find_by_item_id = original  # type: ignore[method-assign]
    assert response.status_code == 503, response.text
    assert 503 in _declared("get", "/items/{item_id}/provenance")


def test_zone_sweep_queue_unavailable_is_503(ctx_client: tuple[TestClient, Any]) -> None:
    """A job-queue failure on the sweep enqueue is a declared 503 SERVICE_DEGRADED."""
    client, _ctx = ctx_client
    runner = client.app.state.job_runner  # type: ignore[union-attr]
    original = runner.submit

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("queue full")

    runner.submit = _boom  # type: ignore[method-assign]
    try:
        response = client.post("/zones/1-working/sweep", headers=_auth("admin:zones"))
    finally:
        runner.submit = original  # type: ignore[method-assign]
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "SERVICE_DEGRADED"
    assert 503 in _declared("post", "/zones/{zone}/sweep")
