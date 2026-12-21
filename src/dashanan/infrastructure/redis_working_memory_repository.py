"""Redis-backed Shape B Zone 1 working memory adapter (ADR-005).

Each ``(tenant_id, session_id)`` session gets its own physical Redis hash
(items keyed by item_id, JSON-serialized ``WorkingItem``) plus a sorted set
(score = last_access epoch seconds) implementing LRU/idle-TTL eviction and
the 200-item default capacity. A global Redis set tracks registered sessions.
Supports redis-py when installed and falls back to the project's builtin
RESP2 client.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.ports import Clock, ZoneQuery
from dashanan.domain.working_item import WorkingItem
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.redis_assembled_context_cache import _MiniRedisClient
from dashanan.infrastructure.working_memory_lru_repository import (
    DEFAULT_CAPACITY_PER_SESSION,
    DEFAULT_IDLE_TTL_SECONDS,
    WorkingMemoryLRURepository,
)

_KEY_PREFIX = "dashanan:working:"
_SESSIONS_KEY = f"{_KEY_PREFIX}sessions"


class RedisWorkingMemoryRepository(WorkingMemoryLRURepository):
    """Shape B Zone 1 repository backed by Redis hashes + sorted sets."""

    def __init__(
        self,
        url: str,
        clock: Clock,
        capacity_per_session: int = DEFAULT_CAPACITY_PER_SESSION,
        idle_ttl_seconds: float = DEFAULT_IDLE_TTL_SECONDS,
        *,
        client: object | None = None,
    ) -> None:
        """Bind the adapter to Redis URL/client and policy limits."""
        WorkingMemoryLRURepository.__init__(
            self,
            clock=clock,
            capacity_per_session=capacity_per_session,
            idle_ttl_seconds=idle_ttl_seconds,
        )
        if not url.strip() and client is None:
            raise ValueError("RedisWorkingMemoryRepository requires a non-blank url")
        if client is None:
            client = _MiniRedisClient(url, timeout=1.0)
        self._client: Any = client

    @staticmethod
    def _session_hash(tenant_id: str, session_id: str) -> str:
        digest = hashlib.sha256(
            f"{tenant_id}\x00{session_id}".encode()
        ).hexdigest()[:32]
        return digest

    def _keys(self, tenant_id: str, session_id: str) -> tuple[str, str]:
        digest = self._session_hash(tenant_id, session_id)
        return (
            f"{_KEY_PREFIX}{digest}:items",
            f"{_KEY_PREFIX}{digest}:access",
        )

    def _execute(self, *parts: str) -> Any:
        client = self._client
        execute_command = getattr(client, "execute_command", None)
        if callable(execute_command):
            return execute_command(*parts)
        execute = getattr(client, "execute", None)
        if callable(execute):
            return execute(*parts)
        return getattr(client, parts[0].lower())(*parts[1:])

    @staticmethod
    def _encode(item: WorkingItem) -> str:
        return json.dumps(
            {
                "tenant_id": item.tenant_id,
                "session_id": item.session_id,
                "item_id": item.item_id,
                "payload": item.payload,
                "token_count": item.token_count,
                "written_at": item.written_at.isoformat(),
                "last_access_at": item.last_access_at.isoformat(),
                "score_terms": dict(item.score_terms),
            }
        )

    @staticmethod
    def _decode(raw: str) -> WorkingItem:
        data = json.loads(raw)
        return WorkingItem(
            tenant_id=data["tenant_id"],
            session_id=data["session_id"],
            item_id=data["item_id"],
            payload=data["payload"],
            token_count=int(data["token_count"]),
            written_at=datetime.fromisoformat(data["written_at"]),
            last_access_at=datetime.fromisoformat(data["last_access_at"]),
            score_terms={
                str(k): float(v) for k, v in (data.get("score_terms") or {}).items()
            },
        )

    @staticmethod
    def _as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _ensure_session_registered(self, tenant_id: str, session_id: str) -> None:
        self._execute(
            "SADD", _SESSIONS_KEY, json.dumps([tenant_id, session_id], separators=(",", ":"))
        )

    def _known_sessions(self) -> list[tuple[str, str]]:
        members = self._execute("SMEMBERS", _SESSIONS_KEY)
        if not isinstance(members, list):
            return []
        sessions: list[tuple[str, str]] = []
        for member in members:
            try:
                tenant_id, session_id = json.loads(str(member))
            except Exception:  # noqa: BLE001 -- ignore corrupt registry member
                continue
            sessions.append((str(tenant_id), str(session_id)))
        return sessions

    def _evict_locked(
        self, tenant_id: str, session_id: str, now: datetime
    ) -> list[str]:
        items_key, access_key = self._keys(tenant_id, session_id)
        cutoff = (now.timestamp() - self._idle_ttl.total_seconds())
        expired = self._execute("ZRANGEBYSCORE", access_key, "-inf", repr(cutoff))
        if not isinstance(expired, list) or not expired:
            return []
        ids = [str(member) for member in expired]
        for item_id in ids:
            self._execute("HDEL", items_key, item_id)
            self._execute("ZREM", access_key, item_id)
        return ids

    def put(
        self,
        tenant_id: str,
        session_id: str,
        item_id: str,
        payload: str,
        token_count: int,
        score_terms: dict[str, float] | None = None,
    ) -> WorkingItem:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("session_id", session_id)
        now = self._clock.now()
        self._evict_locked(tenant_id, session_id, now)
        item = WorkingItem(
            tenant_id=tenant_id,
            session_id=session_id,
            item_id=item_id,
            payload=payload,
            token_count=token_count,
            written_at=now,
            last_access_at=now,
            score_terms=dict(score_terms) if score_terms else {},
        )
        items_key, access_key = self._keys(tenant_id, session_id)
        self._execute("HSET", items_key, item_id, self._encode(item))
        self._execute("ZADD", access_key, repr(now.timestamp()), item_id)
        self._ensure_session_registered(tenant_id, session_id)
        while self._as_int(self._execute("HLEN", items_key)) > self._capacity_per_session:
            oldest = self._execute("ZRANGE", access_key, "0", "0")
            if not isinstance(oldest, list) or not oldest:
                break
            victim = str(oldest[0])
            self._execute("ZREM", access_key, victim)
            self._execute("HDEL", items_key, victim)
        return item

    def get(self, tenant_id: str, session_id: str, item_id: str) -> WorkingItem | None:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("session_id", session_id)
        now = self._clock.now()
        self._evict_locked(tenant_id, session_id, now)
        items_key, access_key = self._keys(tenant_id, session_id)
        raw = self._execute("HGET", items_key, item_id)
        if raw is None:
            return None
        item = self._decode(str(raw))
        refreshed = WorkingItem(
            tenant_id=item.tenant_id,
            session_id=item.session_id,
            item_id=item.item_id,
            payload=item.payload,
            token_count=item.token_count,
            written_at=item.written_at,
            last_access_at=now,
            score_terms=dict(item.score_terms),
        )
        self._execute("HSET", items_key, item_id, self._encode(refreshed))
        self._execute("ZADD", access_key, repr(now.timestamp()), item_id)
        return refreshed

    def delete_item(self, tenant_id: str, item_id: str) -> bool:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("item_id", item_id)
        removed = False
        for tenant, session in self._known_sessions():
            if tenant != tenant_id:
                continue
            items_key, access_key = self._keys(tenant, session)
            if self._as_int(self._execute("HDEL", items_key, item_id)):
                self._execute("ZREM", access_key, item_id)
                removed = True
        return removed

    def items_for_session(
        self, tenant_id: str, session_id: str, *, sweep_expired: bool = True
    ) -> list[WorkingItem]:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("session_id", session_id)
        if sweep_expired:
            self._evict_locked(tenant_id, session_id, self._clock.now())
        items_key, _access_key = self._keys(tenant_id, session_id)
        raw_items = self._execute("HVALS", items_key)
        if not isinstance(raw_items, list):
            return []
        decoded = [self._decode(str(raw)) for raw in raw_items]
        decoded.sort(key=lambda item: (item.written_at, item.item_id))
        return decoded

    def update_score_terms(
        self, tenant_id: str, item_id: str, terms: Mapping[str, float]
    ) -> bool:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("item_id", item_id)
        updated = False
        for tenant, session in self._known_sessions():
            if tenant != tenant_id:
                continue
            items_key, _access_key = self._keys(tenant, session)
            raw = self._execute("HGET", items_key, item_id)
            if raw is None:
                continue
            item = self._decode(str(raw))
            merged = dict(item.score_terms)
            merged.update({str(name): float(value) for name, value in terms.items()})
            replaced = WorkingItem(
                tenant_id=item.tenant_id,
                session_id=item.session_id,
                item_id=item.item_id,
                payload=item.payload,
                token_count=item.token_count,
                written_at=item.written_at,
                last_access_at=item.last_access_at,
                score_terms=merged,
            )
            self._execute("HSET", items_key, item_id, self._encode(replaced))
            updated = True
        return updated

    def is_available(self) -> bool:
        """Return True when the backing Redis server answers PING."""
        try:
            return str(self._execute("PING")) == "PONG"
        except Exception:  # noqa: BLE001 -- readiness probe must not raise
            return False

    def sessions(self) -> list[tuple[str, str]]:
        return self._known_sessions()

    def evict_expired(self, tenant_id: str, session_id: str) -> list[str]:
        self._require_non_blank("tenant_id", tenant_id)
        self._require_non_blank("session_id", session_id)
        return self._evict_locked(tenant_id, session_id, self._clock.now())

    def session_item_count(self, tenant_id: str, session_id: str) -> int:
        self._evict_locked(tenant_id, session_id, self._clock.now())
        items_key, _access_key = self._keys(tenant_id, session_id)
        return self._as_int(self._execute("HLEN", items_key))

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        candidates: list[WorkingItem] = []
        for tenant, session in self._known_sessions():
            if tenant != query.tenant_id:
                continue
            candidates.extend(self.items_for_session(tenant, session))
        candidates.sort(
            key=lambda item: (item.last_access_at, item.item_id), reverse=True
        )
        return [
            MemoryItem(
                item_id=item.item_id,
                source_zone=ZoneId.WORKING,
                payload=item.payload,
                token_count=item.token_count,
                score=0.0,
            )
            for item in candidates[: query.max_items]
        ]
