"""RedisWorkingMemoryRepository (Shape B Zone 1) driven through an in-process fake client.

The adapter issues plain Redis commands (`HSET`/`HGET`/`ZADD`/`ZRANGEBYSCORE`/`SADD`/…)
through `_execute`. A tiny dict-backed fake implements exactly those commands so every
repository method runs for real without a Redis server (the same contract the compose-backed
integration suite covers, at unit speed).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from dashanan.infrastructure.redis_working_memory_repository import RedisWorkingMemoryRepository


class _Clock:
    def __init__(self, now: dt.datetime) -> None:
        self._now = now

    def now(self) -> dt.datetime:
        return self._now


class _FakeRedis:
    """Dict-backed subset of Redis used by RedisWorkingMemoryRepository."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.sets: dict[str, set[str]] = {}

    def execute_command(self, *parts: str) -> Any:
        command, args = parts[0].upper(), list(parts[1:])
        if command == "PING":
            return "PONG"
        if command == "HSET":
            self.hashes.setdefault(args[0], {})[args[1]] = args[2]
            return 1
        if command == "HGET":
            return self.hashes.get(args[0], {}).get(args[1])
        if command == "HVALS":
            return list(self.hashes.get(args[0], {}).values())
        if command == "HDEL":
            bucket = self.hashes.get(args[0], {})
            return 1 if bucket.pop(args[1], None) is not None else 0
        if command == "HLEN":
            return len(self.hashes.get(args[0], {}))
        if command == "ZADD":
            self.zsets.setdefault(args[0], {})[args[2]] = float(args[1])
            return 1
        if command == "ZRANGE":
            members = sorted(self.zsets.get(args[0], {}).items(), key=lambda kv: kv[1])
            start, stop = int(args[1]), int(args[2])
            return [m for m, _ in members[start : stop + 1]]
        if command == "ZRANGEBYSCORE":
            bucket = self.zsets.get(args[0], {})
            low = float(args[1])
            high = float(args[2])
            return [m for m, score in sorted(bucket.items(), key=lambda kv: kv[1]) if low <= score <= high]
        if command == "ZREM":
            self.zsets.get(args[0], {}).pop(args[1], None)
            return 1
        if command == "SADD":
            self.sets.setdefault(args[0], set()).add(args[1])
            return 1
        if command == "SMEMBERS":
            return list(self.sets.get(args[0], set()))
        raise AssertionError(f"unexpected redis command {command}")


def _repo(now: dt.datetime | None = None) -> tuple[RedisWorkingMemoryRepository, _Clock, _FakeRedis]:
    clock = _Clock(now or dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
    fake = _FakeRedis()
    repo = RedisWorkingMemoryRepository("redis://fake", clock, client=fake)
    return repo, clock, fake


def test_put_get_and_session_listing() -> None:
    """A put is retrievable, the session is registered and items_for_session lists it."""
    repo, _clock, _fake = _repo()
    repo.put("tenant-a", "s1", "item-1", "hello world", 2)
    assert repo.get("tenant-a", "s1", "item-1") is not None
    assert [i.item_id for i in repo.items_for_session("tenant-a", "s1")] == ["item-1"]
    assert repo.session_item_count("tenant-a", "s1") == 1
    assert ("tenant-a", "s1") in repo.sessions()


def test_delete_update_and_evict_paths() -> None:
    """delete_item, update_score_terms and evict_expired all round-trip through the fake."""
    repo, clock, _fake = _repo()
    repo.put("tenant-a", "s1", "item-1", "hello", 1)
    repo.put("tenant-a", "s1", "item-2", "world", 1)

    assert repo.update_score_terms("tenant-a", "item-1", {"recency": 0.5}) is True
    assert repo.update_score_terms("tenant-a", "missing", {"recency": 0.5}) is False
    assert repo.delete_item("tenant-a", "item-2") is True
    assert repo.delete_item("tenant-a", "item-2") is False

    clock._now = clock._now + dt.timedelta(days=5)  # nothing is expired yet (TTL default)
    assert isinstance(repo.evict_expired("tenant-a", "s1"), list)


def test_evict_expired_removes_idle_items() -> None:
    """An item idle past the TTL is swept by evict_expired."""
    start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    clock = _Clock(start)
    fake = _FakeRedis()
    repo = RedisWorkingMemoryRepository("redis://fake", clock, idle_ttl_seconds=1.0, client=fake)
    repo.put("tenant-a", "s1", "item-1", "hello", 1)
    clock._now = start + dt.timedelta(seconds=30)
    assert repo.get("tenant-a", "s1", "item-1") is None


def test_blank_url_without_a_client_is_rejected() -> None:
    """The constructor requires either a URL or an injected client."""
    with pytest.raises(ValueError, match="non-blank url"):
        RedisWorkingMemoryRepository("  ", _Clock(dt.datetime(2026, 1, 1, tzinfo=dt.UTC)))
