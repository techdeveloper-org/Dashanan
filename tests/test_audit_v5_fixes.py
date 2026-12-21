"""Audit v5 fixes: API provenance/degraded/pagination/reindex, state invariant, SQLite Zones 4/5."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.shape_a_lifecycle import (
    make_episodic_backstop_job,
    make_episodic_fast_track_job,
)
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.procedure import Procedure, ProcedureState, hash_task_signature
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.arc_chat_client import ArcChatClient, ArcChatError
from dashanan.infrastructure.hybrid_retrieval_index_repository import (
    HybridRetrievalIndexRepository,
)
from dashanan.infrastructure.in_memory_lexical_index import InMemoryLexicalIndex
from dashanan.infrastructure.in_memory_shape_a_repositories import InMemoryEpisodicRepository
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex
from dashanan.infrastructure.noop_event_bus import NoOpEventBus
from dashanan.infrastructure.sqlite_shape_a import (
    SqliteEntityMemoryRepository,
    SqliteProceduralRepository,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _MutableClock:
    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: Any) -> None:
        self._now = self._now + timedelta(**kwargs)


class _FakeEmbedding:
    def __init__(self, dimension: int = 4) -> None:
        self.dimension = dimension
        self.model_id = "fake-embed-v1"
        self.is_local = True
        self.api_key: str | None = None
        self.calls = 0

    def embed_text(
        self,
        text: str,
        *,
        embedding_residency: str | None = None,
        tenant_id: str | None = None,
        api_key: str | None = None,
    ) -> tuple[float, ...]:
        self.calls += 1
        if tenant_id is None:
            raise AssertionError("tenant_id required")
        bucket = (sum(ord(ch) for ch in text) % self.dimension)
        return tuple(1.0 if i == bucket else 0.0 for i in range(self.dimension))


class _BrokenEmbedding(_FakeEmbedding):
    def embed_text(
        self,
        text: str,
        *,
        embedding_residency: str | None = None,
        tenant_id: str | None = None,
        api_key: str | None = None,
    ) -> tuple[float, ...]:
        self.calls += 1
        raise RuntimeError("provider offline")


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


def _ctx() -> AppContext:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )


def _write(client: TestClient, text: str, tenant_id: str = "tenant-a") -> Any:
    return client.post(
        "/memory/write",
        json={
            "tenant_id": tenant_id,
            "session_id": f"s-{uuid.uuid4().hex[:8]}",
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write", tenant_id), "Idempotency-Key": str(uuid.uuid4())},
    )


def test_arc_chat_client_local_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResponse:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"hello"}}]}'

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout=None: _FakeResponse(),
    )
    client = ArcChatClient()
    assert client.is_local
    assert client.chat([{"role": "user", "content": "hi"}]) == "hello"


def test_arc_chat_client_remote_denied_for_in_region() -> None:
    client = ArcChatClient(base_url="https://api.example.com")
    assert not client.is_local
    with pytest.raises(ArcChatError):
        client.chat([{"role": "user", "content": "hi"}], embedding_residency="in_region")


def test_arc_chat_client_bad_shape_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResponse:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"unexpected": true}'

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout=None: _FakeResponse(),
    )
    with pytest.raises(ArcChatError):
        ArcChatClient().chat([{"role": "user", "content": "hi"}])


def test_procedural_sqlite_persists_across_restart(tmp_path: Path) -> None:
    db = str(tmp_path / "shape_a.sqlite3")
    clock = _MutableClock()
    repo = SqliteProceduralRepository(db, event_bus=NoOpEventBus(), clock=clock)
    signature = hash_task_signature("deploy service")
    proc = Procedure(
        tenant_id="t1",
        task_signature_hash=signature,
        steps=("build", "test", "deploy"),
        success_count=1,
        failure_count=0,
        last_used_at=clock.now(),
        state=ProcedureState.ACTIVE,
        score_terms={"recency": 0.1, "frequency": 0.2},
    )
    repo.commit(proc)
    repo.record_execution("t1", "deploy service", ("build", "test"), succeeded=True)
    reopened = SqliteProceduralRepository(db, event_bus=NoOpEventBus(), clock=clock)
    loaded = reopened.get_by_task_signature_hash("t1", signature)
    assert loaded is not None
    assert loaded.steps == ("build", "test")
    assert loaded.success_count == 2
    assert reopened.delete_by_task_signature_hash("t1", signature)
    again = SqliteProceduralRepository(db, event_bus=NoOpEventBus(), clock=clock)
    assert again.get_by_task_signature_hash("t1", signature) is None


def test_entity_sqlite_persists_attributes_and_aliases(tmp_path: Path) -> None:
    db = str(tmp_path / "shape_a.sqlite3")
    clock = _MutableClock()
    repo = SqliteEntityMemoryRepository(db, clock=clock, event_bus=NoOpEventBus())
    repo.write_attribute("t1", "ent-1", "plan", "pro", "prov-1")
    repo.register_alias("t1", "ent-1", "alpha")
    reopened = SqliteEntityMemoryRepository(db, clock=clock, event_bus=NoOpEventBus())
    entity = reopened.get_entity("t1", "ent-1")
    assert entity is not None
    values = {attr.attribute_name: attr.value for attr in entity.attributes}
    assert values["plan"] == "pro"
    assert reopened.resolve_alias_prefix("t1", "alp") == frozenset({"ent-1"})
    reopened.erase_entity("t1", "ent-1")
    final = SqliteEntityMemoryRepository(db, clock=clock, event_bus=NoOpEventBus())
    assert final.get_entity("t1", "ent-1") is None
    assert final.resolve_alias_prefix("t1", "alp") == frozenset()


def test_sqlite_procedural_and_entity_through_composition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DASHANAN_SHAPE", "A")
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(tmp_path / "shape_a.sqlite3"))
    ctx1 = _ctx()
    assert isinstance(ctx1.procedural_repository, SqliteProceduralRepository)
    assert isinstance(ctx1.entity_memory_repository, SqliteEntityMemoryRepository)
    ctx1.entity_memory_repository.write_attribute("t1", "e1", "city", "pune", "prov-9")
    ctx1.procedural_repository.record_execution("t1", "learn", ("a",), succeeded=True)
    ctx2 = _ctx()
    entity = ctx2.entity_memory_repository.get_entity("t1", "e1")
    assert entity is not None
    assert {a.attribute_name: a.value for a in entity.attributes}["city"] == "pune"
    loaded = ctx2.procedural_repository.get_by_task_signature_hash(
        "t1", hash_task_signature("learn")
    )
    assert loaded is not None


def test_fast_track_and_backstop_pass_through_compressed_state() -> None:
    clock = _MutableClock()
    ctx = _ctx()
    ctx.clock = clock
    repo = InMemoryEpisodicRepository(clock=clock)
    ctx.shape_a_episodic = repo
    old = clock.now() - timedelta(hours=5)
    ep1 = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=Episode.episode_id_for("t1", "s1", 0),
        seq=0,
        occurred_at=old,
        written_at=old,
        payload="tiny",
        actors=("user",),
        token_count=1,
        state=EpisodeState.ACTIVE,
    )
    repo.append(ep1)
    make_episodic_fast_track_job(ctx)()
    archived = repo.get_episode("t1", ep1.episode_id)
    assert archived is not None
    assert archived.state is EpisodeState.ARCHIVED
    assert repo.compression_generation("t1", ep1.episode_id) >= 1

    ep2 = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=Episode.episode_id_for("t1", "s1", 1),
        seq=1,
        occurred_at=old,
        written_at=old,
        payload="big " * 200,
        actors=("user",),
        token_count=200,
        state=EpisodeState.ACTIVE,
    )
    repo.append(ep2)
    ep3 = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=Episode.episode_id_for("t1", "s1", 2),
        seq=2,
        occurred_at=old,
        written_at=old,
        payload="later " * 200,
        actors=("user",),
        token_count=200,
        state=EpisodeState.ACTIVE,
    )
    repo.append(ep3)
    make_episodic_backstop_job(ctx, capacity_per_tenant=1)()
    archived2 = repo.get_episode("t1", ep2.episode_id)
    assert archived2 is not None
    assert archived2.state is EpisodeState.ARCHIVED
    assert repo.compression_generation("t1", ep2.episode_id) >= 1


def test_vector_index_concurrent_upsert_search_delete() -> None:
    index = InMemoryVectorIndex()
    errors: list[BaseException] = []

    def writer(worker: int) -> None:
        try:
            for i in range(50):
                index.upsert(
                    VectorEntry(
                        tenant_id="t1",
                        item_id=f"w{worker}-{i}",
                        source_zone=ZoneId.EPISODIC,
                        vector=(1.0, 0.0, 0.0, 0.0),
                        model_id="m",
                        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
                index.search("t1", (1.0, 0.0, 0.0, 0.0), 5)
                if i % 3 == 0:
                    index.delete("t1", f"w{worker}-{i}")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(worker,)) for worker in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(index.entries("t1")) == 4 * 50 - 4 * 17


def test_hybrid_repo_concurrent_index_and_search() -> None:
    repo = HybridRetrievalIndexRepository(
        vector_index=InMemoryVectorIndex(),
        lexical_index=InMemoryLexicalIndex(),
    )
    errors: list[BaseException] = []

    def worker(worker_id: int) -> None:
        try:
            for i in range(25):
                item_id = f"h{worker_id}-{i}"
                repo.index_item(
                    tenant_id="t1",
                    item_id=item_id,
                    source_zone=ZoneId.EPISODIC,
                    text=f"alpha beta {worker_id} {i}",
                    vector=(0.5, 0.5),
                    model_id="m",
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
                repo.fetch(
                    ZoneQuery(
                        tenant_id="t1",
                        task="alpha",
                        query_embedding=(0.5, 0.5),
                        max_items=5,
                        min_provenance_conf=0.0,
                    )
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(worker_id,)) for worker_id in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(repo.catalog_snapshot("t1")) == 75


def test_assemble_returns_provenance_terms_and_active_state() -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        write = _write(client, "alpha launch checklist for offline memory")
        assert write.status_code in (200, 201, 202), write.text
        assemble = client.post(
            "/context/assemble",
            json={
                "session_id": "s-assemble",
                "task": "alpha launch checklist",
                "token_budget": 1000,
                "max_items": 10,
            },
            headers=_auth("context:read"),
        )
        assert assemble.status_code == 200, assemble.text
        body = assemble.json()
        assert body["items"], body
        item = body["items"][0]
        assert item["lifecycle_state"] == "Active"
        assert item["provenance"] is not None
        assert item["provenance"]["source_type"] == "user_stated"
        assert "task_relevance" in item["score_terms"]
        assert body["degraded"] is False


def test_assemble_provider_down_marks_degraded_and_keeps_lexical_items() -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        write = _write(client, "gamma lexical fallback note")
        assert write.status_code in (200, 201, 202), write.text
        ctx.embedding_provider = _BrokenEmbedding()
        assemble = client.post(
            "/context/assemble",
            json={
                "session_id": "s-degraded",
                "task": "gamma lexical fallback",
                "token_budget": 1000,
                "max_items": 10,
            },
            headers=_auth("context:read"),
        )
        assert assemble.status_code == 200, assemble.text
        body = assemble.json()
        assert body["degraded"] is True
        assert "6-retrieval-index" in body["zones_unavailable"]
        assert body["items"]


def test_list_zone_items_paginates_and_validates_cursor() -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        for index in range(5):
            write = _write(client, f"item number {index}")
            assert write.status_code in (200, 201, 202), write.text
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(4):
            params: dict[str, Any] = {"page_size": 2}
            if cursor:
                params["cursor"] = cursor
            response = client.get(
                "/zones/2-episodic/items", params=params, headers=_auth("admin:zones")
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            seen.extend(item["item_id"] for item in payload["items"])
            cursor = payload["next_cursor"]
            if cursor is None:
                break
        assert len(seen) == 5
        assert len(set(seen)) == 5
        bad = client.get(
            "/zones/2-episodic/items",
            params={"cursor": "not-a-cursor"},
            headers=_auth("admin:zones"),
        )
        assert bad.status_code == 400
        unknown = client.get("/zones/9-unknown/items", headers=_auth("admin:zones"))
        assert unknown.status_code == 404


def test_search_cursor_paginates_without_duplicates() -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        for index in range(5):
            write = _write(client, f"delta pagination note {index}")
            assert write.status_code in (200, 201, 202), write.text
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(5):
            body: dict[str, Any] = {"query": "delta pagination", "page_size": 2}
            if cursor:
                body["cursor"] = cursor
            response = client.post(
                "/memory/search", json=body, headers=_auth("context:read")
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            seen.extend(item["item_id"] for item in payload["items"])
            assert payload["retrieval_mode"] in ("hybrid_rrf", "lexical_only", "vector_only")
            cursor = payload["next_cursor"]
            if cursor is None:
                break
        assert len(seen) == 5
        assert len(set(seen)) == 5
        bad = client.post(
            "/memory/search",
            json={"query": "delta", "cursor": "###"},
            headers=_auth("context:read"),
        )
        assert bad.status_code == 400


def test_reindex_zone_rebuilds_with_current_provider_and_drops_archived() -> None:
    ctx = _ctx()
    provider = _FakeEmbedding()
    provider.model_id = "old-model"
    ctx.embedding_provider = provider
    app = create_app(ctx)
    with TestClient(app) as client:
        first = _write(client, "epsilon reindex active note")
        second = _write(client, "epsilon reindex archived note")
        assert first.status_code in (200, 201, 202), first.text
        assert second.status_code in (200, 201, 202), second.text
        episodes = ctx.shape_a_episodic.all_episodes("tenant-a")
        archived_id = None
        for episode in episodes:
            if "archived note" in episode.payload:
                archived_id = episode.episode_id
        assert archived_id is not None
        from dataclasses import replace

        archived_episode = ctx.shape_a_episodic.get_episode("tenant-a", archived_id)
        assert archived_episode is not None
        ctx.shape_a_episodic.replace_episode(
            replace(archived_episode, state=EpisodeState.ARCHIVED)
        )
        provider.model_id = "new-model"
        response = client.post(
            "/zones/6-retrieval-index/reindex", headers=_auth("admin:zones")
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        deadline = time.time() + 5.0
        status_payload: dict[str, Any] = {}
        while time.time() < deadline:
            poll = client.get(f"/jobs/{job_id}", headers=_auth("admin:zones"))
            assert poll.status_code == 200, poll.text
            status_payload = poll.json()
            if status_payload["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        assert status_payload["status"] == "succeeded", status_payload
        snapshot = ctx.shape_a_retrieval_index.catalog_snapshot("tenant-a")
        assert snapshot
        assert all(entry["model_id"] == "new-model" for entry in snapshot)
        assert all(entry["item_id"] != archived_id for entry in snapshot)
    ctx_no_provider = _ctx()
    ctx_no_provider.embedding_provider = None
    app2 = create_app(ctx_no_provider)
    with TestClient(app2) as client:
        unavailable = client.post(
            "/zones/6-retrieval-index/reindex", headers=_auth("admin:zones")
        )
        assert unavailable.status_code == 503


def test_api_logs_never_contain_bearer_token_or_payload_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    token = _token("memory:write")
    secret_text = "SUPER_PRIVATE_PAYLOAD_MARKER_91731"
    with caplog.at_level("DEBUG", logger="dashanan"), TestClient(app) as client:
        response = client.post(
            "/memory/write",
            json={
                "tenant_id": "tenant-a",
                "session_id": "s-log",
                "content": {"text": secret_text, "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": str(uuid.uuid4()),
            },
        )
        assert response.status_code in (200, 201, 202), response.text
    assert token not in caplog.text
    assert secret_text not in caplog.text
    assert "Bearer " not in caplog.text
