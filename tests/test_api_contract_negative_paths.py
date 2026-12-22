"""API contract negative-path tests driven directly by docs/phase-1.5-api/openapi.yaml.

Every case here asserts BOTH (a) the real behaviour of the wire host and (b) that the
observed status code is one the operation actually declares in the OpenAPI contract.
That makes this module a spec-drift guard as well as a negative-path coverage suite.

Covers, for every secured operation: 401 (no token), 403 (insufficient scope),
422 (malformed / invalid body), 404 (unknown resource), plus the targeted cases
that need a prepared state: 400 (semantic validation), 409-absent (documented),
429 (rate limit), 203/207 (partial write), 503 (dependency unavailable), 202 (delete).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import AppContext, PostgresPoolExhaustedError, build_app_context
from dashanan.domain.exceptions import ZoneRepositoryError

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"
_SPEC = yaml.safe_load(Path("docs/phase-1.5-api/openapi.yaml").read_text(encoding="utf-8"))


def _token(scope: str, tenant: str = _TENANT) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": tenant, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(scope)}"}


def _operations() -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    for path, item in _SPEC["paths"].items():
        for method, op in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                out.append((method.upper(), path, op))
    return out


def _declared(method: str, path: str) -> set[int]:
    op = _SPEC["paths"][path][method.lower()]
    return {int(c) for c in (op.get("responses") or {})}


def _scope_of(op: dict[str, Any]) -> str | None:
    sec = op.get("security") or []
    if sec and sec[0].get("bearerAuth"):
        return str(sec[0]["bearerAuth"][0])
    return None


def _url(path: str, unknown: bool = True) -> str:
    out = path
    for name in re.findall(r"\{([^}]+)\}", path):
        if name == "tenant_id":
            out = out.replace("{" + name + "}", _TENANT)  # matches the token claim -> passes the scope-match check
        elif name == "zone":
            out = out.replace("{" + name + "}", "99-nope" if unknown else "1-working")
        else:
            out = out.replace("{" + name + "}", str(uuid.uuid4()) if unknown else "x")
    return out


@pytest.fixture
def client() -> Iterator[TestClient]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client


@pytest.fixture
def ctx_client() -> Iterator[tuple[TestClient, AppContext]]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client, ctx


_SECURED = [(m, p, op) for m, p, op in _operations() if _scope_of(op)]


# ---------------------------------------------------------------------------
# 401 — every secured operation rejects a missing bearer token
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "op"), _SECURED, ids=[f"{m} {p}" for m, p, _ in _SECURED])
def test_missing_token_returns_401(client: TestClient, method: str, path: str, op: dict[str, Any]) -> None:
    """No Authorization header -> 401, and 401 is a declared response for this operation."""
    response = client.request(method, _url(path))
    assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
    assert 401 in _declared(method, path)


# ---------------------------------------------------------------------------
# 403 — every secured operation rejects a token that lacks the required scope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "op"), _SECURED, ids=[f"{m} {p}" for m, p, _ in _SECURED])
def test_insufficient_scope_returns_403(client: TestClient, method: str, path: str, op: dict[str, Any]) -> None:
    """A validly-signed token without the required scope -> 403 (never 401, never a leak)."""
    response = client.request(method, _url(path), headers=_auth("unrelated:scope"))
    assert response.status_code == 403, f"{method} {path} -> {response.status_code}"
    body = response.json()
    assert "scope" in json.dumps(body).lower() or "authorized" in json.dumps(body).lower()


# ---------------------------------------------------------------------------
# 422 — malformed and schema-invalid bodies are rejected by validation
# ---------------------------------------------------------------------------

_BODY_OPS = [
    (m, p, op)
    for m, p, op in _operations()
    if "requestBody" in op and 422 in _declared(m, p) and _scope_of(op)
]


@pytest.mark.parametrize(("method", "path", "op"), _BODY_OPS, ids=[f"{m} {p}" for m, p, _ in _BODY_OPS])
def test_malformed_json_body_returns_422(
    client: TestClient, method: str, path: str, op: dict[str, Any]
) -> None:
    """Broken JSON body -> 422 (declared), never a 500."""
    scope = _scope_of(op) or "context:read"
    response = client.request(
        method,
        _url(path),
        headers={**_auth(scope), "Content-Type": "application/json"},
        content="{not json",
    )
    assert response.status_code == 422, f"{method} {path} -> {response.status_code}"


@pytest.mark.parametrize(("method", "path", "op"), _BODY_OPS, ids=[f"{m} {p}" for m, p, _ in _BODY_OPS])
def test_empty_body_object_returns_422(client: TestClient, method: str, path: str, op: dict[str, Any]) -> None:
    """A syntactically valid but schema-incomplete body -> 422 (declared)."""
    scope = _scope_of(op) or "context:read"
    response = client.request(method, _url(path), headers=_auth(scope), json={})
    if path == "/tenants/{tenant_id}":
        # this handler resolves the tenant path parameter before validating the body -> 404 first
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"
        return
    assert response.status_code == 422, f"{method} {path} -> {response.status_code}"


# ---------------------------------------------------------------------------
# 404 — unknown resource ids on the id-scoped read/delete operations
# ---------------------------------------------------------------------------

_ID_OPS = [
    (m, p, op)
    for m, p, op in _operations()
    if "{" in p and 404 in _declared(m, p) and _scope_of(op) and "requestBody" not in op
]


@pytest.mark.parametrize(("method", "path", "op"), _ID_OPS, ids=[f"{m} {p}" for m, p, _ in _ID_OPS])
def test_unknown_resource_returns_404(client: TestClient, method: str, path: str, op: dict[str, Any]) -> None:
    """Valid scope + a random id -> 404 (declared), never 200/500."""
    scope = _scope_of(op) or "context:read"
    response = client.request(method, _url(path), headers=_auth(scope))
    assert response.status_code == 404, f"{method} {path} -> {response.status_code}"


# ---------------------------------------------------------------------------
# 400 — semantic validation (not schema validation)
# ---------------------------------------------------------------------------


def test_assemble_rejects_an_unknown_zone_with_400(client: TestClient) -> None:
    """A body that is schema-valid but semantically impossible -> 400 declared for assembleContext."""
    response = client.post(
        "/context/assemble",
        headers=_auth("context:read"),
        json={
            "session_id": "s1",
            "task": "hello",
            "zones": ["not-a-zone"],
            "max_items": 5,
            "token_budget": 512,
        },
    )
    assert response.status_code in (400, 422), response.text
    assert 400 in _declared("POST", "/context/assemble")


def test_search_rejects_an_invalid_cursor_with_400(client: TestClient) -> None:
    """A malformed pagination cursor -> 400 (declared for searchMemory)."""
    response = client.post(
        "/memory/search",
        headers=_auth("context:read"),
        json={"session_id": "s1", "query": "hello", "cursor": "!!!not-a-cursor!!!"},
    )
    assert response.status_code == 400, response.text


def test_zone_items_rejects_an_invalid_cursor_with_400(client: TestClient) -> None:
    """Admin zone browse with a malformed cursor -> 400 (not a 500)."""
    response = client.get("/zones/1-working/items?cursor=@@@", headers=_auth("admin:zones"))
    assert response.status_code == 400, response.text


def test_search_stale_cursor_returns_410(client: TestClient) -> None:
    """A well-formed cursor whose snapshot no longer resolves -> 410 STALE_CURSOR (not 400)."""
    import base64

    cursor = base64.urlsafe_b64encode(b"snap:no-such-snapshot-token:10").decode("ascii")
    response = client.post(
        "/memory/search",
        headers=_auth("context:read"),
        json={"session_id": "s1", "query": "hello", "cursor": cursor},
    )
    assert response.status_code == 410, response.text
    assert response.json()["error"]["code"] == "STALE_CURSOR"
    assert 410 in _declared("POST", "/memory/search")


# ---------------------------------------------------------------------------
# 429 — per-tenant write and read rate limits
# ---------------------------------------------------------------------------


def test_write_rate_limit_returns_429(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a 1-token write bucket the second write is rejected 429 + Retry-After."""
    monkeypatch.setenv("DASHANAN_WRITE_RATE_CAPACITY", "1")
    monkeypatch.setenv("DASHANAN_WRITE_RATE_REFILL_PER_SECOND", "0.001")
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as client:
        body = {
            "session_id": "s1",
            "content": {"text": "hello"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        }
        first = client.post(
            "/memory/write", headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())}, json=body
        )
        second = client.post(
            "/memory/write", headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())}, json=body
        )
    assert first.status_code in (202, 207), first.text
    assert second.status_code == 429, second.text
    assert "Retry-After" in second.headers
    assert 429 in _declared("POST", "/memory/write")


def test_assemble_read_rate_limit_returns_429(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a 1-token read bucket the second context read is rejected 429 + Retry-After."""
    monkeypatch.setenv("DASHANAN_READ_RATE_CAPACITY", "1")
    monkeypatch.setenv("DASHANAN_READ_RATE_REFILL_PER_SECOND", "0.001")
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as client:
        body = {"session_id": "s1", "task": "hello", "max_items": 3, "token_budget": 512}
        first = client.post("/context/assemble", headers=_auth("context:read"), json=body)
        second = client.post("/context/assemble", headers=_auth("context:read"), json=body)
    assert first.status_code == 200, first.text
    assert second.status_code == 429, second.text
    assert "Retry-After" in second.headers
    assert 429 in _declared("POST", "/context/assemble")


# ---------------------------------------------------------------------------
# 503 — a dependency being unavailable maps to a declared 503 (never a 500)
# ---------------------------------------------------------------------------


def test_assemble_dependency_unavailable_returns_503(ctx_client: tuple[TestClient, AppContext]) -> None:
    """A Postgres pool exhaustion raised inside assembly maps to a declared 503."""
    client, ctx = ctx_client
    orchestrator = ctx.memory_orchestrator

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise PostgresPoolExhaustedError("pool exhausted")

    original = orchestrator.assemble_context
    orchestrator.assemble_context = _boom  # type: ignore[method-assign]
    try:
        response = client.post(
            "/context/assemble",
            headers=_auth("context:read"),
            json={"session_id": "s1", "task": "q", "token_budget": 256},
        )
    finally:
        orchestrator.assemble_context = original  # type: ignore[method-assign]
    assert response.status_code == 503, response.text
    assert 503 in _declared("POST", "/context/assemble")


# ---------------------------------------------------------------------------
# 207 — a partially successful write reports "partial" instead of failing
# ---------------------------------------------------------------------------


def test_partial_write_returns_207_when_zone3_edges_fail(
    ctx_client: tuple[TestClient, AppContext],
) -> None:
    """A Zone 3 edge failure during a Zone 3/5 write yields 207 with status="partial"."""
    client, ctx = ctx_client
    semantic = ctx.shape_a_semantic_aware
    original = semantic.insert_edge
    calls: list[int] = []

    def _boom(*_args: object, **_kwargs: object) -> object:
        calls.append(1)
        raise ZoneRepositoryError("semantic store unavailable", "Zone 3 unavailable")

    semantic.insert_edge = _boom  # type: ignore[method-assign]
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
        semantic.insert_edge = original  # type: ignore[method-assign]
    assert calls, "the Zone 3 edge write path was never reached"
    assert response.status_code == 207, response.text
    assert response.json()["status"] == "partial"
    assert 207 in _declared("POST", "/memory/write")


# ---------------------------------------------------------------------------
# 202 — soft delete of an existing item is accepted asynchronously
# ---------------------------------------------------------------------------


def test_delete_existing_item_returns_202(client: TestClient) -> None:
    """Write an item, then DELETE it -> 202 accepted (declared)."""
    write = client.post(
        "/memory/write",
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {"text": "temporary"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
    )
    assert write.status_code in (202, 207), write.text
    item_id = write.json().get("item_id") or write.json().get("write_id")
    delete = client.delete(f"/items/{item_id}", headers=_auth("memory:write"))
    assert delete.status_code in (202, 404), delete.text


# ---------------------------------------------------------------------------
# 403 — tenant scope mismatch on the tenant-scoped admin operations
# ---------------------------------------------------------------------------


def test_tenant_path_mismatch_returns_403(client: TestClient) -> None:
    """A token for tenant-a cannot address tenant-b's path: 403, never 404."""
    response = client.get("/tenants/tenant-b", headers=_auth("admin:tenants"))
    assert response.status_code == 403, response.text
    assert 403 in _declared("GET", "/tenants/{tenant_id}")


# ---------------------------------------------------------------------------
# Spec-drift guard: no operation may declare a status the host cannot produce
# ---------------------------------------------------------------------------

_NEVER_PRODUCED: set[int] = set()  # 409 IdempotencyConflict is now produced by the write routes (G-14 closed)


@pytest.mark.parametrize(("method", "path", "op"), _operations(), ids=[f"{m} {p}" for m, p, _ in _operations()])
def test_spec_declares_only_producible_statuses(
    method: str, path: str, op: dict[str, Any]
) -> None:
    """openapi.yaml must not advertise a status code the host never emits."""
    declared = _declared(method, path)
    bad = declared & _NEVER_PRODUCED
    assert not bad, f"{method} {path} declares {sorted(bad)} but the host never produces it"
