"""Optional hnswlib vector index adapter tests (skipped when not installed)."""

from __future__ import annotations

import pytest

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hnsw_vector_index import (
    HnswVectorIndex,
    build_vector_index,
    hnsw_available,
)
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def _entry(tenant: str, item_id: str, vector: tuple[float, ...]) -> VectorEntry:
    """Build one VectorEntry."""
    return VectorEntry(
        tenant_id=tenant,
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        model_id="m",
        vector=vector,
    )


def test_build_vector_index_defaults_to_flat() -> None:
    """No backend argument keeps the exact flat index."""
    assert isinstance(build_vector_index(None), InMemoryVectorIndex)
    assert isinstance(build_vector_index("flat"), InMemoryVectorIndex)


def test_build_vector_index_rejects_unknown_backend() -> None:
    """An unknown backend name fails closed with ValueError."""
    with pytest.raises(ValueError):
        build_vector_index("qdrant-ish")


def test_build_vector_index_auto_falls_back_without_hnswlib() -> None:
    """auto returns hnsw when available, flat otherwise."""
    built = build_vector_index("auto")
    if hnsw_available():
        assert isinstance(built, HnswVectorIndex)
    else:
        assert isinstance(built, InMemoryVectorIndex)


@pytest.mark.skipif(not hnsw_available(), reason="hnswlib is not installed")
def test_hnsw_search_matches_flat_ranking_and_isolates_tenants() -> None:
    """With hnswlib installed, search returns the nearest item per tenant only."""
    hnsw = HnswVectorIndex()
    for tenant in ("t1", "t2"):
        hnsw.upsert(_entry(tenant, f"{tenant}-a", (1.0, 0.0)))
        hnsw.upsert(_entry(tenant, f"{tenant}-b", (0.0, 1.0)))
    assert hnsw.search("t1", (1.0, 0.0), top_k=1) == ["t1-a"]
    hnsw.delete("t1", "t1-a")
    assert hnsw.search("t1", (1.0, 0.0), top_k=1) == ["t1-b"]
