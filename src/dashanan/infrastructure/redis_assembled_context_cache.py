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
import socket
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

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


class _MiniRedisClient:
    """Zero-dependency RESP2 client used when redis-py is not installed."""

    def __init__(self, url: str, timeout: float = 0.5) -> None:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6379
        # Prefer an IPv4 address. On a Windows host "localhost" resolves to
        # ::1 first, and the failed IPv6 attempt costs ~1s before the IPv4
        # fallback succeeds -- with one fresh TCP socket per command (this
        # client opens a new connection for every call) that made each
        # command take ~1s and made redis_reachable()'s SET/GET probe flake
        # against a perfectly healthy Redis.
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            if infos:
                host = str(infos[0][4][0])
        except OSError:
            pass
        self._host = host
        self._port = port
        self._password = parsed.password or ""
        self._db = int((parsed.path or "").lstrip("/") or 0)
        self._timeout = timeout

    def _command(self, *parts: str) -> Any:
        commands: list[tuple[str, ...]] = []
        if self._password:
            commands.append(("AUTH", self._password))
        if self._db:
            commands.append(("SELECT", str(self._db)))
        commands.append(parts)
        payload = b"".join(
            f"*{len(command)}\r\n".encode()
            + b"".join(
                f"${len(part.encode('utf-8'))}\r\n".encode() + part.encode("utf-8") + b"\r\n"
                for part in command
            )
            for command in commands
        )
        with socket.create_connection((self._host, self._port), timeout=self._timeout) as sock:
            sock.sendall(payload)
            reader = sock.makefile("rb")
            reply: Any = None
            for _ in commands:
                reply = self._read_reply(reader)
            return reply

    @staticmethod
    def _read_reply(reader: Any) -> Any:
        line = reader.readline()
        if not line:
            raise ConnectionError("redis connection closed")
        prefix, _, _rest = line.partition(b"\r\n")
        kind = prefix[:1]
        body = prefix[1:]
        if kind == b"+":
            return body.decode("utf-8")
        if kind == b"-":
            raise ConnectionError(body.decode("utf-8", "replace"))
        if kind == b":":
            return int(body)
        if kind == b"$":
            length = int(body)
            if length == -1:
                return None
            data = reader.read(length + 2)
            return data[:-2].decode("utf-8")
        if kind == b"*":
            count = int(body)
            if count == -1:
                return None
            return [_MiniRedisClient._read_reply(reader) for _ in range(count)]
        raise ConnectionError(f"unexpected RESP reply: {prefix!r}")

    def execute(self, *parts: str) -> Any:
        """Execute one arbitrary RESP command and return its decoded reply."""
        return self._command(*parts)

    def ping(self) -> bool:
        return bool(self._command("PING") == "PONG")

    def get(self, key: str) -> str | None:
        result = self._command("GET", key)
        return None if result is None else str(result)

    def set(self, key: str, value: str, px: int | None = None) -> bool:
        args = ["SET", key, value]
        if px is not None:
            args.extend(["PX", str(px)])
        return bool(self._command(*args) == "OK")

    def scan_iter(self, match: str = "*") -> Iterator[str]:
        cursor = "0"
        while True:
            reply = self._command("SCAN", cursor, "MATCH", match, "COUNT", "200")
            cursor = str(reply[0])
            yield from reply[1]
            if cursor == "0":
                break


def redis_reachable(url: str, timeout: float = 0.2) -> bool:
    """Return True only when a Redis server completes a SET/GET round-trip at ``url``.

    A plain PING can succeed against a password-protected server that would
    reject every later command with NOAUTH; a real write/read round-trip
    verifies the configured credentials and database actually work.
    """
    probe_key = f"{KEY_PREFIX}probe:{uuid.uuid4().hex}"
    try:
        client = _MiniRedisClient(url, timeout=timeout)
        # The probe key TTL must outlive one full SET round-trip + one GET
        # round-trip. _MiniRedisClient opens a fresh TCP connection per
        # command, and on a Windows host with DASHANAN_REDIS_HOST=localhost
        # the ::1 -> 127.0.0.1 fallback costs ~1s per connection, so a 500ms
        # TTL expired before the GET arrived and this probe falsely reported
        # a healthy, authenticated Redis as unreachable.
        return bool(client.set(probe_key, "1", px=10_000) and client.get(probe_key) == "1")
    except Exception:  # noqa: BLE001 -- probe must never raise
        return False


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
            if _redis is not None:
                client = _redis.Redis.from_url(
                    url,
                    socket_timeout=socket_timeout,
                    socket_connect_timeout=socket_timeout,
                    decode_responses=True,
                )
                self.client_provider = "redis-py"
            else:
                client = _MiniRedisClient(url, timeout=socket_timeout)
                self.client_provider = "builtin-resp"
        else:
            self.client_provider = "injected"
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
