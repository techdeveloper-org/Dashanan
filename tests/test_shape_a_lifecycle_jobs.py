"""Tests for Shape A lifecycle jobs (working expiry + episodic backstop)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.shape_a_lifecycle import (
    build_shape_a_lifecycle_worker,
    make_episodic_backstop_job,
    make_episodic_rotation_sweep_job,
    make_evict_expired_working_job,
    worker_from_env,
)
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.working_memory_lru_repository import (
    WorkingMemoryLRURepository,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _MutableClock:
    """Clock double whose instant can be advanced by the test."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        """Return the current instant."""
        return self._now

    def advance(self, **kwargs: Any) -> None:
        """Advance the clock."""
        self._now = self._now + timedelta(**kwargs)


def _ctx(clock: _MutableClock | None = None) -> AppContext:
    """Build a Shape A context, optionally with a replaced clock."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    if clock is not None:
        ctx.clock = clock
    return ctx


def _episode(
    tenant_id: str,
    seq: int,
    occurred_at: datetime,
    state: EpisodeState = EpisodeState.ACTIVE,
) -> Episode:
    """Build one Episode with deterministic identifiers."""
    return Episode(
        tenant_id=tenant_id,
        session_id="s1",
        episode_id=Episode.episode_id_for(tenant_id, "s1", seq),
        seq=seq,
        occurred_at=occurred_at,
        written_at=occurred_at,
        payload=f"payload {seq}",
        actors=("user",),
        token_count=8,
        state=state,
        score_terms={},
    )


_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def test_evict_expired_working_job_sweeps_every_known_session() -> None:
    """The working job evicts idle sessions and reports counts."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    repo = WorkingMemoryLRURepository(clock=clock, idle_ttl_seconds=10)
    ctx.working_repository = repo
    repo.put("t1", "s1", "i1", "hello", 3)
    repo.put("t2", "s2", "i2", "world", 3)
    clock.advance(seconds=60)
    outcome = make_evict_expired_working_job(ctx)()
    assert outcome == {"sessions": 2, "evicted": 2}
    assert repo.session_item_count("t1", "s1") == 0


def test_episodic_backstop_archives_overflow_oldest_first() -> None:
    """Beyond capacity, the oldest episodes become ARCHIVED and leave the index."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    episode_ids: list[str] = []
    for seq in range(4):
        ep = _episode("t1", seq, _NOW - timedelta(minutes=10 - seq))
        ctx.shape_a_episodic.append(ep)
        episode_ids.append(ep.episode_id)
        ctx.shape_a_retrieval_index.index_item(
            tenant_id="t1",
            item_id=f"idx-{seq}",
            source_zone=ZoneId.EPISODIC,
            text=ep.payload,
            vector=(0.1, 0.2, 0.3, 0.4),
            model_id="fake",
        )
    job = make_episodic_backstop_job(ctx, capacity_per_tenant=2)
    outcome = job()
    assert outcome == {"tenants": 1, "archived": 2}
    states = {e.episode_id: e.state for e in ctx.shape_a_episodic.all_episodes("t1")}
    assert states[episode_ids[0]] is EpisodeState.ARCHIVED
    assert states[episode_ids[1]] is EpisodeState.ARCHIVED
    assert states[episode_ids[2]] is EpisodeState.ACTIVE
    assert states[episode_ids[3]] is EpisodeState.ACTIVE
    assert job() == {"tenants": 1, "archived": 0}


def test_episodic_backstop_archives_by_max_age() -> None:
    """Episodes older than max_age_seconds archive regardless of capacity."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    old_ep = _episode("t1", 0, _NOW - timedelta(hours=2))
    new_ep = _episode("t1", 1, _NOW - timedelta(minutes=1))
    ctx.shape_a_episodic.append(old_ep)
    ctx.shape_a_episodic.append(new_ep)
    job = make_episodic_backstop_job(ctx, capacity_per_tenant=100, max_age_seconds=3600)
    assert job() == {"tenants": 1, "archived": 1}
    states = {e.episode_id: e.state for e in ctx.shape_a_episodic.all_episodes("t1")}
    assert states[old_ep.episode_id] is EpisodeState.ARCHIVED
    assert states[new_ep.episode_id] is EpisodeState.ACTIVE


def test_episodic_backstop_skips_already_archived_episode() -> None:
    """An already-archived episode is never counted as archived again."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    ep = _episode("t1", 0, _NOW - timedelta(hours=2), state=EpisodeState.ARCHIVED)
    ctx.shape_a_episodic.append(ep)
    job = make_episodic_backstop_job(ctx, capacity_per_tenant=100, max_age_seconds=60)
    assert job() == {"tenants": 1, "archived": 0}


def test_episodic_backstop_validates_configuration() -> None:
    """Non-positive capacity or max age is rejected at build time."""
    ctx = _ctx()
    for bad in (0, -5):
        try:
            make_episodic_backstop_job(ctx, capacity_per_tenant=bad)
        except ValueError:
            pass
        else:
            raise AssertionError("capacity_per_tenant must be validated")
        try:
            make_episodic_backstop_job(ctx, max_age_seconds=bad)
        except ValueError:
            pass
        else:
            raise AssertionError("max_age_seconds must be validated")


def test_worker_from_env_returns_none_when_interval_unset(monkeypatch) -> None:
    """No DASHANAN_LIFECYCLE_INTERVAL means no worker."""
    monkeypatch.delenv("DASHANAN_LIFECYCLE_INTERVAL", raising=False)
    assert worker_from_env(_ctx()) is None
    monkeypatch.setenv("DASHANAN_LIFECYCLE_INTERVAL", "0")
    assert worker_from_env(_ctx()) is None


def test_worker_from_env_builds_worker_with_configured_jobs(monkeypatch) -> None:
    """A positive interval produces a worker with both jobs registered."""
    monkeypatch.setenv("DASHANAN_LIFECYCLE_INTERVAL", "5")
    monkeypatch.setenv("DASHANAN_LIFECYCLE_EPISODIC_CAPACITY", "42")
    monkeypatch.setenv("DASHANAN_LIFECYCLE_EPISODIC_MAX_AGE", "120")
    worker = worker_from_env(_ctx())
    assert worker is not None
    assert worker.interval_seconds == 5.0
    assert worker.status()["jobs"] == [
        "working_promotion",
        "evict_expired_working",
        "episodic_rotation_sweep",
        "episodic_fast_track",
        "episodic_backstop",
        "provenance_outbox_relay",
        "index_maintenance",
    ]


def test_build_shape_a_lifecycle_worker_registers_both_jobs() -> None:
    """Factory registers the two Shape A jobs and can run once."""
    worker = build_shape_a_lifecycle_worker(_ctx(), interval_seconds=2.5)
    outcomes = worker.run_once()
    assert [o.name for o in outcomes] == [
        "working_promotion",
        "evict_expired_working",
        "episodic_rotation_sweep",
        "episodic_fast_track",
        "episodic_backstop",
        "provenance_outbox_relay",
        "index_maintenance",
    ]
    assert all(o.ok for o in outcomes)


def test_create_app_lifespan_starts_and_stops_worker_when_enabled(monkeypatch) -> None:
    """With DASHANAN_LIFECYCLE_INTERVAL set, app lifespan owns the worker."""
    from fastapi.testclient import TestClient

    from dashanan.api.app import create_app

    monkeypatch.setenv("DASHANAN_LIFECYCLE_INTERVAL", "0.05")
    ctx = _ctx()
    app = create_app(ctx)
    worker = app.state.lifecycle_worker
    assert worker is not None
    with TestClient(app):
        assert worker.status()["running"] is True
    assert worker.status()["running"] is False


def test_create_app_lifespan_is_none_by_default(monkeypatch) -> None:
    """Without the env flag the app carries no lifecycle worker."""
    from dashanan.api.app import create_app

    monkeypatch.delenv("DASHANAN_LIFECYCLE_INTERVAL", raising=False)
    app = create_app(_ctx())
    assert app.state.lifecycle_worker is None


def test_rotation_sweep_compresses_old_episodes_and_keeps_fresh_active() -> None:
    """Score-driven sweep moves a long-idle episode to COMPRESSED only."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    old_ep = _episode("t1", 0, _NOW - timedelta(days=120))
    fresh_ep = _episode("t1", 1, _NOW - timedelta(minutes=1))
    ctx.shape_a_episodic.append(old_ep)
    ctx.shape_a_episodic.append(fresh_ep)
    job = make_episodic_rotation_sweep_job(ctx)
    outcome = job()
    assert outcome["tenants"] == 1
    assert outcome["evaluated"] == 2
    assert outcome["compressed"] == 1
    states = {e.episode_id: e.state for e in ctx.shape_a_episodic.all_episodes("t1")}
    assert states[old_ep.episode_id] is EpisodeState.COMPRESSED
    assert states[fresh_ep.episode_id] is EpisodeState.ACTIVE
    assert job()["compressed"] == 0


def test_rotation_sweep_skips_non_active_episodes() -> None:
    """Compressed and archived episodes are never re-evaluated."""
    clock = _MutableClock(_NOW)
    ctx = _ctx(clock)
    old = _NOW - timedelta(days=120)
    ctx.shape_a_episodic.append(_episode("t1", 0, old, state=EpisodeState.COMPRESSED))
    ctx.shape_a_episodic.append(_episode("t1", 1, old, state=EpisodeState.ARCHIVED))
    job = make_episodic_rotation_sweep_job(ctx)
    assert job() == {"tenants": 1, "evaluated": 0, "compressed": 0, "skipped": 0}


def test_rotation_sweep_validates_parameters() -> None:
    """Bad half-life, threshold, f_cap or access_count raise at build time."""
    ctx = _ctx()
    for kwargs in (
        {"half_life_seconds": 0},
        {"half_life_seconds": -1},
        {"compress_threshold": 1.5},
        {"compress_threshold": -0.1},
        {"f_cap": 0},
        {"access_count": -1},
    ):
        try:
            make_episodic_rotation_sweep_job(ctx, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {kwargs}")
