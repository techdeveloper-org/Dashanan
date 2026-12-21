"""Remaining audit-v4 partials: SoA, budgets, idempotency default, read limit, headers, attribution."""

from __future__ import annotations

import json
import random
import statistics
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.context_assembly_request import ContextAssemblyRequest
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.tenant_credential import sign_tenant_credential
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex
from dashanan.mcp.server import DashananMCPServer, idempotency_path_from_env

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"


class _LocalProvider:
    """Local embedding double."""

    is_local = True
    model_id = "fake-embed-v1"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(scope: str, tenant: str = _TENANT) -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant: str = _TENANT) -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant)}"}


def _ctx(provider: object = None) -> Any:
    """Shape A context."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def test_numpy_cache_is_float32_column_major_soa() -> None:
    """The fast-path matrix is float32 column-major (structure-of-arrays across vectors)."""
    index = InMemoryVectorIndex()
    index.upsert(
        VectorEntry(
            tenant_id="t",
            item_id="a",
            source_zone=ZoneId.EPISODIC,
            model_id="m",
            vector=(0.5, 0.25, 0.125, 0.0625),
        )
    )
    index.search("t", (0.5, 0.25, 0.125, 0.0625), top_k=1)
    matrix = index._matrix_cache["t"][2]
    assert str(matrix.dtype) == "float32"
    assert matrix.flags["F_CONTIGUOUS"] is True
    assert index.cache_nbytes("t") == matrix.nbytes + 4 + 4


def test_vector_search_meets_hld_12e_retrieval_budget() -> None:
    """Vector search median stays well inside the HLD 12E 20 ms retrieval budget."""
    rng = random.Random(7)
    index = InMemoryVectorIndex()
    for i in range(1000):
        index.upsert(
            VectorEntry(
                tenant_id="b",
                item_id=f"i{i}",
                source_zone=ZoneId.EPISODIC,
                model_id="m",
                vector=tuple(rng.uniform(-1, 1) for _ in range(64)),
            )
        )
    query = tuple(rng.uniform(-1, 1) for _ in range(64))
    index.search("b", query, 10)
    samples = []
    for _ in range(25):
        started = time.perf_counter()
        index.search("b", query, 10)
        samples.append((time.perf_counter() - started) * 1000.0)
    assert statistics.median(samples) < 20.0


def test_context_assemble_meets_hld_12e_budget() -> None:
    """Lexical assembly median stays inside the HLD 12E 150 ms Profile C budget."""
    ctx = _ctx()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for seq in range(20):
        ctx.shape_a_episodic.append(
            Episode(
                tenant_id="t1",
                session_id="s1",
                episode_id=f"ep-{seq}",
                seq=seq,
                occurred_at=now,
                written_at=now,
                payload=f"launch code fact {seq}",
                actors=(),
                token_count=5,
                state=EpisodeState.ACTIVE,
                score_terms={},
            )
        )
    credential = sign_tenant_credential(
        secret=_TENANT_KEY, tenant_id="t1", issued_at=datetime.now(UTC)
    )
    request = ContextAssemblyRequest(
        tenant_id="t1",
        session_id="s1",
        task="launch code",
        token_budget=512,
        tenant_credential=credential,
    )
    ctx.memory_orchestrator.assemble_context(request)
    samples = []
    for _ in range(15):
        started = time.perf_counter()
        ctx.memory_orchestrator.assemble_context(request)
        samples.append((time.perf_counter() - started) * 1000.0)
    assert statistics.median(samples) < 150.0


def test_idempotency_path_defaults_next_to_shape_a_db(tmp_path: Path, monkeypatch) -> None:
    """Without explicit env, idempotency file derives from DASHANAN_SHAPE_A_DB."""
    monkeypatch.delenv("DASHANAN_MCP_IDEMPOTENCY_FILE", raising=False)
    monkeypatch.delenv("DASHANAN_SHAPE_A_DB", raising=False)
    assert idempotency_path_from_env() is None
    db_path = tmp_path / "shape_a.db"
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(db_path))
    assert idempotency_path_from_env() == f"{db_path}.mcp-idempotency.json"
    monkeypatch.setenv("DASHANAN_MCP_IDEMPOTENCY_FILE", str(tmp_path / "explicit.json"))
    assert idempotency_path_from_env() == str(tmp_path / "explicit.json")


def test_idempotency_replay_works_with_derived_default_path(tmp_path: Path, monkeypatch) -> None:
    """A server using the derived path replays across restarts."""
    db_path = tmp_path / "shape_a.db"
    monkeypatch.delenv("DASHANAN_MCP_IDEMPOTENCY_FILE", raising=False)
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(db_path))
    derived = idempotency_path_from_env()
    assert derived is not None
    ctx = _ctx(_LocalProvider())
    first = DashananMCPServer(ctx, tenant_id="t-idem", idempotency_path=derived)
    for message in (
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ):
        first.handle(message)
    original = json.loads(
        first.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "memory_remember", "arguments": {"text": "idem fact", "idempotency_key": "k1"}},
            }
        )["result"]["content"][0]["text"]
    )
    second = DashananMCPServer(ctx, tenant_id="t-idem", idempotency_path=derived)
    for message in (
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ):
        second.handle(message)
    replay = json.loads(
        second.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "memory_remember", "arguments": {"text": "idem fact", "idempotency_key": "k1"}},
            }
        )["result"]["content"][0]["text"]
    )
    assert replay["item_id"] == original["item_id"]
    assert replay["idempotent_replay"] is True


def test_read_routes_are_rate_limited_with_retry_after(monkeypatch) -> None:
    """Read rate limiter returns 429 + Retry-After when its bucket is empty."""
    monkeypatch.setenv("DASHANAN_READ_RATE_CAPACITY", "2")
    monkeypatch.setenv("DASHANAN_READ_RATE_REFILL_PER_SECOND", "0.001")
    app = create_app(_ctx())
    payload = {"session_id": "s", "task": "q", "token_budget": 128}
    statuses = []
    with TestClient(app) as client:
        for _ in range(3):
            response = client.post("/context/assemble", json=payload, headers=_auth("context:read"))
            statuses.append(response.status_code)
            last = response
        write = client.post(
            "/memory/write",
            json={
                "session_id": "s2",
                "content": {"text": "write still allowed"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
    assert statuses == [200, 200, 429]
    assert int(last.headers["Retry-After"]) >= 1
    assert write.status_code == 202


def test_security_headers_present_on_success_and_auth_failure(monkeypatch) -> None:
    """SecurityHeadersMiddleware adds baseline headers to every response."""
    monkeypatch.delenv("DASHANAN_READ_RATE_CAPACITY", raising=False)
    app = create_app(_ctx())
    with TestClient(app) as client:
        ok = client.get("/healthz")
        unauth = client.post("/context/assemble", json={"session_id": "s", "task": "t", "token_budget": 10})
    for response in (ok, unauth):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["cache-control"] == "no-store"
    assert unauth.status_code == 401


def test_entity_refs_subject_attribution_feeds_erasure(monkeypatch) -> None:
    """A write with an entity_refs subject (no provenance.subject_id) is erasable."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    with TestClient(app) as client:
        written = client.post(
            "/memory/write",
            json={
                "session_id": "s1",
                "content": {
                    "text": "entity attributed fact",
                    "zone_hint": "2-episodic",
                    "entity_refs": [
                        {"role": "subject", "entity_id": "person-7"},
                        {"role": "object", "entity_id": "thing-1"},
                    ],
                    "predicate": "likes",
                    "subject_scope": "person-7",
                    "retrieval_context_hash": "0" * 64,
                },
                "provenance": {
                    "source_type": "user_stated",
                    "purpose": "qa",
                    "retrieval_context_hash": "0" * 64,
                },
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert written.status_code == 202, written.text
        mapped = ctx.shape_a_subject_index.items_for_subject(_TENANT, "person-7")
        assert mapped != ()
        erased = client.delete(
            f"/tenants/{_TENANT}/subjects/person-7", headers=_auth("admin:tenants")
        )
        assert erased.status_code == 202, erased.text
    assert ctx.shape_a_semantic.find_edges_by_subject(_TENANT, "person-7") == []
    assert ctx.entity_memory_repository.get_entity(_TENANT, "person-7") is None
    assert ctx.shape_a_subject_index.items_for_subject(_TENANT, "person-7") == ()


def test_mcp_remember_subject_id_is_erasable(monkeypatch) -> None:
    """memory_remember subject_id attributes the item and erasure removes it."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    server = DashananMCPServer(ctx, tenant_id=_TENANT)
    for message in (
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ):
        server.handle(message)
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "memory_remember",
                "arguments": {"text": "mcp subject fact", "subject_id": "person-mcp"},
            },
        }
    )
    item_id = json.loads(response["result"]["content"][0]["text"])["item_id"]
    assert ctx.shape_a_subject_index.items_for_subject(_TENANT, "person-mcp") == (item_id,)
    with TestClient(app) as client:
        erased = client.delete(
            f"/tenants/{_TENANT}/subjects/person-mcp", headers=_auth("admin:tenants")
        )
        assert erased.status_code == 202, erased.text
    assert ctx.shape_a_episodic.get_episode(_TENANT, item_id) is None
