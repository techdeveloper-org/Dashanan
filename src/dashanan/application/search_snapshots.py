"""Stable pagination snapshots for ``POST /memory/search``.

A cursor points at one immutable snapshot of the assembled result list rather
than an offset into a live reassembly, so concurrent writes between page
requests cannot duplicate or skip items. Snapshots expire after a short TTL
and are bounded in count so long-lived services do not grow without limit.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SearchSnapshot:
    """One frozen search result page source."""

    tenant_id: str
    retrieval_mode: str
    items: tuple[object, ...]
    created_at: float


class SearchSnapshotStore:
    """In-process bounded TTL store of immutable search result snapshots."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 120.0,
        max_snapshots: int = 64,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """Configure snapshot lifetime, capacity and clock."""
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_snapshots <= 0:
            raise ValueError("max_snapshots must be positive")
        self._ttl_seconds = ttl_seconds
        self._max_snapshots = max_snapshots
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, SearchSnapshot] = OrderedDict()

    def put(
        self, *, tenant_id: str, retrieval_mode: str, items: tuple[object, ...]
    ) -> str:
        """Store one snapshot and return its opaque token."""
        token = uuid.uuid4().hex
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            self._entries[token] = SearchSnapshot(
                tenant_id=tenant_id,
                retrieval_mode=retrieval_mode,
                items=items,
                created_at=now,
            )
            while len(self._entries) > self._max_snapshots:
                self._entries.popitem(last=False)
        return token

    def get(self, token: str, *, tenant_id: str) -> SearchSnapshot | None:
        """Return a live snapshot for this tenant, or ``None`` when missing/expired."""
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            snapshot = self._entries.get(token)
            if snapshot is None or snapshot.tenant_id != tenant_id:
                return None
            return snapshot

    def _evict_locked(self, now: float) -> None:
        expired = [
            token
            for token, snapshot in self._entries.items()
            if now - snapshot.created_at >= self._ttl_seconds
        ]
        for token in expired:
            self._entries.pop(token, None)
