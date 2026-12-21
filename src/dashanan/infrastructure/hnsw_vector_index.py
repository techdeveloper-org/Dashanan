"""HNSW VectorIndexPort adapters + threshold switch (HLD ADR-007).

Two HNSW backends share one interface:

- ``hnswlib`` when the optional wheel is installed (fast C++ graph);
- a pure-Python HNSW graph fallback (same M=16, efConstruction=200,
  efSearch=64, cosine space) so ``DASHANAN_VECTOR_BACKEND=hnsw`` works on
  machines where hnswlib cannot be built.

``SwitchingVectorIndex`` keeps the exact flat index below ``threshold``
vectors per tenant (default 10,000) and switches that tenant to the HNSW
graph at/above the threshold.
"""

from __future__ import annotations

import heapq
import math
import random
from typing import Any

from dashanan.domain.vector_entry import VectorEntry

try:  # pragma: no cover - exercised only when the optional wheel is installed
    import hnswlib as _hnswlib  # type: ignore[import-untyped]
except Exception:  # noqa: BLE001 -- optional dependency
    _hnswlib = None

HNSW_M = 16
HNSW_EF_CONSTRUCTION = 200
HNSW_EF_SEARCH = 64
HNSW_SWITCH_THRESHOLD = 10_000


def hnsw_available() -> bool:
    """True when the optional hnswlib package can be imported."""
    return _hnswlib is not None


def hnsw_backend() -> str:
    """Return which HNSW implementation ``HnswVectorIndex`` will use."""
    return "hnswlib" if _hnswlib is not None else "pure-python"


def hnsw_backend_info() -> dict[str, Any]:
    """Report provenance of the loaded `hnswlib` module (fork, version, file, API)."""
    info: dict[str, Any] = {
        "backend": hnsw_backend(),
        "provider": None,
        "provider_version": None,
        "module_file": None,
        "is_compiled_extension": False,
        "required_api_present": False,
    }
    if _hnswlib is None:
        return info
    module_file = getattr(_hnswlib, "__file__", None)
    info["module_file"] = module_file
    info["is_compiled_extension"] = bool(
        module_file and str(module_file).lower().endswith((".pyd", ".so", ".dylib"))
    )
    try:
        import importlib.metadata as _metadata

        distributions = _metadata.packages_distributions().get("hnswlib", [])
        if distributions:
            info["provider"] = distributions[0]
            info["provider_version"] = _metadata.version(distributions[0])
    except Exception:  # noqa: BLE001 -- metadata is best-effort provenance
        pass
    info["required_api_present"] = hasattr(_hnswlib, "Index")
    return info


class _PyHnswGraph:
    """Minimal pure-Python HNSW graph (cosine distance, unit-normalized vectors)."""

    def __init__(
        self,
        dimension: int,
        m: int = HNSW_M,
        ef_construction: int = HNSW_EF_CONSTRUCTION,
        ef_search: int = HNSW_EF_SEARCH,
        seed: int = 1234,
    ) -> None:
        """Create an empty graph for one tenant."""
        self.dimension = dimension
        self.m = m
        self.ef_construction = ef_construction
        self.ef_search = ef_search
        self._rng = random.Random(seed)
        self._ml = 1.0 / math.log(m)
        self._vectors: dict[int, tuple[float, ...]] = {}
        self._levels: dict[int, int] = {}
        self._links: dict[tuple[int, int], list[int]] = {}
        self._deleted: set[int] = set()
        self._entry: int | None = None
        self._max_level = -1
        self._next_label = 0

    def add(self, label: int, vector: tuple[float, ...]) -> None:
        """Insert one unit-normalized vector at a random level."""
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        unit = tuple(v / norm for v in vector)
        level = min(16, int(-math.log(max(1e-12, self._rng.random())) * self._ml))
        self._vectors[label] = unit
        self._levels[label] = level
        self._deleted.discard(label)
        if self._entry is None:
            self._entry = label
            self._max_level = level
            for layer in range(level + 1):
                self._links[(label, layer)] = []
            return
        current = self._entry
        for layer in range(self._max_level, level, -1):
            current = self._greedy(unit, current, layer)
        for layer in range(min(level, self._max_level), -1, -1):
            candidates = self._search_layer(unit, current, self.ef_construction, layer)
            neighbors = self._select_neighbors(candidates, self.m, exclude=label)
            self._links[(label, layer)] = neighbors
            for neighbor in neighbors:
                neighbor_links = self._links.setdefault((neighbor, layer), [])
                if label not in neighbor_links:
                    neighbor_links.append(label)
                if len(neighbor_links) > self.m:
                    scored = sorted(
                        neighbor_links,
                        key=lambda candidate: self._distance(unit, self._vectors[candidate]),
                    )[: self.m]
                    self._links[(neighbor, layer)] = scored
            if candidates:
                current = candidates[0][1]
        if level > self._max_level:
            self._entry = label
            self._max_level = level

    def remove(self, label: int) -> None:
        """Tombstone one label so it is skipped in results."""
        self._deleted.add(label)

    def search(self, vector: tuple[float, ...], top_k: int) -> list[int]:
        """Return up to ``top_k`` labels by ascending cosine distance."""
        if self._entry is None:
            return []
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        unit = tuple(v / norm for v in vector)
        current = self._entry
        for layer in range(self._max_level, 0, -1):
            current = self._greedy(unit, current, layer)
        candidates = self._search_layer(unit, current, max(self.ef_search, top_k), 0)
        ordered = [label for _dist, label in candidates if label not in self._deleted]
        return ordered[:top_k]

    def _select_neighbors(
        self, candidates: list[tuple[float, int]], m: int, exclude: int | None = None
    ) -> list[int]:
        """HNSW neighbour-selection heuristic with diversity (Algorithm 4)."""
        selected: list[int] = []
        for distance, candidate in candidates:
            if candidate == exclude:
                continue
            if len(selected) >= m:
                break
            if all(
                self._distance(self._vectors[candidate], self._vectors[other]) > distance
                for other in selected
            ):
                selected.append(candidate)
        if len(selected) < m:
            for _distance, candidate in candidates:
                if candidate != exclude and candidate not in selected:
                    selected.append(candidate)
                if len(selected) >= m:
                    break
        return selected

    def _distance(self, a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return 1.0 - sum(x * y for x, y in zip(a, b, strict=True))

    def _greedy(self, query: tuple[float, ...], entry: int, layer: int) -> int:
        current = entry
        current_distance = self._distance(query, self._vectors[current])
        improved = True
        while improved:
            improved = False
            for neighbor in self._links.get((current, layer), []):
                distance = self._distance(query, self._vectors[neighbor])
                if distance < current_distance:
                    current_distance = distance
                    current = neighbor
                    improved = True
        return current

    def _search_layer(
        self, query: tuple[float, ...], entry: int, ef: int, layer: int
    ) -> list[tuple[float, int]]:
        visited = {entry}
        entry_distance = self._distance(query, self._vectors[entry])
        candidates: list[tuple[float, int]] = [(entry_distance, entry)]
        best: list[tuple[float, int]] = [(-entry_distance, entry)]
        while candidates:
            distance, current = heapq.heappop(candidates)
            worst_distance = -best[0][0]
            if len(best) >= ef and distance > worst_distance:
                break
            for neighbor in self._links.get((current, layer), []):
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                neighbor_distance = self._distance(query, self._vectors[neighbor])
                if len(best) < ef or neighbor_distance < -best[0][0]:
                    heapq.heappush(candidates, (neighbor_distance, neighbor))
                    heapq.heappush(best, (-neighbor_distance, neighbor))
                    if len(best) > ef:
                        heapq.heappop(best)
        return sorted(((-neg_distance, label) for neg_distance, label in best))


class HnswVectorIndex:
    """Per-tenant HNSW index: hnswlib when installed, pure-Python graph otherwise."""

    def __init__(self, m: int = HNSW_M, ef_construction: int = HNSW_EF_CONSTRUCTION) -> None:
        """Create an empty adapter."""
        self._m = m
        self._ef_construction = ef_construction
        self._backend = hnsw_backend()
        self._indices: dict[str, Any] = {}
        self._dimensions: dict[str, int] = {}
        self._id_to_item: dict[str, dict[int, str]] = {}
        self._item_to_id: dict[str, dict[str, int]] = {}
        self._next_label: dict[str, int] = {}
        self._vectors: dict[str, dict[str, tuple[float, ...]]] = {}
        self._entries: dict[str, dict[str, VectorEntry]] = {}

    def _ensure_index(self, tenant_id: str, dimension: int) -> Any:
        """Create the tenant's index on first use (fixed dimension per tenant)."""
        if tenant_id in self._dimensions and self._dimensions[tenant_id] != dimension:
            raise ValueError(
                f"tenant {tenant_id!r} vectors have dimension {self._dimensions[tenant_id]}, "
                f"got {dimension}"
            )
        if tenant_id not in self._indices:
            if self._backend == "hnswlib":
                index = _hnswlib.Index(space="cosine", dim=dimension)
                index.init_index(
                    max_elements=HNSW_SWITCH_THRESHOLD,
                    ef_construction=self._ef_construction,
                    M=self._m,
                )
                index.set_ef(HNSW_EF_SEARCH)
                self._indices[tenant_id] = index
            else:
                self._indices[tenant_id] = _PyHnswGraph(
                    dimension, m=self._m, ef_construction=self._ef_construction
                )
            self._dimensions[tenant_id] = dimension
            self._id_to_item[tenant_id] = {}
            self._item_to_id[tenant_id] = {}
            self._next_label[tenant_id] = 0
            self._vectors[tenant_id] = {}
            self._entries[tenant_id] = {}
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
        if self._backend == "hnswlib":
            index.add_items([list(entry.vector)], [label])
        else:
            index.add(label, tuple(entry.vector))
        self._vectors[entry.tenant_id][entry.item_id] = tuple(entry.vector)
        self._entries[entry.tenant_id][entry.item_id] = entry

    def search(self, tenant_id: str, query_vector: tuple[float, ...], top_k: int) -> list[str]:
        """Nearest-neighbour cosine search inside one tenant's graph."""
        if not tenant_id.strip():
            raise ValueError("HnswVectorIndex.search requires a non-blank tenant_id")
        if not query_vector:
            raise ValueError("HnswVectorIndex.search requires a non-empty query_vector")
        if top_k <= 0:
            raise ValueError(f"HnswVectorIndex.search requires top_k > 0, got {top_k}")
        index = self._indices.get(tenant_id)
        if index is None:
            return []
        limit = min(top_k, len(self._vectors[tenant_id]))
        id_map = self._id_to_item[tenant_id]
        entries = self._entries[tenant_id]
        candidates: list[tuple[float, float, str]] = []
        if self._backend == "hnswlib":
            labels, distances = index.knn_query([list(query_vector)], k=limit)
            for label, distance in zip(labels[0], distances[0], strict=False):
                item_id = id_map.get(int(label))
                if item_id is None:
                    continue
                entry = entries[item_id]
                timestamp = entry.updated_at.timestamp() if entry.updated_at else 0.0
                candidates.append((float(distance), -timestamp, item_id))
        else:
            from dashanan.domain.vector_entry import cosine_similarity

            for label in index.search(tuple(query_vector), limit):
                item_id = id_map.get(label)
                if item_id is None:
                    continue
                entry = entries[item_id]
                distance = 1.0 - cosine_similarity(tuple(query_vector), entry.vector)
                timestamp = entry.updated_at.timestamp() if entry.updated_at else 0.0
                candidates.append((float(distance), -timestamp, item_id))
        candidates.sort(key=lambda triple: (triple[0], triple[1], triple[2]))
        return [item_id for _distance, _ts, item_id in candidates]

    def delete(self, tenant_id: str, item_id: str) -> None:
        """Remove one entry from the tenant's graph if present."""
        if not tenant_id.strip():
            raise ValueError("HnswVectorIndex.delete requires a non-blank tenant_id")
        labels = self._item_to_id.get(tenant_id, {})
        label: int | None = labels.pop(item_id, None)
        index = self._indices.get(tenant_id)
        if index is not None and label is not None:
            if self._backend == "hnswlib":
                index.mark_deleted(label)
            else:
                index.remove(label)
            self._id_to_item[tenant_id].pop(label, None)
            self._vectors[tenant_id].pop(item_id, None)
            self._entries[tenant_id].pop(item_id, None)


class SwitchingVectorIndex:
    """Flat exact index below ``threshold`` per tenant, HNSW at/above."""

    def __init__(self, flat: Any, hnsw: Any, threshold: int = HNSW_SWITCH_THRESHOLD) -> None:
        """Compose the two backends with a per-tenant size threshold."""
        if threshold <= 0:
            raise ValueError(f"threshold must be positive, got {threshold}")
        self._flat = flat
        self._hnsw = hnsw
        self._threshold = threshold
        self._items: dict[str, set[str]] = {}
        self._hnsw_ready: set[str] = set()

    def upsert(self, entry: VectorEntry) -> None:
        """Index into the flat store and (when active) the HNSW graph."""
        self._flat.upsert(entry)
        items = self._items.setdefault(entry.tenant_id, set())
        items.add(entry.item_id)
        if entry.tenant_id in self._hnsw_ready:
            self._hnsw.upsert(entry)
            return
        if len(items) >= self._threshold:
            self._build_hnsw(entry.tenant_id)

    def _build_hnsw(self, tenant_id: str) -> None:
        """Replay the tenant's flat entries into the HNSW graph."""
        for existing in self._flat.entries(tenant_id):
            self._hnsw.upsert(existing)
        self._hnsw_ready.add(tenant_id)

    def get_entry(self, tenant_id: str, item_id: str) -> VectorEntry | None:
        """Delegate entry lookup to the flat store (source of truth)."""
        getter = getattr(self._flat, "get_entry", None)
        return getter(tenant_id, item_id) if getter is not None else None

    def search(self, tenant_id: str, query_vector: tuple[float, ...], top_k: int) -> list[str]:
        """Search via HNSW when the tenant is over threshold, flat otherwise."""
        if tenant_id in self._hnsw_ready:
            return list(self._hnsw.search(tenant_id, query_vector, top_k))
        return list(self._flat.search(tenant_id, query_vector, top_k))

    def delete(self, tenant_id: str, item_id: str) -> None:
        """Delete from both stores and fall back to flat below the threshold."""
        self._flat.delete(tenant_id, item_id)
        items = self._items.get(tenant_id)
        if items is not None:
            items.discard(item_id)
        if tenant_id in self._hnsw_ready:
            self._hnsw.delete(tenant_id, item_id)
            if items is None or len(items) < self._threshold:
                self._hnsw_ready.discard(tenant_id)


def build_vector_index(backend: str | None = None) -> Any:
    """Build the vector index backend: ``flat`` (default), ``hnsw`` or ``auto``.

    ``auto`` wires the threshold switch: exact flat below 10,000 vectors per
    tenant, HNSW at/above. Unknown backend names raise ValueError.
    """
    from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex

    resolved = (backend or "flat").strip().lower()
    if resolved == "flat":
        return InMemoryVectorIndex()
    if resolved == "auto":
        return SwitchingVectorIndex(
            flat=InMemoryVectorIndex(), hnsw=HnswVectorIndex(), threshold=HNSW_SWITCH_THRESHOLD
        )
    if resolved == "hnsw":
        return HnswVectorIndex()
    raise ValueError(f"unknown vector backend: {backend!r}")
