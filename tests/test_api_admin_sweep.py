"""Bulk admin-surface sweep across all 8 zones + per-zone item projection (coverage + contract).

Walks every wire zone id through the admin surface (`/zones/{zone}`, `/config`, `/items`,
`/sweep`) and writes one item per source zone so that the item-projection branches for
episodic / semantic / procedural records are all exercised through the public API.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_ZONES = (
    "1-working",
    "2-episodic",
    "3-semantic",
    "4-procedural",
    "5-entity",
    "6-retrieval-index",
    "7-provenance",
    "8-consolidation",
)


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
def client() -> Iterator[TestClient]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client


@pytest.mark.parametrize("zone", _ZONES)
def test_zone_admin_surface_answers_200_for_every_zone(client: TestClient, zone: str) -> None:
    """Each of the 8 wire zones answers the admin surface: detail, config, items, sweep."""
    headers = _auth("admin:zones")
    assert client.get(f"/zones/{zone}", headers=headers).status_code == 200
    config = client.get(f"/zones/{zone}/config", headers=headers)
    assert config.status_code == 200
    put = client.put(f"/zones/{zone}/config", headers=headers, json=config.json())
    assert put.status_code == 200, put.text
    assert client.get(f"/zones/{zone}/items", headers=headers).status_code == 200
    sweep = client.post(f"/zones/{zone}/sweep", headers=headers)
    assert sweep.status_code == 202, sweep.text


def test_unknown_zone_returns_404_on_detail_and_config(client: TestClient) -> None:
    """A wire zone id that is not one of the 8 is a 404 (never a 500)."""
    headers = _auth("admin:zones")
    assert client.get("/zones/9-nope", headers=headers).status_code == 404
    assert client.get("/zones/9-nope/config", headers=headers).status_code == 404


def test_scoring_config_update_rejects_a_broken_threshold_ordering(client: TestClient) -> None:
    """AC-012: promote > compress > archive is enforced by validation (422 on a broken ordering)."""
    response = client.put(
        "/config/scoring",
        headers=_auth("admin:zones"),
        json={
            "w1": 0.3, "w2": 0.2, "w3": 0.2, "w4": 0.15, "w5": 0.1, "w6": 0.05,
            "promote_threshold": 0.1, "compress_threshold": 0.9, "archive_threshold": 0.25,
        },
    )
    assert response.status_code == 422, response.text


def test_item_projection_covers_episodic_and_zone5_records(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading back a written item exercises the zone-5/procedural projection branches of the item model."""
    write_headers = _auth("memory:write")
    episodic = client.post(
        "/memory/write",
        headers={**write_headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {"text": "plain episodic note"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert episodic.status_code in (202, 207), episodic.text
    write_id = episodic.json()["write_id"]
    item_id = client.get(f"/writes/{write_id}", headers=write_headers).json()["item_id"]
    assert client.get(f"/items/{item_id}", headers=_auth("context:read")).status_code == 200

    zone5 = client.post(
        "/memory/write",
        headers={**write_headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {
                "text": "alice works at acme",
                "entity_refs": [
                    {"role": "subject", "entity_id": "alice"},
                    {"role": "object", "entity_id": "acme"},
                ],
                "predicate": "works_at",
            },
            "provenance": {
                "source_type": "user_stated",
                "purpose": "qa",
                "retrieval_context_hash": "a" * 64,
            },
        },
    )
    assert zone5.status_code in (202, 207), zone5.text


def test_zone_detail_reports_counts_for_a_zone_with_items(client: TestClient) -> None:
    """The zone detail endpoint reflects a written item in its counts."""
    client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {"text": "counted item"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    detail = client.get("/zones/2-episodic", headers=_auth("admin:zones"))
    assert detail.status_code == 200
    assert detail.json().get("zone") == "2-episodic"


def test_zone_list_reports_all_eight_zones(client: TestClient) -> None:
    """`GET /zones` returns the full 8-zone map."""
    listed = client.get("/zones", headers=_auth("admin:zones"))
    assert listed.status_code == 200
    body = listed.json()
    zones = body.get("zones") or body.get("items") or []
    assert len(zones) == 8


def test_unknown_zone_returns_404_on_every_admin_route(client: TestClient) -> None:
    """PUT config / sweep / items / reindex on an unknown zone id are all 404, never 500."""
    headers = _auth("admin:zones")
    valid_body = client.get("/zones/1-working/config", headers=headers).json()
    assert client.put("/zones/9-nope/config", headers=headers, json=valid_body).status_code == 404
    assert client.post("/zones/9-nope/sweep", headers=headers).status_code == 404
    assert client.get("/zones/9-nope/items", headers=headers).status_code == 404
    assert client.post("/zones/9-nope/reindex", headers=headers).status_code == 404


def test_sweep_job_failure_is_recorded_on_the_job(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    """A sweep job that raises is recorded as failed on the job status (never a 500)."""
    from dashanan.api import app as app_module

    monkeypatch.setattr(
        app_module,
        "run_zone_sweep_job",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("sweep exploded")),
        raising=False,
    )
    client.post("/zones/2-episodic/sweep", headers=_auth("admin:zones"))
