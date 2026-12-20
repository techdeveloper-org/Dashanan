"""SQLite Shape A persistence tests: restart survival, parity, isolation, migrations."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from dashanan.api.composition import build_app_context
from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.provenance_record import ProvenanceRecord, SourceType
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.sqlite_shape_a import (
    SqliteEpisodicRepository,
    SqliteManifestRepository,
    SqliteProvenanceRepository,
    SqliteSemanticRepository,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TS = datetime(2026, 1, 1, tzinfo=UTC)


class _FixedClock:
    """Clock returning a fixed instant."""

    def now(self) -> datetime:
        """Return the fixed instant."""
        return _TS


def _episode(tenant: str = "t1", seq: int = 0) -> Episode:
    """Build one Episode."""
    return Episode(
        tenant_id=tenant,
        session_id="s1",
        episode_id=f"ep-{tenant}-{seq}",
        seq=seq,
        occurred_at=_TS,
        written_at=_TS,
        payload=f"payload-{seq}",
        actors=("user",),
        token_count=4,
        state=EpisodeState.ACTIVE,
        score_terms={"recency": 0.5},
    )


def _record(tenant: str = "t1", item_id: str = "item-1") -> ProvenanceRecord:
    """Build one hash-chained provenance record."""
    return ProvenanceRecord.create(
        tenant_id=tenant,
        provenance_id=str(uuid.uuid4()),
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        source_type=SourceType.USER_STATED,
        write_timestamp=_TS,
        actor="tester",
        change="write",
        retrieval_context_hash=hashlib.sha256(item_id.encode()).hexdigest(),
    )


def _edge(tenant: str = "t1", edge_id: str = "e1") -> SemanticEdge:
    """Build one semantic edge."""
    return SemanticEdge(
        tenant_id=tenant,
        edge_id=edge_id,
        subject_ref="subj",
        predicate="is_a",
        object_ref="obj",
    )


def _fact(tenant: str = "t1", fact_id: str = "f1") -> GeneralFact:
    """Build one general fact."""
    return GeneralFact(
        tenant_id=tenant,
        fact_id=fact_id,
        statement="subj is_a obj",
        subject_scope="subj",
    )


def _manifest_entry(tenant: str = "t1", item_id: str = "item-1") -> ManifestEntry:
    """Build one Zone 8 manifest entry."""
    return ManifestEntry(
        tenant_id=tenant,
        item_id=item_id,
        blob_id="blob-1",
        byte_range=ByteRange(start=0, end=10),
        compression_generation=1,
        source_zone=ZoneId.EPISODIC,
        written_at=_TS,
    )


def test_episodic_repository_survives_restart_with_all_mutations(tmp_path: Path) -> None:
    """Append, replace and delete all persist across a new repository instance."""
    db_path = tmp_path / "shape_a.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    first = _episode(seq=0)
    second = _episode(seq=1)
    repo.append(first)
    repo.append(second)
    replaced = Episode(
        tenant_id=second.tenant_id,
        session_id=second.session_id,
        episode_id=second.episode_id,
        seq=second.seq,
        occurred_at=second.occurred_at,
        written_at=second.written_at,
        payload="compressed payload",
        actors=second.actors,
        token_count=second.token_count,
        state=EpisodeState.COMPRESSED,
        score_terms={},
    )
    repo.replace_episode(replaced)
    assert repo.delete_by_episode_id("t1", first.episode_id) is True

    reopened = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    episodes = reopened.all_episodes("t1")
    assert [e.seq for e in episodes] == [1]
    assert episodes[0].payload == "compressed payload"
    assert episodes[0].state is EpisodeState.COMPRESSED
    assert reopened.delete_by_episode_id("t2", second.episode_id) is False


def test_semantic_provenance_and_manifest_survive_restart(tmp_path: Path) -> None:
    """Semantic, provenance and manifest rows reload after restart."""
    db_path = tmp_path / "shape_a.db"
    semantic = SqliteSemanticRepository(db_path)
    semantic.insert_edge(_edge())
    semantic.insert_general_fact(_fact())
    provenance = SqliteProvenanceRepository(db_path)
    provenance.append(_record(item_id="item-1"))
    provenance.append(_record(item_id="item-2"))
    manifest = SqliteManifestRepository(db_path)
    manifest.insert_batch([_manifest_entry("t1", "item-a"), _manifest_entry("t1", "item-b")])

    semantic2 = SqliteSemanticRepository(db_path)
    provenance2 = SqliteProvenanceRepository(db_path)
    manifest2 = SqliteManifestRepository(db_path)
    assert semantic2.find_fact_by_id("t1", "f1") is not None
    assert [e.edge_id for e in semantic2.find_edges_by_subject("t1", "subj")] == ["e1"]
    assert len(provenance2.find_by_item_id("t1", "item-1")) == 1
    assert provenance2.find_latest_by_item_id("t1", "item-2") is not None
    assert sorted(entry.item_id for entry in manifest2.list_by_tenant("t1")) == ["item-a", "item-b"]
    assert manifest2.find_by_item_id("t1", "item-a") is not None


def test_sqlite_repository_reads_match_in_memory_parity(tmp_path: Path) -> None:
    """fetch() results match the in-memory adapter for the same data."""
    from dashanan.infrastructure.in_memory_shape_a_repositories import (
        InMemoryEpisodicRepository,
    )

    memory = InMemoryEpisodicRepository(clock=_FixedClock())
    sqlite_repo = SqliteEpisodicRepository(tmp_path / "parity.db", clock=_FixedClock())
    for seq in range(3):
        episode = _episode(tenant="t1", seq=seq)
        memory.append(episode)
        sqlite_repo.append(episode)
    query = ZoneQuery(tenant_id="t1", task=None, query_embedding=None, max_items=10, min_provenance_conf=0.0)
    assert [(i.item_id, i.payload) for i in memory.fetch(query)] == [
        (i.item_id, i.payload) for i in sqlite_repo.fetch(query)
    ]


def test_sqlite_tenant_isolation_holds_after_restart(tmp_path: Path) -> None:
    """One tenant's stored rows are invisible to another tenant."""
    db_path = tmp_path / "iso.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    repo.append(_episode(tenant="t1", seq=0))
    repo.append(_episode(tenant="t2", seq=0))
    reopened = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    assert reopened.tenants() == frozenset({"t1", "t2"})
    assert all(e.tenant_id == "t1" for e in reopened.all_episodes("t1"))
    assert reopened.delete_by_episode_id("t2", "ep-t1-0") is False


def test_sqlite_migrations_are_idempotent_and_wal_enabled(tmp_path: Path) -> None:
    """Opening the same database twice keeps one migration row and WAL mode."""
    db_path = tmp_path / "mig.db"
    SqliteEpisodicRepository(db_path, clock=_FixedClock())
    SqliteEpisodicRepository(db_path, clock=_FixedClock())
    conn = sqlite3.connect(str(db_path))
    try:
        versions = conn.execute("SELECT version FROM schema_migrations").fetchall()
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    assert [v[0] for v in versions] == [1]
    assert str(journal).lower() == "wal"


def test_composition_uses_sqlite_when_env_is_set(tmp_path: Path, monkeypatch) -> None:
    """DASHANAN_SHAPE_A_DB persists episodes across two app contexts."""
    db_path = tmp_path / "app.db"
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(db_path))
    ctx1 = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    ctx1.shape_a_episodic.append(_episode(tenant="t1", seq=0))
    ctx2 = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    assert [e.episode_id for e in ctx2.shape_a_episodic.all_episodes("t1")] == ["ep-t1-0"]


def test_sqlite_persists_access_counts_and_compression_generation(tmp_path: Path) -> None:
    """Access counts and compression generations survive a repository restart."""
    db_path = tmp_path / "access.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    episode = _episode(tenant="t1", seq=0)
    repo.append(episode)
    assert repo.access_count("t1", episode.episode_id) == 1
    repo.record_access("t1", episode.episode_id)
    repo.record_access("t1", episode.episode_id)
    assert repo.access_count("t1", episode.episode_id) == 3
    generation, before, after = repo.mark_compressed("t1", episode.episode_id)
    assert (generation, before, after) == (1, 4, 4)

    reopened = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    assert reopened.access_count("t1", episode.episode_id) == 3
    assert reopened.get_episode("t1", episode.episode_id).state is EpisodeState.COMPRESSED
    assert reopened.mark_compressed("t1", episode.episode_id)[0] == 2


def test_sqlite_delete_removes_access_and_generation_rows(tmp_path: Path) -> None:
    """Deleting an episode also clears its persisted access/generation rows."""
    db_path = tmp_path / "delete.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    episode = _episode(tenant="t1", seq=0)
    repo.append(episode)
    repo.record_access("t1", episode.episode_id)
    repo.mark_compressed("t1", episode.episode_id)
    assert repo.delete_by_episode_id("t1", episode.episode_id) is True
    conn = sqlite3.connect(str(db_path))
    try:
        access_rows = conn.execute("SELECT COUNT(*) FROM episode_access").fetchone()[0]
        generation_rows = conn.execute("SELECT COUNT(*) FROM episode_compression").fetchone()[0]
    finally:
        conn.close()
    assert access_rows == 0 and generation_rows == 0


def test_working_memory_persists_across_restart_and_respects_eviction(tmp_path: Path) -> None:
    """Zone 1 working items survive a restart; evicted items stay gone."""
    from dashanan.infrastructure.sqlite_shape_a import SqliteWorkingMemoryRepository

    db_path = tmp_path / "working.db"
    repo = SqliteWorkingMemoryRepository(db_path, clock=_FixedClock(), idle_ttl_seconds=10)
    repo.put("t1", "s1", "item-a", "alpha payload", 3, score_terms={"recency": 0.4})
    repo.put("t1", "s1", "item-b", "beta payload", 2)
    repo.put("t2", "s1", "item-other", "tenant b payload", 2)
    repo.get("t1", "s1", "item-a")
    reopened = SqliteWorkingMemoryRepository(db_path, clock=_FixedClock(), idle_ttl_seconds=10)
    session_items = reopened.items_for_session("t1", "s1")
    assert sorted(item.item_id for item in session_items) == ["item-a", "item-b"]
    item_a = next(item for item in session_items if item.item_id == "item-a")
    assert item_a.payload == "alpha payload"
    assert item_a.score_terms == {"recency": 0.4}
    assert [i.item_id for i in reopened.items_for_session("t2", "s1")] == ["item-other"]
    assert reopened.delete_item("t1", "item-b") is True
    reopened_final = SqliteWorkingMemoryRepository(db_path, clock=_FixedClock(), idle_ttl_seconds=10)
    assert [i.item_id for i in reopened_final.items_for_session("t1", "s1")] == ["item-a"]
