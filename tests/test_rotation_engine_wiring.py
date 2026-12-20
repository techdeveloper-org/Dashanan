"""Shape A RotationEngine wiring: timer wheel, transition port, events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from dashanan.api.composition import build_app_context
from dashanan.application.rotation_engine import RotationEnginePortError
from dashanan.application.shape_a_lifecycle import make_episodic_rotation_sweep_job
from dashanan.application.shape_a_rotation import (
    ShapeAEpisodicCandidatePort,
    ShapeAEpisodicTransitionPort,
)
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.zone import ZoneId

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _MutableClock:
    """Clock double with a fixed instant."""

    def now(self) -> datetime:
        """Return the fixed instant."""
        return _NOW


class _RecordingBus:
    """Event bus capturing every published event."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Record one published event."""
        self.events.append((event_type, payload))


def _ctx() -> Any:
    """Shape A context with a fixed clock and recording bus."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    ctx.clock = _MutableClock()
    ctx.event_bus = _RecordingBus()
    return ctx


def _episode(seq: int, occurred_at: datetime) -> Episode:
    """Build one ACTIVE episode with a valid identifier."""
    return Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=f"ep-{seq}",
        seq=seq,
        occurred_at=occurred_at,
        written_at=occurred_at,
        payload=f"payload {seq}",
        actors=("user",),
        token_count=4,
        state=EpisodeState.ACTIVE,
        score_terms={},
    )


def test_rotation_engine_job_compresses_old_episode_and_publishes_event() -> None:
    """The engine timer wheel pops the overdue deadline and publishes memory.compressed."""
    ctx = _ctx()
    ctx.shape_a_episodic.append(_episode(0, _NOW - timedelta(days=120)))
    ctx.shape_a_episodic.append(_episode(1, _NOW - timedelta(minutes=1)))
    outcome = make_episodic_rotation_sweep_job(ctx)()
    assert outcome == {"tenants": 1, "evaluated": 2, "compressed": 1, "skipped": 0}
    compressed_events = [event for event in ctx.event_bus.events if event[0] == "memory.compressed"]
    assert len(compressed_events) == 1
    payload = compressed_events[0][1]
    assert payload["item_id"] == "ep-0"
    assert payload["zone"] == ZoneId.EPISODIC.value
    assert payload["generation"] == 1
    assert payload["original_tokens"] == 4
    states = {e.episode_id: e.state for e in ctx.shape_a_episodic.all_episodes("t1")}
    assert states["ep-0"] is EpisodeState.COMPRESSED
    assert states["ep-1"] is EpisodeState.ACTIVE


def test_rotation_engine_job_is_idempotent_on_second_sweep() -> None:
    """A second sweep finds nothing due and emits no further compression."""
    ctx = _ctx()
    ctx.shape_a_episodic.append(_episode(0, _NOW - timedelta(days=120)))
    job = make_episodic_rotation_sweep_job(ctx)
    assert job()["compressed"] == 1
    ctx.event_bus.events.clear()
    assert job() == {"tenants": 1, "evaluated": 0, "compressed": 0, "skipped": 0}
    assert ctx.event_bus.events == []


def test_candidate_port_raises_port_error_for_missing_episode() -> None:
    """A deadline for a deleted episode fails the port with RotationEnginePortError."""
    ctx = _ctx()
    port = ShapeAEpisodicCandidatePort(ctx.shape_a_episodic, lambda _ep: 0.5)
    try:
        port.current_state("t1", ZoneId.EPISODIC, "missing-id")
    except RotationEnginePortError:
        pass
    else:
        raise AssertionError("missing episode must raise RotationEnginePortError")


def test_transition_port_marks_compressed_and_advances_generation() -> None:
    """The transition port persists COMPRESSED and returns generation metadata."""
    ctx = _ctx()
    ctx.shape_a_episodic.append(_episode(0, _NOW))
    port = ShapeAEpisodicTransitionPort(ctx.shape_a_episodic)
    first = port.compress("t1", ZoneId.EPISODIC, "ep-0")
    assert (first.generation, first.original_tokens, first.compressed_tokens) == (1, 4, 4)
    assert ctx.shape_a_episodic.get_episode("t1", "ep-0").state is EpisodeState.COMPRESSED
    second = port.compress("t1", ZoneId.EPISODIC, "ep-0")
    assert second.generation == 2
    try:
        port.compress("t1", ZoneId.EPISODIC, "ep-missing")
    except RotationEnginePortError:
        pass
    else:
        raise AssertionError("missing episode must raise RotationEnginePortError")
