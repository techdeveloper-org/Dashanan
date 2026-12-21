"""InMemoryVectorIndex: Shape A `VectorIndexPort` adapter (ADR-007, HLD Section 5).

Shape A only -- flat, exact brute-force cosine search, which ADR-007 names as
"both exact and faster than HNSW's graph traversal overhead" and "the right
default" below n = 1e4 vectors ("Below n = 1e4 a flat index is both exact and
faster than HNSW's graph traversal overhead, and it avoids HNSW's build cost
entirely -- the right default for Profile A, where correctness-by-construction
beats asymptotics"). A Qdrant-backed Shape B adapter (HNSW, M=16 /
efConstruction=200 / efSearch=64, per-tenant collections) is a separate
adapter behind the same `VectorIndexPort` and is out of this story's scope --
see this story's dev report `judgment-call` notes for why it is not attempted
here (no Qdrant client dependency is added by this story, mirroring
DASH-STORY-002's precedent for not adding a Redis dependency for its own
Shape B adapter).

Physical partitioning (ADR-007, ADR-013, must-not-deviate item 1): each
tenant gets its OWN `dict` collection object, keyed by `tenant_id` at the
outer level only. There is no shared collection with a `tenant_id` filter
anywhere in this module -- an unscoped or cross-tenant search is
structurally unrepresentable, since `search` always resolves
`self._collections[tenant_id]` first and a tenant with no collection yet
simply has zero candidates, never another tenant's.
"""

from __future__ import annotations

import os
import threading
from typing import Any

from dashanan.domain.vector_entry import VectorEntry, cosine_similarity

_np: Any
try:  # optional acceleration; pure-Python reference path always remains
    import numpy as _np
except Exception:  # noqa: BLE001  # pragma: no cover - optional dependency
    _np = None


def _numpy_enabled() -> bool:
    """True when numpy is importable and not force-disabled via env."""
    if _np is None:
        return False
    return os.environ.get("DASHANAN_DISABLE_NUMPY", "").strip() not in {"1", "true", "yes"}


class InMemoryVectorIndex:
    """Shape A `VectorIndexPort`: one exact flat cosine collection per tenant."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._locks_guard = threading.Lock()
        self._tenant_locks: dict[str, threading.RLock] = {}
        self._collections: dict[str, dict[str, VectorEntry]] = {}
        self._generations: dict[str, int] = {}
        self._matrix_cache: dict[str, tuple[int, list[str], Any, Any, Any]] = {}

    def _tenant_lock(self, tenant_id: str) -> threading.RLock:
        """Return the per-tenant lock (sharded so tenants never block each other)."""
        with self._locks_guard:
            lock = self._tenant_locks.get(tenant_id)
            if lock is None:
                lock = threading.RLock()
                self._tenant_locks[tenant_id] = lock
            return lock

    def _upsert_impl(self, entry: VectorEntry) -> None:
        """Index or re-index one vector entry into its own tenant's collection."""
        collection = self._collections.setdefault(entry.tenant_id, {})
        if collection:
            existing = next(iter(collection.values()))
            if len(existing.vector) != len(entry.vector):
                raise ValueError(
                    f"vector dimension mismatch for tenant {entry.tenant_id!r}: "
                    f"existing {len(existing.vector)}, got {len(entry.vector)}"
                )
        collection[entry.item_id] = entry
        self._generations[entry.tenant_id] = self._generations.get(entry.tenant_id, 0) + 1

    def _search_impl(
        self, tenant_id: str, query_vector: tuple[float, ...], top_k: int
    ) -> list[str]:
        """Exact flat cosine search over `tenant_id`'s own collection only.

        Args:
            tenant_id: The tenant whose collection to search. Never crosses
                into another tenant's collection (ADR-007/ADR-013).
            query_vector: The query embedding.
            top_k: Maximum number of `item_id`s to return.

        Returns:
            Up to `top_k` `item_id`s, cosine-similarity descending, ties
            broken by `item_id` ascending for deterministic ordering.

        Raises:
            ValueError: If `tenant_id` is blank, `query_vector` is empty, or
                `top_k` is not positive.
        """
        if not tenant_id.strip():
            raise ValueError("InMemoryVectorIndex.search requires a non-blank tenant_id")
        if not query_vector:
            raise ValueError("InMemoryVectorIndex.search requires a non-empty query_vector")
        if top_k <= 0:
            raise ValueError(f"InMemoryVectorIndex.search requires top_k > 0, got {top_k}")

        collection = self._collections.get(tenant_id, {})
        if _numpy_enabled() and collection:
            accelerated = self._search_numpy(tenant_id, collection, query_vector, top_k)
            if accelerated is not None:
                return accelerated
        scored = [
            (
                cosine_similarity(query_vector, entry.vector),
                -(entry.updated_at.timestamp() if entry.updated_at else 0.0),
                item_id,
            )
            for item_id, entry in collection.items()
        ]
        scored.sort(key=lambda triple: (-triple[0], triple[1], triple[2]))
        return [item_id for _score, _ts, item_id in scored[:top_k]]


    def upsert(self, entry: VectorEntry) -> None:
        with self._tenant_lock(entry.tenant_id):
            self._upsert_impl(entry)

    def search(
        self, tenant_id: str, query_vector: tuple[float, ...], top_k: int
    ) -> list[str]:
        with self._tenant_lock(tenant_id):
            return self._search_impl(tenant_id, query_vector, top_k)

    def delete(self, tenant_id: str, item_id: str) -> None:
        with self._tenant_lock(tenant_id):
            self._delete_impl(tenant_id, item_id)

    def entries(self, tenant_id: str) -> list[VectorEntry]:
        with self._tenant_lock(tenant_id):
            return self._entries_impl(tenant_id)

    def get_entry(self, tenant_id: str, item_id: str) -> VectorEntry | None:
        with self._tenant_lock(tenant_id):
            return self._get_entry_impl(tenant_id, item_id)

    def cache_nbytes(self, tenant_id: str) -> int:
        with self._tenant_lock(tenant_id):
            return self._cache_nbytes_impl(tenant_id)

    def _search_numpy(
        self,
        tenant_id: str,
        collection: dict[str, VectorEntry],
        query_vector: tuple[float, ...],
        top_k: int,
    ) -> list[str] | None:
        """Vectorised exact cosine search; returns None to fall back to pure Python.

        The per-tenant matrix and row norms are cached and invalidated by the
        tenant's generation counter (bumped on every upsert/delete). Mixed
        vector dimensions or malformed values return None so the reference
        path applies its own validation and error messages.
        """
        generation = self._generations.get(tenant_id, 0)
        cached = self._matrix_cache.get(tenant_id)
        if cached is None or cached[0] != generation:
            ids = list(collection.keys())
            vectors = [tuple(collection[item_id].vector) for item_id in ids]
            dimension = len(vectors[0]) if vectors else 0
            if dimension == 0 or any(len(v) != dimension for v in vectors):
                return None
            try:
                # Column-major (Fortran order) float32: each coordinate is contiguous
                # across vectors -- structure-of-arrays layout for SIMD/BLAS dot products.
                matrix = _np.asarray(vectors, dtype=_np.float32, order="F")
            except (TypeError, ValueError):
                return None
            norms = _np.sqrt(_np.einsum("ij,ij->i", matrix, matrix)).astype(_np.float32)
            timestamp_values = []
            for item_id in ids:
                updated_at = collection[item_id].updated_at
                timestamp_values.append(updated_at.timestamp() if updated_at is not None else 0.0)
            timestamps = _np.asarray(timestamp_values, dtype=_np.float32)
            cached = (generation, ids, matrix, norms, timestamps)
            self._matrix_cache[tenant_id] = cached
        _generation, ids, matrix, norms, timestamps = cached
        try:
            query = _np.asarray(tuple(query_vector), dtype=_np.float32)
        except (TypeError, ValueError):
            return None
        if query.ndim != 1 or query.shape[0] != matrix.shape[1]:
            return None
        query_norm = float(_np.sqrt(_np.dot(query, query)))
        if query_norm == 0.0:
            similarities = _np.zeros(len(ids), dtype=_np.float32)
        else:
            denominators = norms * query_norm
            dots = matrix @ query
            with _np.errstate(divide="ignore", invalid="ignore"):
                similarities = _np.where(denominators == 0.0, 0.0, dots / denominators)
        order = _np.lexsort((_np.asarray(ids), -timestamps, -similarities))
        return [ids[int(index)] for index in order[:top_k]]

    def _get_entry_impl(self, tenant_id: str, item_id: str) -> VectorEntry | None:
        """Return the stored VectorEntry for (tenant, item) or None."""
        return self._collections.get(tenant_id, {}).get(item_id)

    def _cache_nbytes_impl(self, tenant_id: str) -> int:
        """Return the bytes held by the tenant's numpy fast-path cache (0 if unbuilt)."""
        cached = self._matrix_cache.get(tenant_id)
        if cached is None:
            return 0
        _generation, _ids, matrix, norms, timestamps = cached
        return int(matrix.nbytes + norms.nbytes + timestamps.nbytes)

    def _entries_impl(self, tenant_id: str) -> list[VectorEntry]:
        """Return copies of the tenant's vector entries (for index rebuilds)."""
        collection = self._collections.get(tenant_id, {})
        return list(collection.values())

    def _delete_impl(self, tenant_id: str, item_id: str) -> None:
        """Remove one vector entry from `tenant_id`'s own collection, if present.

        New port capability (DASH-STORY-007 remediation): DASH-STORY-004's
        DPDP erasure cascade (DSHN-58) uses this for its Zone-6 leg. Never
        touches another tenant's collection (ADR-007/ADR-013).

        Args:
            tenant_id: The tenant whose collection to delete from.
            item_id: Identifier of the entry to remove.

        Raises:
            ValueError: If `tenant_id` is blank.
        """
        if not tenant_id.strip():
            raise ValueError("InMemoryVectorIndex.delete requires a non-blank tenant_id")
        collection = self._collections.get(tenant_id)
        if collection is not None:
            collection.pop(item_id, None)
            self._generations[tenant_id] = self._generations.get(tenant_id, 0) + 1
