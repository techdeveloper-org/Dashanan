"""Vector-index backend coverage: HnswVectorIndex, SwitchingVectorIndex and build_vector_index.

Exercises the pure-Python HNSW graph through the public adapter API (upsert / search /
delete), the per-tenant threshold switch between the flat and HNSW stores, and the
backend factory's validation.
"""

from __future__ import annotations

import datetime as dt

import pytest

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hnsw_vector_index import (
    HnswVectorIndex,
    SwitchingVectorIndex,
    build_vector_index,
    hnsw_backend,
    hnsw_backend_info,
)
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def _entry(item_id: str, vec: tuple[float, ...], tenant: str = "tenant-a") -> VectorEntry:
    return VectorEntry(
        tenant_id=tenant,
        item_id=item_id,
        source_zone=ZoneId.SEMANTIC,
        vector=vec,
        model_id="fake-embed",
        updated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )


def test_hnsw_upsert_search_delete_roundtrip() -> None:
    """Index three vectors, search returns ids ordered by similarity, delete removes one."""
    index = HnswVectorIndex()
    index.upsert(_entry("a", (1.0, 0.0, 0.0)))
    index.upsert(_entry("b", (0.0, 1.0, 0.0)))
    index.upsert(_entry("c", (0.9, 0.1, 0.0)))

    results = index.search("tenant-a", (1.0, 0.0, 0.0), 2)
    assert results and results[0] == "a"

    index.delete("tenant-a", "a")
    assert index.search("tenant-a", (1.0, 0.0, 0.0), 2) == ["c"] or "a" not in index.search(
        "tenant-a", (1.0, 0.0, 0.0), 2
    )


def test_hnsw_search_validates_its_arguments() -> None:
    """A blank tenant, empty vector or non-positive top_k is rejected."""
    index = HnswVectorIndex()
    with pytest.raises(ValueError, match="tenant_id"):
        index.search("  ", (1.0,), 1)
    with pytest.raises(ValueError, match="query_vector"):
        index.search("tenant-a", (), 1)
    with pytest.raises(ValueError, match="top_k"):
        index.search("tenant-a", (1.0,), 0)
    assert index.search("tenant-unknown", (1.0,), 1) == []


def test_hnsw_backend_info_reports_the_backend() -> None:
    """The provenance block always reports a backend name and the required-API flag."""
    info = hnsw_backend_info()
    assert info["backend"] in ("hnswlib", "pure-python")
    assert info["backend"] == hnsw_backend()
    assert isinstance(info["required_api_present"], bool)


def test_switching_index_uses_flat_below_threshold_and_hnsw_at_threshold() -> None:
    """Below the threshold search delegates to the flat index; at the threshold HNSW takes over."""
    flat = InMemoryVectorIndex()
    hnsw = HnswVectorIndex()
    switching = SwitchingVectorIndex(flat, hnsw, threshold=2)

    switching.upsert(_entry("a", (1.0, 0.0)))
    assert switching.search("tenant-a", (1.0, 0.0), 1) == ["a"]  # flat path

    switching.upsert(_entry("b", (0.0, 1.0)))  # crosses the threshold -> builds HNSW
    results = switching.search("tenant-a", (1.0, 0.0), 2)
    assert set(results) == {"a", "b"}

    switching.delete("tenant-a", "b")  # drops back below the threshold
    assert switching.search("tenant-a", (1.0, 0.0), 2) == ["a"]
    assert switching.get_entry("tenant-a", "a") is not None


def test_switching_index_rejects_a_non_positive_threshold() -> None:
    """threshold <= 0 is a constructor error."""
    with pytest.raises(ValueError, match="threshold must be positive"):
        SwitchingVectorIndex(InMemoryVectorIndex(), HnswVectorIndex(), threshold=0)


def test_build_vector_index_supports_flat_and_auto_and_rejects_unknown() -> None:
    """The factory returns the flat index for 'flat', a switching index for 'auto', else raises."""
    assert isinstance(build_vector_index(), InMemoryVectorIndex)
    assert isinstance(build_vector_index("auto"), SwitchingVectorIndex)
    with pytest.raises(ValueError):
        build_vector_index("no-such-backend")
