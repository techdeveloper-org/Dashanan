"""Elite API security tests: 429 + Retry-After, BOLA/BOPLA, deep JSON."""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _token(scope: str, tenant_id: str = "tenant-a") -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant_id: str = "tenant-a") -> dict[str, str]:
    """Build the Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant_id)}"}


def _ctx() -> Any:
    """Build a Shape A context."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )


def _write_payload(text: str = "hello world") -> dict[str, Any]:
    """One valid episodic write payload."""
    return {
        "session_id": f"s-{uuid.uuid4().hex[:8]}",
        "content": {"text": text, "zone_hint": "2-episodic"},
        "provenance": {"source_type": "user_stated", "purpose": "qa"},
    }


def test_write_rate_limit_returns_429_with_retry_after(monkeypatch) -> None:
    """After the bucket is empty, writes get 429 with a Retry-After header."""
    monkeypatch.setenv("DASHANAN_WRITE_RATE_CAPACITY", "2")
    monkeypatch.setenv("DASHANAN_WRITE_RATE_REFILL_PER_SECOND", "0.001")
    app = create_app(_ctx())
    statuses = []
    with TestClient(app) as client:
        for _ in range(3):
            response = client.post(
                "/memory/write",
                json=_write_payload(),
                headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
            )
            statuses.append(response.status_code)
            last = response
    assert statuses[:2] == [202, 202]
    assert last.status_code == 429
    assert last.json()["error"]["code"] == "RATE_LIMITED"
    assert int(last.headers["Retry-After"]) >= 1


def test_invalid_rate_limit_env_fails_closed(monkeypatch) -> None:
    """A non-numeric or non-positive rate limit env value stops app construction."""
    monkeypatch.setenv("DASHANAN_WRITE_RATE_CAPACITY", "zero")
    try:
        create_app(_ctx())
    except ValueError:
        pass
    else:
        raise AssertionError("invalid rate limit env must raise")


def test_wrong_scope_is_rejected_before_any_write(monkeypatch) -> None:
    """BOPLA: a context:read token cannot write memory."""
    monkeypatch.delenv("DASHANAN_WRITE_RATE_CAPACITY", raising=False)
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            json=_write_payload(),
            headers={**_auth("context:read"), "Idempotency-Key": str(uuid.uuid4())},
        )
    assert response.status_code == 403


def test_cross_tenant_item_read_is_denied(monkeypatch) -> None:
    """BOLA: tenant B's item cannot be read with tenant A's token."""
    monkeypatch.delenv("DASHANAN_WRITE_RATE_CAPACITY", raising=False)
    app = create_app(_ctx())
    with TestClient(app) as client:
        created = client.post(
            "/memory/write",
            json=_write_payload("tenant b secret"),
            headers={**_auth("memory:write", "tenant-b"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert created.status_code == 202, created.text
        write_id = created.json()["write_id"]
        other = client.get(f"/items/{write_id}", headers={**_auth("context:read", "tenant-a")})
    assert other.status_code in (403, 404), other.text
    assert "tenant b secret" not in other.text


def test_deeply_nested_json_never_returns_500(monkeypatch) -> None:
    """A deeply nested JSON body is rejected with a 4xx status, never a crash."""
    monkeypatch.delenv("DASHANAN_WRITE_RATE_CAPACITY", raising=False)
    app = create_app(_ctx())
    nested: Any = "leaf"
    for _ in range(1200):
        nested = [nested]
    body = '{"session_id": "s1", "content": {"text": ' + ("[" * 1200) + '"x"' + ("]" * 1200) + '}, "provenance": {"source_type": "user_stated", "purpose": "qa"}}'
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            content=body.encode(),
            headers={
                **_auth("memory:write"),
                "Idempotency-Key": str(uuid.uuid4()),
                "Content-Type": "application/json",
            },
        )
    assert 400 <= response.status_code < 500, response.status_code


def test_api_audit_middleware_writes_hashed_actor_entry(tmp_path, monkeypatch) -> None:
    """Every HTTP request appends an audit line with hashed actor and outcome."""
    import json

    audit_path = tmp_path / "api_audit.jsonl"
    monkeypatch.setenv("DASHANAN_AUDIT_LOG", str(audit_path))
    monkeypatch.setenv("DASHANAN_AUDIT_SALT", "salt")
    del_env = "DASHANAN_WRITE_RATE_CAPACITY"
    monkeypatch.delenv(del_env, raising=False)
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    routes = {entry["route"] for entry in lines}
    assert "GET /healthz" in routes
    entry = next(entry for entry in lines if entry["route"] == "GET /healthz")
    assert entry["outcome"] == "200"
    assert len(entry["actor"]) == 16
    assert "anonymous" not in audit_path.read_text(encoding="utf-8")
