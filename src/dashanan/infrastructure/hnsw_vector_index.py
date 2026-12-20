"""Optional hnswlib-backed VectorIndexPort adapter (HLD ADR-007, n >= 1e4).

`hnswlib` is an optional dependency: when it is not installed the adapter
cannot be constructed and `build_vector_index` keeps the exact flat index
(measured p50 2.240 ms at n=10,000 on the benchmark machine, well inside the
HLD 12E 20 ms retrieval budget). Parameters follow the HLD: M=16,
efConstruction=200, efSearch=64, cosine space, one index per tenant.
"""

from __future__ import annotations

from typing import Any

from dashanan.domain.vector_entry import VectorEntry

_hnswlib: Any
try:  # pragma: no cover - exercised only when the optional wheel is installed
    import hnswlib as _hnswlib  # type: ignore[import-untyped, no-redef]
except Exception:  # noqa: BLE001 -- optional dependency
    _hnswlib = None

HNSW_M = 16
HNSW_EF_CONSTRUCTION = 200
HNSW_EF_SEARCH = 64
HNSW_SWITCH_THRESHOLD = 10_000


def hnsw_available() -> bool:
    """True when the optional hnswlib package can be imported."""
    return _hnswlib is not None


class HnswVectorIndex:
    """Per-tenant HNSW graph index implementing the VectorIndexPort methods."""

    def __init__(self, m: int = HNSW_M, ef_construction: int = HNSW_EF_CONSTRUCTION) -> None:
        """Create an empty adapter.

        Raises:
            RuntimeError: If hnswlib is not installed.
        """
        if _hnswlib is None:
            raise RuntimeError("hnswlib is not installed; use InMemoryVectorIndex")
        self._m = m
        self._ef_construction = ef_construction
        self._indices: dict[str, Any] = {}
        self._dimensions: dict[str, int] = {}
        self._id_to_item: dict[str, dict[int, str]] = {}
        self._item_to_id: dict[str, dict[str, int]] = {}
        self._next_label: dict[str, int] = {}
        self._vectors: dict[str, dict[str, tuple[float, ...]]] = {}

    def _ensure_index(self, tenant_id: str, dimension: int) -> Any:
        """Create the tenant's index on first use (fixed dimension per tenant)."""
        if tenant_id in self._dimensions and self._dimensions[tenant_id] != dimension:
            raise ValueError(
                f"tenant {tenant_id!r} vectors have dimension {self._dimensions[tenant_id]}, "
                f"got {dimension}"
            )
        if tenant_id not in self._indices:
            index = _hnswlib.Index(space="cosine", dim=dimension)
            index.init_index(
                max_elements=HNSW_SWITCH_THRESHOLD,
                ef_construction=self._ef_construction,
                M=self._m,
            )
            index.set_ef(HNSW_EF_SEARCH)
            self._indices[tenant_id] = index
            self._dimensions[tenant_id] = dimension
            self._id_to_item[tenant_id] = {}
            self._item_to_id[tenant_id] = {}
            self._next_label[tenant_id] = 0
            self._vectors[tenant_id] = {}
        return self._indices[tenant_id]

    def upsert(self, entry: VectorEntry) -> None:
        """Index or re-index one vector entry into its tenant's graph."""
        index = self._ensure_index(entry.tenant_id, len(entry.vector))
        labels = self._item_to_id[entry.tenant_id]
        label = labels.get(entry.item_id)
        if label is None:
            label = self._next_label[entry.tenant_id]
            self._next_label[entry.tenant_id] = label + 1
            labels[entry.item_id] = label
            self._id_to_item[entry.tenant_id][label] = entry.item_id
        index.add_items([list(entry.vector)], [label])
        self._vectors[entry.tenant_id][entry.item_id] = tuple(entry.vector)

    def search(self, tenant_id: str, query_vector: tuple[float, ...], top_k: int) -> list[str]:
        """Approximate cosine search inside one tenant's graph."""
        if not tenant_id.strip():
            raise ValueError("HnswVectorIndex.search requires a non-blank tenant_id")
        if not query_vector:
            raise ValueError("HnswVectorIndex.search requires a non-empty query_vector")
        if top_k <= 0:
            raise ValueError(f"HnswVectorIndex.search requires top_k > 0, got {top_k}")
        index = self._indices.get(tenant_id)
        if index is None:
            return []
        labels, _distances = index.knn_query([list(query_vector)], k=min(top_k, len(self._vectors[tenant_id])))
        id_map = self._id_to_item[tenant_id]
        return [id_map[int(label)] for label in labels[0]]

    def delete(self, tenant_id: str, item_id: str) -> None:
        """Remove one entry from the tenant's graph if present."""
        if not tenant_id.strip():
            raise ValueError("HnswVectorIndex.delete requires a non-blank tenant_id")
        index = self._indices.get(tenant_id)
        labels = self._item_to_id.get(tenant_id, {})
        label: int | None = labels.pop(item_id, None)
        if index is not None and label is not None:
            index.mark_deleted(label)
            self._id_to_item[tenant_id].pop(label, None)
            self._vectors[tenant_id].pop(item_id, None)


def build_vector_index(backend: str | None = None) -> Any:
    """Build the vector index backend: ``flat`` (default), ``hnsw`` or ``auto``.

    ``auto`` uses hnswlib when importable, otherwise falls back to the flat
    exact index. Unknown backend names raise ValueError (fail-closed).
    """
    from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex

    resolved = (backend or "flat").strip().lower()
    if resolved == "flat":
        return InMemoryVectorIndex()
    if resolved == "auto":
        return HnswVectorIndex() if hnsw_available() else InMemoryVectorIndex()
    if resolved == "hnsw":
        return HnswVectorIndex()
    raise ValueError(f"unknown vector backend: {backend!r}")
