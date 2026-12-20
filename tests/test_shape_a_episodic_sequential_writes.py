"""Red-first: two episodic writes in one session must both succeed."""

from __future__ import annotations

import time
import uuid

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT_ID = "tenant-a"


def _auth(scope: str) -> dict[str, str]:
    """Sign a test JWT for the tenant."""
    now = int(time.time())
    token = jwt.encode(
        {"tenant_id": _TENANT_ID, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _post(client: TestClient, text: str) -> object:
    """POST one episodic item."""
    return client.post(
        "/memory/write",
        json={
            "session_id": "s-shared",
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )


def test_second_episodic_write_in_same_session_succeeds_with_next_seq() -> None:
    """Both writes are accepted and the episodes are stored with seq 0 and 1."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        first = _post(client, "first episode")
        second = _post(client, "second episode")
    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    episodes = ctx.shape_a_episodic.all_episodes(_TENANT_ID)
    assert sorted(e.seq for e in episodes) == [0, 1]
    assert {e.payload for e in episodes} == {"first episode", "second episode"}
