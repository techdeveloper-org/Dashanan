"""Shape-A in-memory repository edge branches (missing lookups + blank-argument guards).

These are the "record not found" and "argument validation" branches of the in-memory
repositories — cheap to hit directly and they are the paths a caller sees when an item id
is stale or a tenant id is malformed.
"""

from __future__ import annotations

import datetime as dt

import pytest

from dashanan.infrastructure.in_memory_shape_a_repositories import (
    InMemoryEpisodicRepository,
    InMemoryManifestRepository,
    InMemoryProvenanceRepository,
    InMemorySemanticRepository,
)


class _Clock:
    def now(self) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def test_episodic_missing_and_invalid_paths() -> None:
    """Missing episode lookups return None/0/False; blank tenant ids are rejected."""
    repo = InMemoryEpisodicRepository(_Clock())
    missing = "tenant-a:s1:999"  # the repo's tenant:session:seq episode-id encoding
    assert repo.get_episode("tenant-a", missing) is None
    assert repo.locate("tenant-a", missing) is None
    with pytest.raises(ValueError, match="does not belong to tenant"):
        repo.locate("tenant-b", missing)
    assert repo.compression_generation("tenant-a", missing) == 0
    assert repo.archive_episode("tenant-a", missing) is False
    assert repo.update_score_terms("tenant-a", missing, {"recency": 0.1}) is False
    assert repo.record_access("tenant-a", missing) is False
    assert repo.access_count("tenant-a", missing) == 0
    assert repo.delete_by_episode_id("tenant-a", missing) is False
    with pytest.raises(ValueError):
        repo.get_episode("   ", missing)


def test_semantic_blank_refs_and_missing_facts() -> None:
    """Blank subject/object refs raise; a missing fact id returns None."""
    repo = InMemorySemanticRepository()
    with pytest.raises(ValueError, match="subject_ref"):
        repo.find_edges_by_subject("tenant-a", "   ")
    with pytest.raises(ValueError, match="object_ref"):
        repo.find_edges_by_object("tenant-a", "   ")
    assert repo.find_fact_by_id("tenant-a", "missing") is None
    assert repo.find_edges_by_subject("tenant-a", "nobody") == []
    assert repo.update_score_terms("tenant-a", "missing", {"recency": 0.1}) is False
    assert repo.fetch(_empty_query("tenant-a")) == []


def test_provenance_missing_lookups() -> None:
    """A missing item has no provenance records and no latest record."""
    repo = InMemoryProvenanceRepository()
    assert repo.find_by_item_id("tenant-a", "missing") == []
    assert repo.find_latest_by_item_id("tenant-a", "missing") is None
    assert repo.fetch(_empty_query("tenant-a")) == []


def test_manifest_missing_lookups_and_delete() -> None:
    """A missing manifest entry is None; deleting an unknown item reports zero/empty."""
    repo = InMemoryManifestRepository()
    assert repo.find_by_item_id("tenant-a", "missing") is None
    assert repo.list_by_tenant("tenant-a") == []
    assert tuple(repo.delete_by_item_ids("tenant-a", ["missing"])) == ()


def _empty_query(tenant_id: str) -> object:
    from dashanan.domain.ports import ZoneQuery

    return ZoneQuery(
        tenant_id=tenant_id,
        task=None,
        query_embedding=None,
        max_items=10,
        min_provenance_conf=0.0,
    )
