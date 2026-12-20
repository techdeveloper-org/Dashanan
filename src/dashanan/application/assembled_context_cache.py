"""L2 assembled-context cache (HLD Section 12E).

Shape A stands in for the Shape B Redis layer with an in-process LRU:
tenant-prefixed keys over the request fields that affect assembly, a 5-second
TTL with +-10% jitter (uniform TTLs cause correlated expiry), bounded size.
Only non-degraded results are stored.
"""

from __future__ import annotations

import hashlib
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

DEFAULT_L2_TTL_SECONDS = 5.0
DEFAULT_JITTER_FRACTION = 0.10
DEFAULT_MAX_ENTRIES = 1024


class AssembledContextCache:
    """Thread-safe tenant-prefixed LRU cache for non-degraded assembly results."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_L2_TTL_SECONDS,
        jitter_fraction: float = DEFAULT_JITTER_FRACTION,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """Create a cache.

        Args:
            ttl_seconds: Base time-to-live; must be positive.
            jitter_fraction: Per-entry TTL jitter fraction in [0, 1).
            max_entries: Maximum cached assemblies; must be positive.
            clock: Monotonic time source (injectable for tests).

        Raises:
            ValueError: If any argument is out of range.
        """
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be positive, got {ttl_seconds}")
        if not (0.0 <= jitter_fraction < 1.0):
            raise ValueError(f"jitter_fraction must be in [0, 1), got {jitter_fraction}")
        if max_entries <= 0:
            raise ValueError(f"max_entries must be positive, got {max_entries}")
        self._ttl = ttl_seconds
        self._jitter = jitter_fraction
        self._max_entries = max_entries
        self._clock = clock or time.monotonic
        self._rng = random.Random()
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def make_key(request: Any) -> str:
        """Build a tenant-prefixed key from the assembly request fields."""
        embedding = getattr(request, "query_embedding", None)
        embedding_digest = (
            hashlib.sha256(",".join(f"{v:.6f}" for v in embedding).encode()).hexdigest()
            if embedding
            else "-"
        )
        zones = getattr(request, "zones", None)
        zones_part = ",".join(sorted(z.value for z in zones)) if zones else "*"
        as_of = getattr(request, "as_of", None)
        parts = [
            request.tenant_id,
            request.session_id,
            request.task or "",
            str(request.token_budget),
            str(request.max_items),
            f"{request.min_provenance_conf:.6f}",
            zones_part,
            as_of.isoformat() if as_of else "-",
            embedding_digest,
        ]
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def get(self, key: str) -> Any | None:
        """Return a live cached result for ``key`` (LRU refresh), or None."""
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, result = entry
            if now >= expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return result

    def put(self, key: str, result: Any) -> None:
        """Store a result with a jittered TTL; evict the LRU entry over capacity."""
        now = self._clock()
        jittered = self._ttl * (1.0 + self._rng.uniform(-self._jitter, self._jitter))
        with self._lock:
            self._entries[key] = (now + jittered, result)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def size(self) -> int:
        """Return the number of stored entries."""
        with self._lock:
            return len(self._entries)
