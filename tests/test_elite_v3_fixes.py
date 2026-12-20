"""Tests for elite audit v3 fixes: readyz, metrics, provenance, config, dims, calibration."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.lifecycle_worker import LifecycleWorker
from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider
from dashanan.infrastructure.hnsw_vector_index import SwitchingVectorIndex
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex
from dashanan.infrastructure.sqlite_shape_a import SqliteEpisodicRepository
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_NOW = "2026-06-01T12:00:00+00:00"


class _LocalProvider:
    """Local embedding double with configurable calibration."""

    is_local = True
    model_id = "fake-embed-v1"

    def __init__(self, calibration: tuple[float, float] | None = None) -> None:
        self.cosine_calibration = calibration

    def embed_text(self, text: str, **_kwargs: object) -> list[float]:
        """Return a fixed 4-d vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(scope: str, tenant: str = "tenant-a") -> str:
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


def _auth(scope: str, tenant: str = "tenant-a") -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant)}"}


def _ctx(provider: object = None) -> AppContext:
    """Shape A context."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def _init(server: DashananMCPServer) -> None:
    """Complete the MCP handshake."""
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})


def _call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call one MCP tool."""
    response = server.handle(
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert response is not None
    return response


def _write(client: TestClient, text: str = "hello world") -> str:
    """POST one episodic write and return the write id."""
    response = client.post(
        "/memory/write",
        json={
            "session_id": f"s-{uuid.uuid4().hex[:6]}",
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 202, response.text
    return response.json()["write_id"]


# ---------------------------------------------------------------- readyz


def test_readyz_probes_all_eight_zones_healthy() -> None:
    """Readyz reports all 8 zone adapters (incl. retrieval_index) after live probes."""
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert set(body["adapters"]) == {
        "working",
        "procedural",
        "entity",
        "episodic",
        "semantic",
        "retrieval_index",
        "provenance",
        "consolidation",
    }
    assert all(status == "healthy" for status in body["adapters"].values())


def test_readyz_reports_down_and_503_when_a_probe_fails(monkeypatch) -> None:
    """A failing adapter makes readyz return 503 with that zone marked down."""
    ctx = _ctx()
    app = create_app(ctx)

    def broken_fetch(_query: object) -> list:
        raise RuntimeError("store down")

    monkeypatch.setattr(ctx.shape_a_retrieval_index, "fetch", broken_fetch)
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["adapters"]["retrieval_index"] == "down"
    assert body["adapters"]["episodic"] == "healthy"


# ---------------------------------------------------------------- metrics


def test_metrics_endpoint_exposes_http_and_mcp_metrics() -> None:
    """GET /metrics renders counters, latency histogram buckets and MCP tool counts."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    server = DashananMCPServer(ctx, tenant_id="metrics-tenant")
    _init(server)
    _call(server, "memory_stats", {})
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert client.get("/readyz").status_code == 200
        _write(client, "metrics probe item")
        metrics = client.get("/metrics", headers=_auth("admin:zones"))
    assert metrics.status_code == 200
    body = metrics.text
    assert "dashanan_postgres_available 0" in body
    assert 'dashanan_http_requests_total{method="GET",route="/readyz",status="200"} 2' in body
    assert "dashanan_http_request_duration_ms_bucket{" in body
    assert 'le="+Inf"' in body
    assert 'dashanan_mcp_tool_calls_total{tool="memory_stats",outcome="ok"} 1' in body


# ---------------------------------------------------------------- item model


def test_get_item_returns_stored_score_terms_not_mirror() -> None:
    """GET /items/{id} serves the real stored six-term score breakdown."""
    app = create_app(_ctx(_LocalProvider()))
    with TestClient(app) as client:
        write_id = _write(client, "stored terms probe")
        response = client.get(f"/items/{write_id}", headers=_auth("context:read"))
    assert response.status_code == 200, response.text
    terms = response.json()["score_terms"]
    assert terms["importance"] == 0.5
    assert terms["recency"] > 0.99
    assert len({round(value, 6) for value in terms.values()}) >= 4


# ---------------------------------------------------------------- MCP provenance


def test_mcp_recall_returns_minimized_provenance_by_default() -> None:
    """memory_recall items carry token_count and a provenance block by default."""
    ctx = _ctx(_LocalProvider())
    server = DashananMCPServer(ctx, tenant_id="prov-tenant")
    _init(server)
    remembered = json.loads(_call(server, "memory_remember", {"text": "provenance fact", "session_id": "s1"})["result"]["content"][0]["text"])
    recalled = json.loads(
        _call(server, "memory_recall", {"query": "provenance fact", "session_id": "s1"})["result"]["content"][0]["text"]
    )
    item = next(entry for entry in recalled["items"] if entry["item_id"] == remembered["item_id"])
    assert item["token_count"] >= 1
    provenance = item["provenance"]
    assert provenance["source_type"] == "user_stated"
    assert 0.0 <= provenance["confidence"] <= 1.0
    assert set(provenance) == {"source_type", "confidence", "write_timestamp", "change"}


def test_mcp_recall_can_omit_provenance_and_rejects_non_bool() -> None:
    """include_provenance=false omits the block; a non-boolean is -32602."""
    ctx = _ctx(_LocalProvider())
    server = DashananMCPServer(ctx, tenant_id="prov-tenant")
    _init(server)
    _call(server, "memory_remember", {"text": "fact without provenance", "session_id": "s1"})
    omitted = json.loads(
        _call(
            server,
            "memory_recall",
            {"query": "fact", "session_id": "s1", "include_provenance": False},
        )["result"]["content"][0]["text"]
    )
    assert all("provenance" not in item for item in omitted["items"])
    bad = _call(server, "memory_recall", {"query": "fact", "include_provenance": "yes"})
    assert bad["error"]["code"] == -32602


# ---------------------------------------------------------------- config/backend


def test_shape_a_env_forces_offline_even_with_a_pool(monkeypatch) -> None:
    """DASHANAN_SHAPE=A forces postgres_pool to None (Shape A explicit)."""
    monkeypatch.setenv("DASHANAN_SHAPE", "A")
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=object(),
    )
    assert ctx.postgres_available is False
    assert ctx.postgres_pool is None


def test_default_vector_backend_switches_and_env_flat_keeps_flat(monkeypatch) -> None:
    """Composition default is the flat->HNSW switch; DASHANAN_VECTOR_BACKEND=flat opts out."""
    monkeypatch.delenv("DASHANAN_VECTOR_BACKEND", raising=False)
    ctx = _ctx()
    assert isinstance(ctx.shape_a_retrieval_index._vector_index, SwitchingVectorIndex)
    monkeypatch.setenv("DASHANAN_VECTOR_BACKEND", "flat")
    flat_ctx = _ctx()
    assert isinstance(flat_ctx.shape_a_retrieval_index._vector_index, InMemoryVectorIndex)


def test_sqlite_schema_creates_explicit_indexes(tmp_path: Path) -> None:
    """SQLite Shape A creates the documented secondary indexes idempotently."""
    db_path = tmp_path / "indexes.db"
    SqliteEpisodicRepository(db_path, clock=__import__("dashanan.infrastructure.system_clock", fromlist=["SystemClock"]).SystemClock())
    SqliteEpisodicRepository(db_path, clock=__import__("dashanan.infrastructure.system_clock", fromlist=["SystemClock"]).SystemClock())
    conn = sqlite3.connect(str(db_path))
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()
    for expected in (
        "idx_episodes_tenant_session",
        "idx_episodes_episode_id",
        "idx_provenance_tenant_item",
        "idx_working_tenant_session",
        "idx_episode_access_tenant",
    ):
        assert expected in names


# ---------------------------------------------------------------- worker lock


def test_lifecycle_worker_serialises_overlapping_sweeps() -> None:
    """Two concurrent run_once calls never execute jobs at the same time."""
    active = {"now": 0, "max": 0}
    guard = threading.Lock()
    runs = {"count": 0}

    def job() -> dict[str, Any]:
        with guard:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            runs["count"] += 1
        time.sleep(0.05)
        with guard:
            active["now"] -= 1
        return {}

    worker = LifecycleWorker({"slow": job})
    threads = [threading.Thread(target=worker.run_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert runs["count"] == 2
    assert active["max"] == 1


# ---------------------------------------------------------------- dimensions & calibration


def test_embedding_provider_rejects_dimension_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """expected_dimension mismatches raise EmbeddingProviderError without retry loops."""
    body = json.dumps({"data": [{"embedding": [0.1, 0.2, 0.3]}]}).encode()

    class _Response:
        def read(self) -> bytes:
            return body

        def __enter__(self) -> _Response:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Response())
    provider = ArcEmbeddingProvider(retry_backoff_seconds=0.0, expected_dimension=4)
    with pytest.raises(EmbeddingProviderError) as excinfo:
        provider.embed_text("dimension test")
    assert "dimension mismatch" in str(excinfo.value)
    assert "expected 4, got 3" in str(excinfo.value)


def test_vector_index_rejects_dimension_mismatch_within_tenant() -> None:
    """A tenant collection cannot mix vector dimensions."""
    index = InMemoryVectorIndex()
    index.upsert(
        VectorEntry(tenant_id="t", item_id="a", source_zone=ZoneId.EPISODIC, model_id="m", vector=(1.0, 0.0))
    )
    with pytest.raises(ValueError, match="dimension mismatch"):
        index.upsert(
            VectorEntry(tenant_id="t", item_id="b", source_zone=ZoneId.EPISODIC, model_id="m", vector=(1.0, 0.0, 0.0))
        )


def test_provider_calibration_resolves_from_env_file_and_validates(monkeypatch, tmp_path: Path) -> None:
    """Calibration comes from explicit arg, JSON file, or env vars; bad ranges fail."""
    explicit = ArcEmbeddingProvider(cosine_calibration=(0.2, 0.8))
    assert explicit.cosine_calibration == (0.2, 0.8)
    assert explicit.is_calibrated is True
    assert explicit.cos_min == 0.2 and explicit.cos_max == 0.8
    uncalibrated = ArcEmbeddingProvider()
    assert uncalibrated.cosine_calibration is None
    assert uncalibrated.cos_min == 0.0 and uncalibrated.cos_max == 1.0
    calibration_file = tmp_path / "cal.json"
    calibration_file.write_text(json.dumps({"all-minilm-l6-v2": {"cos_min": -0.05, "cos_max": 0.45}}), encoding="utf-8")
    monkeypatch.setenv("DASHANAN_EMBEDDING_CALIBRATION_FILE", str(calibration_file))
    loaded = ArcEmbeddingProvider()
    assert loaded.cosine_calibration == (-0.05, 0.45)
    monkeypatch.delenv("DASHANAN_EMBEDDING_CALIBRATION_FILE")
    monkeypatch.setenv("DASHANAN_EMBEDDING_COS_MIN", "0.1")
    monkeypatch.setenv("DASHANAN_EMBEDDING_COS_MAX", "0.9")
    env_loaded = ArcEmbeddingProvider()
    assert env_loaded.cosine_calibration == (0.1, 0.9)
    with pytest.raises(ValueError):
        ArcEmbeddingProvider(cosine_calibration=(0.9, 0.1))


def test_rotation_runtime_uses_provider_calibration() -> None:
    """The Shape A scoring path picks up the embedding provider's calibration."""
    ctx = _ctx(_LocalProvider(calibration=(0.15, 0.75)))
    assert ctx.episodic_rotation_runtime.score_calibration() == (0.15, 0.75)
    assert _ctx(_LocalProvider(calibration=None)).episodic_rotation_runtime.score_calibration() == (0.0, 1.0)


def test_batch_write_embeds_and_indexes_every_item() -> None:
    """POST /memory/write:batch embeds and Zone-6 indexes every item."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    items = [
        {
            "session_id": "batch",
            "content": {"text": f"batch item number {i}", "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        }
        for i in range(3)
    ]
    with TestClient(app) as client:
        response = client.post(
            "/memory/write:batch",
            json={"items": items},
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
    assert response.status_code == 202, response.text
    snapshot = ctx.shape_a_retrieval_index.catalog_snapshot("tenant-a")
    assert len(snapshot) == 3
    assert {entry["text"] for entry in snapshot} == {f"batch item number {i}" for i in range(3)}


def test_float32_cache_reports_bytes() -> None:
    """The numpy cache is float32 and exposes its measured byte footprint."""
    index = InMemoryVectorIndex()
    index.upsert(
        VectorEntry(tenant_id="t", item_id="a", source_zone=ZoneId.EPISODIC, model_id="m", vector=(0.5, 0.5, 0.5, 0.5))
    )
    index.search("t", (0.5, 0.5, 0.5, 0.5), top_k=1)
    # matrix 1x4 float32 = 16 bytes, norms 4, timestamps 4
    assert index.cache_nbytes("t") == 24


def test_calibration_script_computes_p1_p99_pairwise_bounds() -> None:
    """calibrate_embeddings.compute_calibration reports p1/p99 over all pairs."""
    from scripts.calibrate_embeddings import compute_calibration

    report = compute_calibration([(1.0, 0.0), (0.0, 1.0), (1.0, 1.0)])
    assert report["sample_size"] == 3
    assert report["pairs"] == 3
    assert -1.0 <= report["cos_min"] <= report["cos_max"] <= 1.0
    empty = compute_calibration([(1.0, 0.0)])
    assert empty["pairs"] == 0 and empty["cos_min"] is None
