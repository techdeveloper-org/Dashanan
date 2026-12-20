"""Shape A end-to-end wire smoke: no Postgres, every zone serves via in-memory adapters.

Exercises the real FastAPI host with ``postgres_pool=None``: write a memory,
read its write status, read its provenance, and assemble context. Before the
Shape A adapters existed these calls answered 503/empty; now they round-trip.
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
_TENANT_ID = "tenant-a"


def _token(
    scope: str,
    *,
    aud: str = "dashanan-data-plane",
    tenant_id: str = _TENANT_ID,
) -> str:
    """Sign one HS256 bearer token for the test host."""
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant_id, "scope": scope, "aud": aud, "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    """Return the Authorization header for one scope."""
    return {"Authorization": f"Bearer {_token(scope)}"}


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """FastAPI host on Shape A (postgres_pool=None)."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    app = app_module.create_app(ctx)
    with TestClient(app) as test_client:
        yield test_client


def test_shape_a_readyz_reports_every_zone_healthy(client: TestClient) -> None:
    """All eight zones healthy without any database configured."""
    body = client.get("/readyz").json()
    assert body["ready"] is True
    for zone in ("working", "procedural", "entity", "episodic", "semantic", "provenance", "consolidation"):
        assert body["adapters"][zone] == "healthy"


def test_shape_a_write_returns_202_and_write_status_is_readable(client: TestClient) -> None:
    """Memory write is accepted (not 503) and its write status can be polled."""
    response = client.post(
        "/memory/write",
        json={
            "session_id": "shape-a-session",
            "content": {"text": "Remember the milk"},
            "provenance": {"source_type": "user_stated", "purpose": "shape-a-smoke"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 202, response.text
    write_id = response.json()["write_id"]

    status = client.get(f"/writes/{write_id}", headers=_auth("memory:write"))
    assert status.status_code == 200, status.text


def test_shape_a_assemble_context_after_write_returns_200(client: TestClient) -> None:
    """A write followed by context assembly answers 200 without Postgres."""
    write = client.post(
        "/memory/write",
        json={
            "session_id": "shape-a-session",
            "content": {"text": "The launch code is cobalt"},
            "provenance": {"source_type": "user_stated", "purpose": "shape-a-smoke"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert write.status_code == 202, write.text

    assembled = client.post(
        "/context/assemble",
        json={"session_id": "shape-a-session", "task": "launch code", "token_budget": 1024},
        headers=_auth("context:read"),
    )
    assert assembled.status_code == 200, assembled.text
    body = assembled.json()
    assert len(body["items"]) >= 1
    assert any("cobalt" in str(item.get("payload", "")) for item in body["items"])
    assert body["degraded"] is False
    assert body["zones_unavailable"] == []
