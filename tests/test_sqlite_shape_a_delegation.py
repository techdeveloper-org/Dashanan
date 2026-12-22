"""SQLite (Shape A on-disk) repository delegation coverage.

The Sqlite* repositories subclass the in-memory Shape A repositories and persist after
each mutation. The existing suites exercise the write paths; this module walks the
remaining read/evict/delete delegation methods so that every override is executed against a
real SQLite file (and reopened, proving the persistence round-trip).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from dashanan.domain.ports import ZoneQuery
from dashanan.infrastructure.sqlite_shape_a import (
    SqliteProceduralRepository,
    SqliteSemanticRepository,
    SqliteWorkingMemoryRepository,
)


class _Clock:
    def now(self) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class _Bus:
    def publish(self, event_type: str, payload: dict[str, object]) -> None:
        return None


def _query(tenant_id: str) -> Any:
    return ZoneQuery(
        tenant_id=tenant_id,
        task=None,
        query_embedding=None,
        max_items=50,
        min_provenance_conf=0.0,
    )


def test_sqlite_working_memory_delegation_methods_persist(tmp_path: Path) -> None:
    """put -> get -> items_for_session -> session_item_count -> fetch -> update_score_terms
    -> evict_expired -> delete_item, then reopen the file and still see the state."""
    db = tmp_path / "working.sqlite"
    repo = SqliteWorkingMemoryRepository(db, _Clock())
    repo.put("tenant-a", "s1", "item-1", "hello world", 2)

    assert repo.get("tenant-a", "s1", "item-1") is not None
    assert repo.items_for_session("tenant-a", "s1")
    assert repo.session_item_count("tenant-a", "s1") == 1
    assert repo.fetch(_query("tenant-a")) is not None
    assert len(repo.fetch(_query("tenant-a"))) == 1
    assert repo.update_score_terms("tenant-a", "item-1", {"recency": 0.4}) is True
    assert repo.evict_expired("tenant-a", "s1") == []

    reopened = SqliteWorkingMemoryRepository(db, _Clock())
    assert reopened.get("tenant-a", "s1", "item-1") is not None
    assert reopened.delete_item("tenant-a", "item-1") is True
    assert reopened.get("tenant-a", "s1", "item-1") is None


def test_sqlite_semantic_general_fact_score_terms_and_edges(tmp_path: Path) -> None:
    """A stored general fact answers find_fact_by_id and update_score_terms (hit and miss)."""
    from dashanan.domain.semantic_memory import GeneralFact

    db = tmp_path / "semantic.sqlite"
    repo = SqliteSemanticRepository(db)
    fact = GeneralFact(
        tenant_id="tenant-a",
        fact_id="fact-1",
        statement="water boils at 100 C",
        subject_scope="physics",
        score_terms={"importance": 0.5},
    )
    repo.insert_general_fact(fact)
    assert repo.find_fact_by_id("tenant-a", "fact-1") is not None
    assert repo.update_score_terms("tenant-a", "fact-1", {"recency": 0.9}) is True
    assert repo.update_score_terms("tenant-a", "missing", {"recency": 0.9}) is False
    assert repo.find_edges_by_subject("tenant-a", "alice") == []
    assert repo.find_edges_by_object("tenant-a", "acme") == []


def test_sqlite_procedural_update_score_terms_and_delete(tmp_path: Path) -> None:
    """A stored procedure persists its merged score terms and can be deleted."""
    from dashanan.domain.procedure import Procedure

    db = tmp_path / "procedural.sqlite"
    repo = SqliteProceduralRepository(db, _Bus(), _Clock())
    repo.commit(
        Procedure(
            tenant_id="tenant-a",
            task_signature_hash="hash-1",
            steps=("open", "click"),
            success_count=1,
            failure_count=0,
            last_used_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        )
    )
    assert repo.update_score_terms("tenant-a", "hash-1", {"frequency": 0.7}) is True
    assert repo.update_score_terms("tenant-a", "nope", {"frequency": 0.7}) is False
    assert repo.delete_by_task_signature_hash("tenant-a", "hash-1") is True
    assert repo.get_by_task_signature_hash("tenant-a", "hash-1") is None
