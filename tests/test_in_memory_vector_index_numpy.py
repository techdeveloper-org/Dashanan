"""Tests for the numpy fast path in InMemoryVectorIndex (Phase 5 perf)."""

from __future__ import annotations

import random

import pytest

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure import in_memory_vector_index as index_module
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def _entry(tenant: str, item_id: str, vector: tuple[float, ...]) -> VectorEntry:
    """Build one VectorEntry for tenant/item_id."""
    return VectorEntry(
        tenant_id=tenant,
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        model_id="test-model",
        vector=vector,
        quantization="none",
    )


def _index_with(entries: list[VectorEntry]) -> InMemoryVectorIndex:
    """Build an index populated with entries."""
    index = InMemoryVectorIndex()
    for entry in entries:
        index.upsert(entry)
    return index


def _random_entries(tenant: str, count: int, dim: int, seed: int) -> list[VectorEntry]:
    """Deterministic random entries."""
    rng = random.Random(seed)
    return [
        _entry(tenant, f"item-{i:04d}", tuple(rng.uniform(-1, 1) for _ in range(dim)))
        for i in range(count)
    ]


def test_numpy_and_reference_paths_return_identical_rankings(monkeypatch) -> None:
    """The accelerated search matches the pure-Python reference ordering."""
    entries = _random_entries("tenant-a", 60, 8, seed=7)
    index = _index_with(entries)
    query = tuple(random.Random(99).uniform(-1, 1) for _ in range(8))

    accelerated = index.search("tenant-a", query, top_k=10)

    monkeypatch.setenv("DASHANAN_DISABLE_NUMPY", "1")
    reference = index.search("tenant-a", query, top_k=10)
    assert accelerated == reference


def test_numpy_path_handles_zero_query_vector_with_item_id_tiebreak() -> None:
    """A zero query vector scores 0.0 for all items, ordered by item_id."""
    entries = [
        _entry("t", "b", (1.0, 0.0)),
        _entry("t", "a", (0.0, 1.0)),
        _entry("t", "c", (1.0, 1.0)),
    ]
    index = _index_with(entries)
    assert index.search("t", (0.0, 0.0), top_k=5) == ["a", "b", "c"]


def test_zero_magnitude_entry_scores_zero_without_nan() -> None:
    """A stored zero vector contributes 0.0 rather than NaN."""
    entries = [
        _entry("t", "zero", (0.0, 0.0)),
        _entry("t", "aligned", (1.0, 0.0)),
        _entry("t", "orthogonal", (0.0, 1.0)),
    ]
    index = _index_with(entries)
    assert index.search("t", (1.0, 0.0), top_k=3) == ["aligned", "orthogonal", "zero"]


def test_cache_invalidates_after_upsert() -> None:
    """An upsert after a search is reflected in the next search."""
    index = _index_with([_entry("t", "far", (1.0, 0.0))])
    query = (0.0, 1.0)
    assert index.search("t", query, top_k=1) == ["far"]
    index.upsert(_entry("t", "near", (0.0, 1.0)))
    assert index.search("t", query, top_k=1) == ["near"]


def test_cache_invalidates_after_delete() -> None:
    """A delete after a search is reflected in the next search."""
    index = _index_with(
        [_entry("t", "near", (0.0, 1.0)), _entry("t", "far", (1.0, 0.0))]
    )
    query = (0.0, 1.0)
    assert index.search("t", query, top_k=2) == ["near", "far"]
    index.delete("t", "near")
    assert index.search("t", query, top_k=2) == ["far"]


def test_dimension_mismatch_still_raises_value_error() -> None:
    """A query embedding of the wrong dimension raises like the reference path."""
    index = _index_with([_entry("t", "a", (1.0, 0.0, 0.0))])
    with pytest.raises(ValueError):
        index.search("t", (1.0, 0.0), top_k=1)


def test_tenant_isolation_holds_in_numpy_path() -> None:
    """Searching one tenant never returns another tenant's items."""
    index = _index_with(
        [
            _entry("t1", "a", (1.0, 0.0)),
            _entry("t2", "b", (1.0, 0.0)),
        ]
    )
    assert index.search("t1", (1.0, 0.0), top_k=5) == ["a"]
    assert index.search("t3", (1.0, 0.0), top_k=5) == []


def test_numpy_disabled_env_uses_reference_path(monkeypatch) -> None:
    """DASHANAN_DISABLE_NUMPY=1 forces the reference path."""
    monkeypatch.setenv("DASHANAN_DISABLE_NUMPY", "1")
    assert index_module._numpy_enabled() is False
    monkeypatch.delenv("DASHANAN_DISABLE_NUMPY")
    assert index_module._numpy_enabled() is True
