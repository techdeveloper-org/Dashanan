"""HTTP idempotency contract (G-14 closure): replay on match, 409 on a conflicting body.

openapi.yaml `components.parameters.IdempotencyKey`: the key is bound server-side to a hash
of the request body, retained 24h; a resend with the same key and a DIFFERENT body returns
409 IdempotencyConflict, never the cached response for the original body (api-design-core
anti-pattern 2).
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


def _token(scope: str, tenant: str = "tenant-a") -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _headers(tenant: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {_token('memory:write', tenant)}"}


def _body(text: str) -> dict[str, object]:
    return {
        "session_id": "s1",
        "content": {"text": text},
        "provenance": {"source_type": "user_stated", "purpose": "qa"},
    }


@pytest.fixture
def client() -> Iterator[TestClient]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client


def test_same_key_same_body_replays_the_original_receipt(client: TestClient) -> None:
    """A verbatim resend returns the SAME write_id (no second write)."""
    key = str(uuid.uuid4())
    first = client.post("/memory/write", headers={**_headers(), "Idempotency-Key": key}, json=_body("hello"))
    second = client.post("/memory/write", headers={**_headers(), "Idempotency-Key": key}, json=_body("hello"))
    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert second.json()["write_id"] == first.json()["write_id"]


def test_same_key_different_body_returns_409(client: TestClient) -> None:
    """Reusing the key with a different body is a 409 IDEMPOTENCY_CONFLICT (never a silent replay)."""
    key = str(uuid.uuid4())
    first = client.post("/memory/write", headers={**_headers(), "Idempotency-Key": key}, json=_body("hello"))
    assert first.status_code == 202
    conflict = client.post(
        "/memory/write", headers={**_headers(), "Idempotency-Key": key}, json=_body("something else")
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # the original binding is intact: a verbatim resend of the FIRST body still replays
    replay = client.post("/memory/write", headers={**_headers(), "Idempotency-Key": key}, json=_body("hello"))
    assert replay.status_code == 202
    assert replay.json()["write_id"] == first.json()["write_id"]


def test_different_tenants_may_reuse_the_same_key(client: TestClient) -> None:
    """The idempotency binding is per-tenant: tenant B's key space is separate."""
    key = str(uuid.uuid4())
    a = client.post("/memory/write", headers={**_headers("tenant-a"), "Idempotency-Key": key}, json=_body("a"))
    b = client.post("/memory/write", headers={**_headers("tenant-b"), "Idempotency-Key": key}, json=_body("b"))
    assert a.status_code == 202 and b.status_code == 202
    assert a.json()["write_id"] != b.json()["write_id"]


def test_batch_write_has_the_same_idempotency_contract(client: TestClient) -> None:
    """POST /memory/write:batch replays on match and returns 409 on a conflicting body."""
    key = str(uuid.uuid4())
    body = {"items": [_body("one"), _body("two")]}
    first = client.post("/memory/write:batch", headers={**_headers(), "Idempotency-Key": key}, json=body)
    replay = client.post("/memory/write:batch", headers={**_headers(), "Idempotency-Key": key}, json=body)
    assert first.status_code == 202 and replay.status_code == 202
    assert replay.json() == first.json()

    conflict = client.post(
        "/memory/write:batch",
        headers={**_headers(), "Idempotency-Key": key},
        json={"items": [_body("different")]},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_409_is_a_declared_response_on_the_write_operations(client: TestClient) -> None:
    """openapi.yaml advertises 409 IdempotencyConflict for both write operations."""
    from pathlib import Path

    import yaml

    spec = yaml.safe_load(Path("docs/phase-1.5-api/openapi.yaml").read_text(encoding="utf-8"))
    assert "409" in spec["paths"]["/memory/write"]["post"]["responses"]
    assert "409" in spec["paths"]["/memory/write:batch"]["post"]["responses"]
