"""Redis-backed L2 assembled-context cache tests (fake client + live Redis)."""

from __future__ import annotations

import os
import socket
import time
import uuid

import pytest

from dashanan.application.assembled_context_cache import AssembledContextCache
from dashanan.application.assembly_result import AssemblyResult
from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.redis_assembled_context_cache import (
    KEY_PREFIX,
    RedisAssembledContextCache,
    deserialize_result,
    serialize_result,
)


def _result(assembly_id: str = "asm-1") -> AssemblyResult:
    """Build one AssemblyResult with a single item."""
    return AssemblyResult(
        items=[
            MemoryItem(
                item_id="item-1",
                source_zone=ZoneId.EPISODIC,
                payload="payload text",
                token_count=5,
                score=0.4,
            )
        ],
        degraded=False,
        zones_unavailable=[],
        assembly_id=assembly_id,
        trace_id="trace-1",
        token_count_total=5,
        token_budget=100,
    )


class _FakeRedis:
    """In-memory stand-in for redis.Redis used by unit tests."""

    def __init__(self) -> None:
        self.store: dict[str, tuple[str, float | None]] = {}
        self.px_values: list[int | None] = []
        self.fail = False

    def get(self, key: str) -> str | None:
        """Return a value if present and not expired."""
        if self.fail:
            raise ConnectionError("redis down")
        entry = self.store.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and time.monotonic() >= expires_at:
            self.store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: str, px: int | None = None) -> bool:
        """Store a value with an optional millisecond TTL."""
        if self.fail:
            raise ConnectionError("redis down")
        self.px_values.append(px)
        expires_at = None if px is None else time.monotonic() + px / 1000.0
        self.store[key] = (value, expires_at)
        return True

    def scan_iter(self, match: str = "*") -> list[str]:
        """Return keys matching a prefix pattern."""
        if self.fail:
            raise ConnectionError("redis down")
        prefix = match.rstrip("*")
        return [key for key in list(self.store) if key.startswith(prefix)]


def test_serialize_and_deserialize_round_trip() -> None:
    """AssemblyResult serializes to JSON and back without losing fields."""
    original = _result("asm-42")
    restored = deserialize_result(serialize_result(original))
    assert restored.assembly_id == "asm-42"
    assert restored.trace_id == "trace-1"
    assert restored.token_count_total == 5
    assert restored.token_budget == 100
    assert restored.degraded is False
    assert len(restored.items) == 1
    item = restored.items[0]
    assert item.item_id == "item-1"
    assert item.source_zone is ZoneId.EPISODIC
    assert item.payload == "payload text"
    assert item.token_count == 5
    assert item.score == 0.4


def test_redis_cache_put_get_round_trip_and_ttl_jitter() -> None:
    """put stores with a jittered millisecond TTL; get returns the same result."""
    client = _FakeRedis()
    cache = RedisAssembledContextCache(
        "redis://unused:6379/0", ttl_seconds=5.0, jitter_fraction=0.10, client=client
    )
    cache.put("key-1", _result("asm-1"))
    assert cache.get("key-1").assembly_id == "asm-1"
    assert KEY_PREFIX + "key-1" in client.store
    assert len(cache.size.__self__._client.store) == 1
    px = client.px_values[0]
    assert 4500 <= px <= 5500


def test_redis_cache_key_is_tenant_prefixed() -> None:
    """Cache keys reuse the tenant-prefixed request key builder."""

    class _Req:
        def __init__(self, tenant: str) -> None:
            self.tenant_id = tenant
            self.session_id = "s"
            self.task = "t"
            self.token_budget = 100
            self.max_items = 10
            self.min_provenance_conf = 0.0
            self.zones = None
            self.as_of = None
            self.query_embedding = None

    assert RedisAssembledContextCache.make_key(_Req("t1")) == AssembledContextCache.make_key(_Req("t1"))
    assert RedisAssembledContextCache.make_key(_Req("t1")) != RedisAssembledContextCache.make_key(_Req("t2"))


def test_redis_failures_degrade_to_cache_miss_and_skip_put() -> None:
    """A Redis outage never raises: get returns None and put is skipped."""
    client = _FakeRedis()
    client.fail = True
    cache = RedisAssembledContextCache("redis://unused:6379/0", client=client)
    cache.put("k", _result())
    assert cache.get("k") is None
    assert cache.size() == 0


def _live_redis_url() -> str | None:
    """Return a reachable Redis URL (env override or local test container)."""
    candidates = [os.environ.get("DASHANAN_TEST_REDIS_URL", "").strip(), "redis://127.0.0.1:6380/0"]
    for url in candidates:
        if not url:
            continue
        # Use urlsplit so credential-bearing URLs (redis://:password@host:port/db,
        # which is what this project's own docker-compose Redis requires) parse
        # correctly -- a naive split on ":" mis-reads the password as the port.
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        try:
            with socket.create_connection(
                (parts.hostname or "127.0.0.1", parts.port or 6379), timeout=0.5
            ):
                return url
        except OSError:
            continue
    return None


_LIVE_URL = _live_redis_url()
requires_redis = pytest.mark.skipif(_LIVE_URL is None, reason="no reachable Redis server")


@requires_redis
def test_live_redis_put_get_and_ttl_expiry() -> None:
    """Against a real Redis server, put/get work and short TTLs expire."""
    cache = RedisAssembledContextCache(_LIVE_URL, ttl_seconds=0.3, jitter_fraction=0.0)
    key = f"live:{uuid.uuid4().hex}"
    cache.put(key, _result("live-asm"))
    assert cache.get(key).assembly_id == "live-asm"
    assert cache.size() >= 1
    time.sleep(0.5)
    assert cache.get(key) is None


@requires_redis
def test_live_redis_api_assemble_second_call_hits_redis(monkeypatch) -> None:
    """DASHANAN_REDIS_URL wires the Redis cache into the API route."""
    import jwt
    from fastapi.testclient import TestClient

    from dashanan.api.app import create_app
    from dashanan.api.composition import build_app_context

    monkeypatch.setenv("DASHANAN_REDIS_URL", _LIVE_URL)
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    assert isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)
    app = create_app(ctx)
    now = int(time.time())
    token = jwt.encode(
        {
            "tenant_id": "redis-tenant",
            "scope": "context:read",
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        bytes(range(32)),
        algorithm="HS256",
    )
    payload = {"session_id": "s", "task": f"redis probe {uuid.uuid4().hex}", "token_budget": 256}
    with TestClient(app) as client:
        first = client.post("/context/assemble", json=payload, headers={"Authorization": f"Bearer {token}"})
        second = client.post("/context/assemble", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["assembly_id"] == second.json()["assembly_id"]
    assert ctx.assembled_context_cache.size() >= 1


@requires_redis
def test_builtin_resp_client_works_without_redis_py(monkeypatch) -> None:
    """When redis-py is unavailable the built-in RESP client still talks to Redis."""
    from dashanan.infrastructure import redis_assembled_context_cache as module

    monkeypatch.setattr(module, "_redis", None)
    cache = RedisAssembledContextCache(_LIVE_URL, ttl_seconds=0.5, jitter_fraction=0.0, socket_timeout=1.0)
    assert cache.client_provider == "builtin-resp"
    key = f"builtin:{uuid.uuid4().hex}"
    cache.put(key, _result("builtin-asm"))
    assert cache.get(key).assembly_id == "builtin-asm"
    assert cache.size() >= 1
    time.sleep(0.7)
    assert cache.get(key) is None


@requires_redis
def test_redis_auto_detection_is_on_by_default_when_reachable(monkeypatch) -> None:
    """Without DASHANAN_REDIS_URL or explicit disable, a reachable Redis is auto-detected."""
    from dashanan.api.app import create_app
    from dashanan.api.composition import build_app_context

    monkeypatch.delenv("DASHANAN_REDIS_URL", raising=False)
    monkeypatch.delenv("DASHANAN_REDIS_AUTO", raising=False)
    monkeypatch.setenv("DASHANAN_REDIS_AUTO_URL", _LIVE_URL)
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    assert isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)
    create_app(ctx)


def test_redis_auto_detection_falls_back_to_in_process_when_unreachable(monkeypatch) -> None:
    """An unreachable auto-detected Redis keeps the in-process cache."""
    from dashanan.api.composition import build_app_context
    from dashanan.infrastructure import redis_assembled_context_cache as module

    monkeypatch.delenv("DASHANAN_REDIS_URL", raising=False)
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "1")
    monkeypatch.setattr(module, "redis_reachable", lambda *_a, **_k: False)
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    assert isinstance(ctx.assembled_context_cache, AssembledContextCache)
    assert not isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)


@requires_redis
def test_redis_auto_detection_can_be_disabled(monkeypatch) -> None:
    """DASHANAN_REDIS_AUTO=0 keeps the in-process cache even when Redis is reachable."""
    from dashanan.api.composition import build_app_context

    monkeypatch.delenv("DASHANAN_REDIS_URL", raising=False)
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    monkeypatch.setenv("DASHANAN_REDIS_AUTO_URL", _LIVE_URL)
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    assert isinstance(ctx.assembled_context_cache, AssembledContextCache)
    assert not isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)


@requires_redis
def test_redis_reachable_probe_requires_working_credentials() -> None:
    """The reachability probe fails when AUTH credentials do not work (round-trip check)."""
    from dashanan.infrastructure.redis_assembled_context_cache import redis_reachable

    assert redis_reachable(_LIVE_URL, timeout=1.0) is True
    hostport = _LIVE_URL.split("://", 1)[1]
    assert redis_reachable(f"redis://:wrongpass@{hostport}", timeout=1.0) is False
    assert redis_reachable("redis://127.0.0.1:1/0", timeout=0.2) is False
