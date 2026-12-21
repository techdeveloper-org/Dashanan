"""ZoneRepository adapters over bespoke SQL read helpers (Shape B assembly path).

SQL adapters for Zones 3 and 7 deliberately do not implement the generic
ZoneRepository protocol themselves (their public surfaces stay unchanged);
these thin request-scoped adapters expose ``fetch(ZoneQuery)`` for the
per-request Shape B orchestrator by delegating to the SQL read helpers.
"""

from __future__ import annotations

from typing import Any

from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.ports import ZoneQuery


class SqlSemanticZoneAdapter:
    """Expose Zone 3 SQL rows through ZoneRepository.fetch."""

    def __init__(self, semantic_repository: Any) -> None:
        """Bind to a SqlSemanticRepository or ConflictAwareSemanticRepository."""
        self._repository = semantic_repository

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Return Zone 3 candidates via the wrapped SQL read helper."""
        helper = getattr(self._repository, "_fetch_items", None)
        if helper is None:
            inner = getattr(self._repository, "_semantic_repository", None)
            helper = getattr(inner, "_fetch_items", None)
        if helper is None:
            return []
        return list(helper(query))


class SqlProvenanceZoneAdapter:
    """Expose Zone 7 SQL rows through ZoneRepository.fetch."""

    def __init__(self, provenance_repository: Any) -> None:
        """Bind to a SqlProvenanceRepository or conflict-detecting wrapper."""
        self._repository = provenance_repository

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Return Zone 7 candidates via the wrapped SQL read helper."""
        helper = getattr(self._repository, "_fetch_items", None)
        if helper is None:
            inner = getattr(self._repository, "_wrapped", None)
            helper = getattr(inner, "_fetch_items", None)
        if helper is None:
            return []
        return list(helper(query))
