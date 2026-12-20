"""L2 assembled-context cache, write-path rotation scheduling, zone config f_cap."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.assembled_context_cache import AssembledContextCache

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _FakeClock:
    """Settable monotonic clock for cache tests."""

    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value


def _cache(clock: _FakeClock, **kwargs: Any) -> AssembledContextCache:
    """Build an AssembledContextCache on a fake clock."""
    kwargs.setdefault("ttl_seconds", 5.0)
    return AssembledContextCache(clock=clock, **kwargs)


def test_cache_hit_returns_same_object_and_lru_refreshes_order() -> None:
    """get returns a live entry; capacity eviction removes the least recently used."""
    clock = _FakeClock()
    cache = _cache(clock, max_entries=2, jitter_fraction=0.0)
    cache.put("k1", {"id": 1})
    cache.put("k2", {"id": 2})
    assert cache.get("k1") == {"id": 1}
    cache.put("k3", {"id": 3})
    assert cache.size() == 2
    assert cache.get("k2") is None
    assert cache.get("k1") == {"id": 1}
    assert cache.get("k3") == {"id": 3}


def test_cache_entry_expires_after_ttl() -> None:
    """An entry older than its TTL is evicted on read."""
    clock = _FakeClock()
    cache = _cache(clock, ttl_seconds=5.0, jitter_fraction=0.0)
    cache.put("k", "value")
    clock.value += 4.9
    assert cache.get("k") == "value"
    clock.value += 0.2
    assert cache.get("k") is None


def test_cache_ttl_jitter_stays_within_ten_percent_band() -> None:
    """Every stored entry's TTL lies in [0.9, 1.1] x base TTL."""
    clock = _FakeClock()
    cache = _cache(clock, ttl_seconds=5.0, jitter_fraction=0.10)
    for index in range(50):
        cache.put(f"k{index}", index)
        expires_at = cache._entries[f"k{index}"][0]
        ttl = expires_at - clock.value
        assert 4.5 - 1e-9 <= ttl <= 5.5 + 1e-9


def test_cache_key_is_tenant_prefixed() -> None:
    """Same request fields for another tenant produce a different key."""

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

    assert AssembledContextCache.make_key(_Req("t1")) != AssembledContextCache.make_key(_Req("t2"))


def test_cache_rejects_invalid_configuration() -> None:
    """Bad TTL, jitter or capacity raise at construction."""
    for kwargs in (
        {"ttl_seconds": 0},
        {"jitter_fraction": 1.0},
        {"max_entries": 0},
    ):
        try:
            AssembledContextCache(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


# --------------------------------------------------------------- API + runtime


class _LocalProvider:
    """Local embedding double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> list[float]:
        """Return a fixed vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(scope: str, tenant: str = "tenant-a") -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant: str = "tenant-a") -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant)}"}


def _ctx() -> AppContext:
    """Shape A context with local embedding provider."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )


def test_api_assemble_serves_second_call_from_l2_cache() -> None:
    """Repeated identical assemble requests return the cached assembly_id."""
    app = create_app(_ctx())
    payload = {"session_id": "s1", "task": "cache probe", "token_budget": 512}
    with TestClient(app) as client:
        first = client.post("/context/assemble", json=payload, headers=_auth("context:read"))
        second = client.post("/context/assemble", json=payload, headers=_auth("context:read"))
        other_tenant = client.post(
            "/context/assemble", json=payload, headers=_auth("context:read", tenant="tenant-b")
        )
        other_budget = client.post(
            "/context/assemble",
            json={**payload, "token_budget": 1024},
            headers=_auth("context:read"),
        )
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["assembly_id"] == second.json()["assembly_id"]
    assert other_tenant.json()["assembly_id"] != first.json()["assembly_id"]
    assert other_budget.json()["assembly_id"] != first.json()["assembly_id"]


def test_api_episodic_write_schedules_rotation_deadline_immediately() -> None:
    """AC-018/write-path hook: a backdated episodic write is due on the shared wheel."""
    ctx = _ctx()
    app = create_app(ctx)
    old_time = datetime.now(UTC) - timedelta(days=120)
    with TestClient(app) as client:
        write = client.post(
            "/memory/write",
            json={
                "session_id": "sched",
                "content": {
                    "text": "old episodic fact",
                    "zone_hint": "2-episodic",
                    "occurred_at": old_time.isoformat(),
                },
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
    assert write.status_code == 202, write.text
    sweep = ctx.episodic_rotation_runtime.run_sweep("tenant-a")
    assert len(sweep.transitioned) == 1
    episode = ctx.shape_a_episodic.all_episodes("tenant-a")[0]
    assert episode.state.value == "compressed"


def test_mcp_remember_schedules_rotation_deadline_on_shared_wheel() -> None:
    """MCP remember puts the deadline on the same runtime wheel the sweep uses."""
    from dashanan.mcp.server import DashananMCPServer

    class _MutableClock:
        def __init__(self) -> None:
            self.value = datetime.now(UTC)

        def now(self) -> datetime:
            return self.value

    ctx = _ctx()
    clock = _MutableClock()
    ctx.clock = clock
    create_app(ctx)
    server = DashananMCPServer(ctx, tenant_id="mcp-tenant")
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "scheduled fact"}},
        }
    )
    assert ctx.episodic_rotation_runtime.run_sweep("mcp-tenant").transitioned == ()
    clock.value = clock.value + timedelta(days=120)
    assert len(ctx.episodic_rotation_runtime.run_sweep("mcp-tenant").transitioned) == 1


def test_zone_config_f_cap_and_threshold_drive_rotation_runtime() -> None:
    """PUT /zones/2-episodic/config changes the runtime threshold and f_cap."""
    ctx = _ctx()
    app = create_app(ctx)
    with TestClient(app) as client:
        current = client.get("/zones/2-episodic/config", headers=_auth("admin:zones"))
        assert current.status_code == 200, current.text
        body = current.json()
        body["compress_threshold"] = 0.25
        body["f_cap"] = 55
        updated = client.put("/zones/2-episodic/config", json=body, headers=_auth("admin:zones"))
        assert updated.status_code == 200, updated.text
        assert updated.json()["f_cap"] == 55
    assert ctx.episodic_rotation_runtime.policy_for("tenant-a").compress_threshold == 0.25
    assert ctx.episodic_rotation_runtime.f_cap_for("tenant-a") == 55


def test_custom_scoring_weights_flow_into_write_score_and_explain() -> None:
    """AC-017: operator scoring weights are used for the write score."""
    ctx = _ctx()
    app = create_app(ctx)
    with TestClient(app) as client:
        config = client.get("/config/scoring", headers=_auth("admin:zones"))
        assert config.status_code == 200, config.text
        scoring = config.json()
        scoring.update({"w1": 0.5, "w2": 0.1, "w3": 0.1, "w4": 0.1, "w5": 0.1, "w6": 0.1})
        put = client.put("/config/scoring", json=scoring, headers=_auth("admin:zones"))
        assert put.status_code == 200, put.text
        write = client.post(
            "/memory/write",
            json={
                "session_id": "weights",
                "content": {"text": "weighted fact", "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert write.status_code == 202, write.text
        write_id = write.json()["write_id"]
        explained = client.post(f"/items/{write_id}/score:explain", headers=_auth("context:read"))
    assert explained.status_code == 200, explained.text
    body = explained.json()
    assert body["weights"]["w1"] == 0.5
    terms = body["score_terms"]
    weighted = sum(body["weights"][f"w{i}"] * terms[name] for i, name in enumerate(
        ["recency", "frequency", "importance", "user_affinity", "task_relevance", "provenance_confidence"], start=1
    ))
    assert abs(body["score"] - weighted) < 1e-6
