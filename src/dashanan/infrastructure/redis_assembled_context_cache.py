"""Redis-backed L2 assembled-context cache (Shape B, HLD Section 12E).

Implements the same contract as the in-process `AssembledContextCache`:
tenant-prefixed SHA-256 keys over the request fields, TTL 5 s with +-10%
jitter, only non-degraded results stored. Values are JSON-serialized
`AssemblyResult` payloads. Every Redis error degrades to a cache miss/put
skip so assembly never fails because the cache is unavailable.
"""

from __future__ import annotations

import json
import logging
import random
from typing import Any

from dashanan.application.assembled_context_cache import AssembledContextCache
from dashanan.application.assembly_result import AssemblyResult
from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.zone import ZoneId

logger = logging.getLogger(__name__)

try:  # optional dependency (redis-py)
    import redis as _redis
except Exception:  # noqa: BLE001 -- optional dependency
    _redis = None  # type: ignore[assignment]

KEY_PREFIX = "dashanan:l2:assemble:"


def serialize_result(result: AssemblyResult) -> str:
    """Serialize one AssemblyResult to JSON for Redis storage."""
    return json.dumps(
        {
            "assembly_id": result.assembly_id,
            "trace_id": result.trace_id,
            "degraded": result.degraded,
            "token_count_total": result.token_count_total,
            "token_budget": result.token_budget,
            "zones_unavailable": [zone.value for zone in result.zones_unavailable],
            "items": [
                {
                    "item_id": item.item_id,
                    "source_zone": item.source_zone.value,
                    "payload": item.payload,
                    "token_count": item.token_count,
                    "score": item.score,
                }
                for item in result.items
            ],
        }
    )


def deserialize_result(raw: str) -> AssemblyResult:
    """Rebuild an AssemblyResult from its Redis JSON payload."""
    data = json.loads(raw)
    return AssemblyResult(
        items=[
            MemoryItem(
                item_id=item["item_id"],
                source_zone=ZoneId(item["source_zone"]),
                payload=item["payload"],
                token_count=int(item["token_count"]),
                score=float(item.get("score", 0.0)),
            )
            for item in data.get("items", [])
        ],
        degraded=bool(data.get("degraded", False)),
        zones_unavailable=[ZoneId(value) for value in data.get("zones_unavailable", [])],
        assembly_id=str(data.get("assembly_id", "")),
        trace_id=str(data.get("trace_id", "")),
        token_count_total=int(data.get("token_count_total", 0)),
        token_budget=int(data.get("token_budget", 0)),
    )


class RedisAssembledContextCache:
    """Redis L2 cache with the same key/TTL/jitter contract as L1's in-process cache."""

    def __init__(
        self,
        url: str,
        *,
        ttl_seconds: float = 5.0,
        jitter_fraction: float = 0.10,
        socket_timeout: float = 0.5,
        client: Any = None,
    ) -> None:
        """Bind the cache to a Redis URL (or a supplied client for tests)."""
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be positive, got {ttl_seconds}")
        if not (0.0 <= jitter_fraction < 1.0):
            raise ValueError(f"jitter_fraction must be in [0, 1), got {jitter_fraction}")
        if client is None:
            if _redis is None:
                raise RuntimeError("redis package is not installed")
            client = _redis.Redis.from_url(
                url,
                socket_timeout=socket_timeout,
                socket_connect_timeout=socket_timeout,
                decode_responses=True,
            )
        self._client = client
        self._ttl = ttl_seconds
        self._jitter = jitter_fraction
        self._rng = random.Random()

    @staticmethod
    def make_key(request: Any) -> str:
        """Build the same tenant-prefixed key as the in-process cache."""
        return AssembledContextCache.make_key(request)

    def get(self, key: str) -> AssemblyResult | None:
        """Fetch and decode one cached assembly; Redis errors count as a miss."""
        try:
            raw = self._client.get(KEY_PREFIX + key)
        except Exception as exc:  # noqa: BLE001 -- cache failure must not fail assembly
            logger.warning("redis L2 get failed, treating as miss: %s", exc)
            return None
        if raw is None:
            return None
        try:
            return deserialize_result(raw)
        except Exception as exc:  # noqa: BLE001 -- corrupt entry treated as miss
            logger.warning("redis L2 entry could not be decoded: %s", exc)
            return None

    def put(self, key: str, result: AssemblyResult) -> None:
        """Store a non-degraded assembly with a jittered millisecond TTL."""
        jittered = self._ttl * (1.0 + self._rng.uniform(-self._jitter, self._jitter))
        ttl_ms = max(1, round(jittered * 1000))
        try:
            self._client.set(KEY_PREFIX + key, serialize_result(result), px=ttl_ms)
        except Exception as exc:  # noqa: BLE001 -- cache failure must not fail assembly
            logger.warning("redis L2 put failed: %s", exc)

    def size(self) -> int:
        """Return the number of cached assembly keys currently present."""
        try:
            return sum(1 for _ in self._client.scan_iter(match=KEY_PREFIX + "*"))
        except Exception:  # noqa: BLE001
            return 0
