"""Tests for the Shape A in-memory zone adapters (Zones 2/3/7/8-manifest).

Covers the positive path (ordering, pagination, scoring), the negative path
(blank arguments, tenant mismatch, duplicate keys) and the port-parity edges
the SQL adapters already pin (keyset cursor, decay score, tenant isolation,
atomic manifest batch).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from dashanan.application.zone8_consolidation_store import Zone8StorePortError
from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.episodic_query import EpisodicCursor
from dashanan.domain.exceptions import ZoneRepositoryError
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.provenance_record import ProvenanceRecord, SourceType
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_shape_a_repositories import (
    InMemoryEpisodicRepository,
    InMemoryManifestRepository,
    InMemoryProvenanceRepository,
    InMemorySemanticRepository,
)

_TS = datetime(2026, 1, 1, tzinfo=UTC)


class _FixedClock:
    """Minimal Clock double returning a fixed instant."""

    def __init__(self, now: datetime = _TS) -> None:
        self._now = now

    def now(self) -> datetime:
        """Return the fixed instant."""
        return self._now


def _episode(
    tenant_id: str = "tenant-1",
    session_id: str = "session-1",
    seq: int = 0,
    occurred_at: datetime | None = None,
    payload: str = "episode payload",
) -> Episode:
    """Build one Episode with deterministic identifiers."""
    occurred = occurred_at or _TS
    return Episode(
        tenant_id=tenant_id,
        session_id=session_id,
        episode_id=Episode.episode_id_for(tenant_id, session_id, seq),
        seq=seq,
        occurred_at=occurred,
        written_at=occurred,
        payload=payload,
        actors=("user",),
        token_count=8,
        state=EpisodeState.ACTIVE,
        score_terms={},
    )


def _edge(
    tenant_id: str = "tenant-1",
    edge_id: str = "edge-1",
    subject_ref: str = "subject-a",
    object_ref: str = "object-b",
) -> SemanticEdge:
    """Build one SemanticEdge."""
    return SemanticEdge(
        tenant_id=tenant_id,
        edge_id=edge_id,
        subject_ref=subject_ref,
        predicate="knows",
        object_ref=object_ref,
    )


def _fact(tenant_id: str = "tenant-1", fact_id: str = "fact-1") -> GeneralFact:
    """Build one GeneralFact."""
    return GeneralFact(
        tenant_id=tenant_id,
        fact_id=fact_id,
        statement="Paris is the capital of France",
        subject_scope="global",
    )


def _record(
    tenant_id: str = "tenant-1",
    provenance_id: str = "prov-1",
    item_id: str = "item-1",
    write_timestamp: datetime = _TS,
    prev_provenance_id: str | None = None,
) -> ProvenanceRecord:
    """Build one properly-hashed ProvenanceRecord via ProvenanceRecord.create."""
    return ProvenanceRecord.create(
        tenant_id=tenant_id,
        provenance_id=provenance_id,
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        source_type=SourceType.USER_STATED,
        write_timestamp=write_timestamp,
        actor="dashanan-orchestrator",
        change="initial write" if prev_provenance_id is None else "correction",
        retrieval_context_hash="a" * 64,
        prev_provenance_id=prev_provenance_id,
    )


def _manifest(tenant_id: str = "tenant-1", item_id: str = "item-1") -> ManifestEntry:
    """Build one ManifestEntry with a valid 64-hex blob id."""
    return ManifestEntry(
        tenant_id=tenant_id,
        item_id=item_id,
        blob_id="b" * 64,
        byte_range=ByteRange(0, 4),
        compression_generation=0,
        source_zone=ZoneId.EPISODIC,
        written_at=_TS,
    )


class TestInMemoryEpisodicRepository:
    def test_fetch_returns_most_recent_first_with_decay_score(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock(_TS + timedelta(seconds=20)))
        repo.append(_episode(seq=0, occurred_at=_TS))
        repo.append(_episode(seq=1, occurred_at=_TS + timedelta(seconds=10)))

        items = repo.fetch(
            ZoneQuery(
                tenant_id="tenant-1",
                task=None,
                query_embedding=None,
                max_items=10,
                min_provenance_conf=0.0,
            )
        )

        assert [item.item_id for item in items] == [
            Episode.episode_id_for("tenant-1", "session-1", 1),
            Episode.episode_id_for("tenant-1", "session-1", 0),
        ]
        assert items[1].score < items[0].score <= 1.0
        assert all(item.source_zone == ZoneId.EPISODIC for item in items)

    def test_fetch_respects_as_of_and_max_items(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        repo.append(_episode(seq=0, occurred_at=_TS))
        repo.append(_episode(seq=1, occurred_at=_TS + timedelta(seconds=30)))

        early = repo.fetch(
            ZoneQuery(
                tenant_id="tenant-1",
                task=None,
                query_embedding=None,
                max_items=10,
                min_provenance_conf=0.0,
                as_of=_TS + timedelta(seconds=5),
            )
        )
        assert len(early) == 1

        capped = repo.fetch(
            ZoneQuery(
                tenant_id="tenant-1",
                task=None,
                query_embedding=None,
                max_items=1,
                min_provenance_conf=0.0,
            )
        )
        assert len(capped) == 1

    def test_fetch_is_tenant_isolated(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        repo.append(_episode(tenant_id="tenant-a", seq=0))
        repo.append(_episode(tenant_id="tenant-b", seq=0))

        items = repo.fetch(
            ZoneQuery(
                tenant_id="tenant-a",
                task=None,
                query_embedding=None,
                max_items=10,
                min_provenance_conf=0.0,
            )
        )
        assert [item.item_id for item in items] == [
            Episode.episode_id_for("tenant-a", "session-1", 0)
        ]

    def test_fetch_page_walks_keyset_cursor_without_gaps(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        for seq in range(5):
            repo.append(_episode(seq=seq, occurred_at=_TS + timedelta(seconds=seq)))

        first = repo.fetch_page("tenant-1", "session-1", page_size=2)
        assert first.has_more is True
        assert [e.seq for e in first.items] == [4, 3]
        assert first.next_cursor is not None

        second = repo.fetch_page(
            "tenant-1", "session-1", page_size=2, cursor=first.next_cursor
        )
        assert [e.seq for e in second.items] == [2, 1]

        third = repo.fetch_page(
            "tenant-1", "session-1", page_size=2, cursor=second.next_cursor
        )
        assert [e.seq for e in third.items] == [0]
        assert third.has_more is False
        assert third.next_cursor is None

    def test_fetch_page_rejects_blank_session_or_nonpositive_page_size(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        with pytest.raises(ValueError, match="session_id"):
            repo.fetch_page("tenant-1", "  ", page_size=2)
        with pytest.raises(ValueError, match="page_size"):
            repo.fetch_page("tenant-1", "session-1", page_size=0)

    def test_locate_resolves_episode_and_rejects_foreign_tenant(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        episode = _episode(seq=2)
        repo.append(episode)

        assert repo.locate("tenant-1", episode.episode_id) == episode
        with pytest.raises(ValueError, match="does not belong to tenant"):
            repo.locate("tenant-2", episode.episode_id)

    def test_append_rejects_duplicate_primary_key(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        repo.append(_episode(seq=0))
        with pytest.raises(ZoneRepositoryError):
            repo.append(_episode(seq=0, payload="second"))

    def test_blank_tenant_is_rejected(self) -> None:
        repo = InMemoryEpisodicRepository(_FixedClock())
        with pytest.raises(ValueError):
            repo.fetch(
                ZoneQuery(
                    tenant_id=" ",
                    task=None,
                    query_embedding=None,
                    max_items=10,
                    min_provenance_conf=0.0,
                )
            )


class TestInMemorySemanticRepository:
    def test_edges_are_found_by_subject_and_object_ordered_by_edge_id(self) -> None:
        repo = InMemorySemanticRepository()
        repo.insert_edge(_edge(edge_id="edge-b", subject_ref="s1", object_ref="o1"))
        repo.insert_edge(_edge(edge_id="edge-a", subject_ref="s1", object_ref="o1"))

        by_subject = repo.find_edges_by_subject("tenant-1", "s1")
        by_object = repo.find_edges_by_object("tenant-1", "o1")
        assert [e.edge_id for e in by_subject] == ["edge-a", "edge-b"]
        assert [e.edge_id for e in by_object] == ["edge-a", "edge-b"]

    def test_fact_round_trip_and_missing_fact(self) -> None:
        repo = InMemorySemanticRepository()
        fact = _fact()
        repo.insert_general_fact(fact)
        assert repo.find_fact_by_id("tenant-1", "fact-1") == fact
        assert repo.find_fact_by_id("tenant-1", "nope") is None

    def test_delete_edges_by_subject_returns_sorted_ids_and_removes_them(self) -> None:
        repo = InMemorySemanticRepository()
        repo.insert_edge(_edge(edge_id="edge-b", subject_ref="s1"))
        repo.insert_edge(_edge(edge_id="edge-a", subject_ref="s1"))
        repo.insert_edge(_edge(edge_id="edge-c", subject_ref="s2"))

        deleted = repo.delete_edges_by_subject("tenant-1", "s1")

        assert deleted == ("edge-a", "edge-b")
        assert repo.find_edges_by_subject("tenant-1", "s1") == []
        assert len(repo.find_edges_by_subject("tenant-1", "s2")) == 1

    def test_duplicate_edge_or_fact_raises_zone_repository_error(self) -> None:
        repo = InMemorySemanticRepository()
        repo.insert_edge(_edge(edge_id="edge-1"))
        with pytest.raises(ZoneRepositoryError):
            repo.insert_edge(_edge(edge_id="edge-1"))
        repo.insert_general_fact(_fact(fact_id="f1"))
        with pytest.raises(ZoneRepositoryError):
            repo.insert_general_fact(_fact(fact_id="f1"))

    def test_tenant_isolation_between_semantic_repos_reads(self) -> None:
        repo = InMemorySemanticRepository()
        repo.insert_edge(_edge(tenant_id="tenant-a", edge_id="e1", subject_ref="s1"))
        assert repo.find_edges_by_subject("tenant-b", "s1") == []
        assert repo.find_fact_by_id("tenant-b", "fact-1") is None


class TestInMemoryProvenanceRepository:
    def test_find_by_item_id_orders_oldest_first_and_latest_returns_newest(self) -> None:
        repo = InMemoryProvenanceRepository()
        first = _record(provenance_id="prov-1", write_timestamp=_TS)
        second = _record(
            provenance_id="prov-2",
            write_timestamp=_TS + timedelta(seconds=5),
            prev_provenance_id="prov-1",
        )
        repo.append(second)
        repo.append(first)

        history = repo.find_by_item_id("tenant-1", "item-1")
        assert [r.provenance_id for r in history] == ["prov-1", "prov-2"]
        latest = repo.find_latest_by_item_id("tenant-1", "item-1")
        assert latest is not None and latest.provenance_id == "prov-2"

    def test_find_latest_returns_none_for_unknown_item(self) -> None:
        repo = InMemoryProvenanceRepository()
        assert repo.find_latest_by_item_id("tenant-1", "missing") is None

    def test_duplicate_provenance_id_or_hash_raises(self) -> None:
        repo = InMemoryProvenanceRepository()
        record = _record()
        repo.append(record)
        with pytest.raises(ZoneRepositoryError):
            repo.append(record)

    def test_blank_item_id_is_rejected(self) -> None:
        repo = InMemoryProvenanceRepository()
        with pytest.raises(ValueError, match="item_id"):
            repo.find_by_item_id("tenant-1", " ")


class TestInMemoryManifestRepository:
    def test_insert_batch_then_find_by_item_id(self) -> None:
        repo = InMemoryManifestRepository()
        repo.insert_batch([_manifest(item_id="i1"), _manifest(item_id="i2")])

        assert repo.find_by_item_id("tenant-1", "i1") is not None
        assert repo.find_by_item_id("tenant-1", "missing") is None
        assert repo.find_by_item_id("tenant-2", "i1") is None

    def test_duplicate_in_batch_inserts_nothing(self) -> None:
        repo = InMemoryManifestRepository()
        repo.insert_batch([_manifest(item_id="i1")])
        with pytest.raises(Zone8StorePortError):
            repo.insert_batch([_manifest(item_id="i2"), _manifest(item_id="i1")])
        assert repo.find_by_item_id("tenant-1", "i2") is None

    def test_blank_item_id_rejected(self) -> None:
        repo = InMemoryManifestRepository()
        with pytest.raises(ValueError, match="item_id"):
            repo.find_by_item_id("tenant-1", " ")


def _zone_query(
    tenant_id: str = "tenant-1", task: str | None = None, max_items: int = 10
) -> ZoneQuery:
    """Build a minimal ZoneQuery for fetch tests."""
    return ZoneQuery(
        tenant_id=tenant_id,
        task=task,
        query_embedding=None,
        max_items=max_items,
        min_provenance_conf=0.0,
    )


class TestShapeAZoneFetchers:
    def test_semantic_fetch_returns_edges_and_facts_and_filters_by_task(self) -> None:
        repo = InMemorySemanticRepository()
        repo.insert_edge(_edge(edge_id="e1", subject_ref="alice", object_ref="paris"))
        repo.insert_general_fact(_fact(fact_id="f1"))
        all_items = repo.fetch(_zone_query())
        assert {i.item_id for i in all_items} == {"e1", "f1"}
        assert all(i.source_zone == ZoneId.SEMANTIC for i in all_items)
        filtered = repo.fetch(_zone_query(task="knows"))
        assert [i.item_id for i in filtered] == ["e1"]

    def test_provenance_fetch_returns_one_item_per_item_with_latest_summary(self) -> None:
        repo = InMemoryProvenanceRepository()
        repo.append(_record(provenance_id="p1", item_id="i1", write_timestamp=_TS))
        repo.append(
            _record(
                provenance_id="p2",
                item_id="i1",
                write_timestamp=_TS + timedelta(seconds=5),
                prev_provenance_id="p1",
            )
        )
        items = repo.fetch(_zone_query())
        assert len(items) == 1
        assert items[0].item_id == "i1"
        assert items[0].source_zone == ZoneId.PROVENANCE
        assert "provenance" in items[0].payload

    def test_manifest_list_by_tenant_is_sorted_and_isolated(self) -> None:
        repo = InMemoryManifestRepository()
        repo.insert_batch([_manifest(item_id="i2"), _manifest(item_id="i1")])
        repo.insert_batch([_manifest(tenant_id="tenant-2", item_id="x1")])
        rows = repo.list_by_tenant("tenant-1")
        assert [row.item_id for row in rows] == ["i1", "i2"]

    def test_consolidation_fetch_decodes_blob_and_filters_by_task(self) -> None:
        from dashanan.infrastructure.in_memory_shape_a_repositories import (
            InMemoryConsolidationZoneRepository,
        )

        manifest = InMemoryManifestRepository()
        blob = b"archived note about cobalt"
        manifest.insert_batch([
            ManifestEntry(
                tenant_id="tenant-1",
                item_id="i1",
                blob_id="c" * 64,
                byte_range=ByteRange(0, len(blob)),
                compression_generation=0,
                source_zone=ZoneId.EPISODIC,
                written_at=_TS,
            )
        ])

        def read_range(blob_id: str, byte_range: ByteRange) -> bytes:
            return blob[byte_range.start : byte_range.end]

        repo = InMemoryConsolidationZoneRepository(manifest=manifest, read_range=read_range)
        all_items = repo.fetch(_zone_query())
        assert [i.item_id for i in all_items] == ["i1"]
        assert all_items[0].source_zone == ZoneId.CONSOLIDATION
        assert all_items[0].payload == blob.decode()
        assert [i.item_id for i in repo.fetch(_zone_query(task="cobalt"))] == ["i1"]
        assert repo.fetch(_zone_query(task="unrelated")) == []
