"""Audit v7 fixes: Zone 6 rebuild/restart, HTTP multi-tenant sessions, idempotency merge."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.application.zone6_projection import (
    collect_source_projections,
    rebuild_zone6_from_sources,
)
from dashanan.domain.entity_record import EntityAttributeRecord  # noqa: F401
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.procedure import Procedure, hash_task_signature
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.sqlite_shape_a import SqliteHybridRetrievalIndexRepository
from dashanan.mcp.http_transport import MCPHTTPServer, build_http_server
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _FakeEmbedding:
    model_id = "fake-embed-v1"
    is_local = True

    def __init__(self) -> None:
        self.calls = 0

    def embed_text(self, text: str, **_kwargs: object) -> tuple[float, ...]:
        self.calls += 1
        bucket = sum(ord(ch) for ch in text) % 4
        return tuple(1.0 if i == bucket else 0.0 for i in range(4))


def _ctx(provider: object = None) -> AppContext:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider or _FakeEmbedding(),
    )


def _token(scope: str, tenant_id: str = "tenant-a") -> str:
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
    return {"Authorization": f"Bearer {_token(scope, tenant_id)}"}


def _episode(seq: int = 0, state: EpisodeState = EpisodeState.ACTIVE) -> Episode:
    return Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=f"ep-{seq}",
        seq=seq,
        occurred_at=_NOW,
        written_at=_NOW,
        payload=f"episode payload {seq}",
        actors=("user",),
        token_count=8,
        state=state,
    )


def test_zone6_sqlite_cache_reloads_after_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DASHANAN_SHAPE", "A")
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(tmp_path / "shape_a.sqlite3"))
    provider = _FakeEmbedding()
    ctx1 = _ctx(provider)
    assert isinstance(ctx1.shape_a_retrieval_index, SqliteHybridRetrievalIndexRepository)
    ctx1.shape_a_retrieval_index.index_item(
        tenant_id="t1",
        item_id="item-1",
        source_zone=ZoneId.EPISODIC,
        text="durable projection text",
        vector=(1.0, 0.0, 0.0, 0.0),
        model_id=provider.model_id,
        updated_at=_NOW,
    )
    ctx2 = _ctx(provider)
    snapshot = ctx2.shape_a_retrieval_index.catalog_snapshot("t1")
    assert [entry["item_id"] for entry in snapshot] == ["item-1"]
    assert snapshot[0]["text"] == "durable projection text"
    assert snapshot[0]["model_id"] == provider.model_id
    hits = ctx2.shape_a_retrieval_index.fetch(
        ZoneQuery(
            tenant_id="t1",
            task="durable projection",
            query_embedding=(1.0, 0.0, 0.0, 0.0),
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert any(item.item_id == "item-1" for item in hits)


def test_rebuild_zone6_from_sources_restores_all_source_zones() -> None:
    provider = _FakeEmbedding()
    ctx = _ctx(provider)
    episode = _episode(0)
    ctx.shape_a_episodic.append(episode)
    ctx.shape_a_semantic.insert_edge(
        SemanticEdge(
            tenant_id="t1",
            edge_id="edge-1",
            subject_ref="entity-a",
            predicate="likes",
            object_ref="entity-b",
        )
    )
    ctx.shape_a_semantic.insert_general_fact(
        GeneralFact(
            tenant_id="t1",
            fact_id="fact-1",
            statement="entity-a is a city in entity-b",
            subject_scope="world",
        )
    )
    signature = hash_task_signature("deploy service")
    ctx.procedural_repository.commit(
        Procedure(
            tenant_id="t1",
            task_signature_hash=signature,
            steps=("build", "test", "deploy"),
            success_count=1,
            failure_count=0,
            last_used_at=_NOW,
        )
    )
    ctx.entity_memory_repository.write_attribute(
        "t1", "entity-a", "plan", "pro", "prov-entity"
    )
    desired = collect_source_projections(ctx, "t1")
    assert set(desired) == {episode.episode_id, "edge-1", "fact-1", signature, "entity-a"}

    empty_index = _ctx(provider)
    empty_index.shape_a_episodic = ctx.shape_a_episodic
    empty_index.shape_a_semantic = ctx.shape_a_semantic
    empty_index.procedural_repository = ctx.procedural_repository
    empty_index.entity_memory_repository = ctx.entity_memory_repository
    outcome = rebuild_zone6_from_sources(empty_index, tenant_id="t1", force=True)
    assert outcome["reindexed"] == 5
    assert outcome["dropped"] == 0
    snapshot = empty_index.shape_a_retrieval_index.catalog_snapshot("t1")
    zones = {
        entry["source_zone"].value
        if hasattr(entry["source_zone"], "value")
        else str(entry["source_zone"])
        for entry in snapshot
    }
    assert {"episodic", "semantic", "procedural", "entity"} <= zones

    archived = Episode(
        tenant_id=episode.tenant_id,
        session_id=episode.session_id,
        episode_id=episode.episode_id,
        seq=episode.seq,
        occurred_at=episode.occurred_at,
        written_at=episode.written_at,
        payload=episode.payload,
        actors=episode.actors,
        token_count=episode.token_count,
        state=EpisodeState.ARCHIVED,
    )
    ctx.shape_a_episodic.replace_episode(archived)
    second = rebuild_zone6_from_sources(empty_index, tenant_id="t1", force=False)
    assert second["dropped"] == 1
    assert episode.episode_id not in {
        entry["item_id"] for entry in empty_index.shape_a_retrieval_index.catalog_snapshot("t1")
    }


def test_reindex_zone_after_restart_restores_empty_index_from_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = str(tmp_path / "shape_a.sqlite3")
    monkeypatch.setenv("DASHANAN_SHAPE", "A")
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", db)
    provider = _FakeEmbedding()
    ctx1 = _ctx(provider)
    episode = _episode(0)
    ctx1.shape_a_episodic.append(episode)
    ctx1.shape_a_retrieval_index.index_item(
        tenant_id="t1",
        item_id=episode.episode_id,
        source_zone=ZoneId.EPISODIC,
        text=episode.payload,
        vector=(1.0, 0.0, 0.0, 0.0),
        model_id="old-model",
        updated_at=_NOW,
    )
    ctx1.shape_a_retrieval_index.delete_item("t1", episode.episode_id)
    connection = sqlite3.connect(db)
    try:
        connection.execute("DELETE FROM vector_index")
        connection.commit()
    finally:
        connection.close()
    provider2 = _FakeEmbedding()
    provider2.model_id = "new-model"
    ctx2 = _ctx(provider2)
    assert ctx2.shape_a_retrieval_index.catalog_snapshot("t1") == []
    app = create_app(ctx2)
    with TestClient(app) as client:
        response = client.post(
            "/zones/6-retrieval-index/reindex", headers=_auth("admin:zones", "t1")
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        final: dict[str, Any] = {}
        deadline = time.time() + 5.0
        while time.time() < deadline:
            final = client.get(
                f"/jobs/{job_id}", headers=_auth("admin:zones", "t1")
            ).json()
            if final["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        assert final["status"] == "succeeded", final
    snapshot = ctx2.shape_a_retrieval_index.catalog_snapshot("t1")
    assert [entry["item_id"] for entry in snapshot] == [episode.episode_id]
    assert snapshot[0]["model_id"] == "new-model"


def _post(
    base: str,
    payload: dict[str, Any],
    *,
    session: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    request_headers = {"Content-Type": "application/json"}
    if session is not None:
        request_headers["Mcp-Session-Id"] = session
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        base + "/mcp",
        data=json.dumps(payload).encode(),
        headers=request_headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
        return (
            response.status,
            {k.lower(): v for k, v in response.headers.items()},
            json.loads(raw) if raw else None,
        )


def _initialize_http(base: str, tenant: str | None = None) -> str:
    headers = {"X-Dashanan-Tenant": tenant} if tenant else None
    status, response_headers, body = _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        },
        headers=headers,
    )
    assert status == 200 and body is not None
    session = response_headers.get("mcp-session-id")
    assert session
    _post(
        base,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        session=session,
        headers=headers,
    )
    return session


@pytest.fixture
def multi_tenant_http(tmp_path: Path) -> Iterator[tuple[str, MCPHTTPServer]]:
    ctx = _ctx()
    primary = DashananMCPServer(
        ctx,
        tenant_id="tenant-a",
        audit_logger=AuditLogger(path=str(tmp_path / "audit.jsonl")),
    )
    server = build_http_server(
        primary, host="127.0.0.1", port=0, tenant_ids=["tenant-b"]
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_http_multi_tenant_sessions_are_isolated(
    multi_tenant_http: tuple[str, MCPHTTPServer],
) -> None:
    base, _server = multi_tenant_http
    session_a = _initialize_http(base)
    session_b = _initialize_http(base, tenant="tenant-b")
    assert session_a != session_b
    assert _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "alpha secret"}},
        },
        session=session_a,
    )[0] == 200
    assert _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "beta secret"}},
        },
        session=session_b,
    )[0] == 200
    recall_a = _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "secret"}},
        },
        session=session_a,
    )[2]
    payload_a = json.loads(recall_a["result"]["content"][0]["text"])
    assert [item["payload"] for item in payload_a["items"]] == ["alpha secret"]
    recall_b = _post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "secret"}},
        },
        session=session_b,
    )[2]
    payload_b = json.loads(recall_b["result"]["content"][0]["text"])
    assert [item["payload"] for item in payload_b["items"]] == ["beta secret"]

    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            base,
            {"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
            session=session_a,
            headers={"X-Dashanan-Tenant": "tenant-b"},
        )
    assert excinfo.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            base,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "initialize",
                "params": {},
            },
            headers={"X-Dashanan-Tenant": "tenant-c"},
        )
    assert excinfo.value.code == 403

    delete_request = urllib.request.Request(
        base + "/mcp", headers={"Mcp-Session-Id": session_a}, method="DELETE"
    )
    with urllib.request.urlopen(delete_request, timeout=5) as response:
        assert response.status == 200
    assert _post(
        base,
        {"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
        session=session_b,
    )[0] == 200
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            base,
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
            session=session_a,
        )
    assert excinfo.value.code == 404


def test_mcp_idempotency_file_merges_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "idem.json"
    ctx = _ctx()
    first = DashananMCPServer(ctx, tenant_id="t1", idempotency_path=str(path))
    second = DashananMCPServer(ctx, tenant_id="t1", idempotency_path=str(path))
    for server in (first, second):
        server.handle(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def remember(server: DashananMCPServer, key: str, text: str) -> dict[str, Any]:
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "memory_remember",
                    "arguments": {"text": text, "idempotency_key": key},
                },
            }
        )
        assert response is not None
        return json.loads(response["result"]["content"][0]["text"])

    first_outcome = remember(first, "key-1", "first memory")
    remember(second, "key-2", "second memory")
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert set(stored) == {"key-1", "key-2"}
    assert not path.with_name(path.name + ".lock").exists()
    third = DashananMCPServer(ctx, tenant_id="t1", idempotency_path=str(path))
    third.handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    third.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    replay = remember(third, "key-1", "first memory")
    assert replay["idempotent_replay"] is True
    assert replay["item_id"] == first_outcome["item_id"]


def test_pyproject_declares_mcp_and_api_console_scripts() -> None:
    """Both long-running hosts are installable as console scripts."""
    import tomllib

    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts["dashanan-mcp"] == "dashanan.mcp.server:main"
    assert scripts["dashanan-api"] == "dashanan.api.main:main"
