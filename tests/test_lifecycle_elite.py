"""Elite lifecycle tests: OAQ-12 fast-track, outbox relay, index maintenance."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.provenance_outbox import ProvenanceOutboxRelay
from dashanan.application.shape_a_lifecycle import (
    make_episodic_fast_track_job,
    make_index_maintenance_job,
    make_provenance_outbox_relay_job,
)
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.provenance_record import ProvenanceRecord, SourceType
from dashanan.domain.zone import ZoneId

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _MutableClock:
    """Clock double with a fixed instant."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        """Return the fixed instant."""
        return self._now


class _LocalProvider:
    """Local embedding double with a configurable model id."""

    is_local = True

    def __init__(self, model_id: str = "new-embed-model") -> None:
        self.model_id = model_id
        self.calls = 0

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Count calls and return a fixed 4-d vector."""
        self.calls += 1
        return (0.25, 0.5, 0.75, 1.0)


def _ctx(provider: object = None) -> AppContext:
    """Build a Shape A context with a mutable clock."""

    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )
    ctx.clock = _MutableClock(_NOW)
    return ctx


def _episode(seq: int, occurred_at: datetime, token_count: int, episode_id: str | None = None) -> Episode:
    """Build one ACTIVE episode."""
    return Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=episode_id or Episode.episode_id_for("t1", "s1", seq),
        seq=seq,
        occurred_at=occurred_at,
        written_at=occurred_at,
        payload=f"payload {seq}",
        actors=("user",),
        token_count=token_count,
        state=EpisodeState.ACTIVE,
        score_terms={},
    )


def test_fast_track_archives_old_short_episode_but_keeps_long_and_fresh() -> None:
    """OAQ-12: <64 tokens and old archives directly; long or fresh stays ACTIVE."""
    ctx = _ctx()
    short_old = _episode(0, _NOW - timedelta(hours=2), token_count=10)
    long_old = _episode(1, _NOW - timedelta(hours=2), token_count=100)
    short_fresh = _episode(2, _NOW - timedelta(minutes=5), token_count=10)
    for episode in (short_old, long_old, short_fresh):
        ctx.shape_a_episodic.append(episode)
        ctx.shape_a_retrieval_index.index_item(
            tenant_id="t1",
            item_id=f"idx-{episode.seq}",
            source_zone=ZoneId.EPISODIC,
            text=episode.payload,
            vector=(0.1, 0.2, 0.3, 0.4),
            model_id="fake",
        )
    job = make_episodic_fast_track_job(ctx, token_threshold=64, max_age_seconds=3600)
    assert job() == {"tenants": 1, "fast_track_archived": 1}
    states = {e.seq: e.state for e in ctx.shape_a_episodic.all_episodes("t1")}
    assert states[0] is EpisodeState.ARCHIVED
    assert states[1] is EpisodeState.ACTIVE
    assert states[2] is EpisodeState.ACTIVE
    assert job()["fast_track_archived"] == 0


def test_fast_track_validates_parameters() -> None:
    """Non-positive threshold or age is rejected."""
    ctx = _ctx()
    for kwargs in ({"token_threshold": 0}, {"max_age_seconds": 0}):
        try:
            make_episodic_fast_track_job(ctx, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {kwargs}")


class _FlakySink:
    """Provenance sink that can be switched into failure mode."""

    def __init__(self) -> None:
        self.records: list[Any] = []
        self.fail = True

    def append(self, record: Any) -> None:
        """Append or raise depending on the fail flag."""
        if self.fail:
            raise RuntimeError("zone 7 down")
        self.records.append(record)


def _record(item_id: str = "item-1") -> ProvenanceRecord:
    """Build one valid provenance record."""
    return ProvenanceRecord.create(
        tenant_id="t1",
        provenance_id=str(uuid.uuid4()),
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        source_type=SourceType.USER_STATED,
        write_timestamp=_NOW,
        actor="test",
        change="test_write",
        retrieval_context_hash=hashlib.sha256(item_id.encode()).hexdigest(),
    )


def test_outbox_relay_keeps_records_pending_until_sink_recovers() -> None:
    """A failed relay leaves the record pending; a healthy sink later drains it."""
    ctx = _ctx()
    sink = _FlakySink()
    relay = ProvenanceOutboxRelay(sink=sink)
    ctx.provenance_outbox_relay = relay
    relay.submit(_record())
    assert relay.pending_count() == 1
    job = make_provenance_outbox_relay_job(ctx)
    assert job() == {"relayed": 0, "remaining": 1}
    sink.fail = False
    assert job() == {"relayed": 1, "remaining": 0}
    assert len(sink.records) == 1
    assert job() == {"relayed": 0, "remaining": 0}


def test_outbox_submit_relays_synchronously_to_healthy_sink() -> None:
    """Normal path: submit delivers immediately so provenance is visible at once."""
    ctx = _ctx()
    relay = ProvenanceOutboxRelay(sink=ctx.shape_a_provenance_conflict)
    relay.submit(_record("item-sync"))
    assert relay.pending_count() == 0
    records = ctx.shape_a_provenance.find_by_item_id("t1", "item-sync")
    assert len(records) == 1


def test_index_maintenance_reindexes_on_model_change_and_drops_archived() -> None:
    """Model mismatch triggers a re-embed; archived episodes are dropped."""
    provider = _LocalProvider("new-embed-model")
    ctx = _ctx(provider)
    active = _episode(0, _NOW - timedelta(minutes=1), token_count=20, episode_id="ep-active")
    archived = _episode(1, _NOW - timedelta(minutes=1), token_count=20, episode_id="ep-archived")
    ctx.shape_a_episodic.append(active)
    ctx.shape_a_episodic.append(archived)
    ctx.shape_a_episodic.replace_episode(
        Episode(
            tenant_id=archived.tenant_id,
            session_id=archived.session_id,
            episode_id=archived.episode_id,
            seq=archived.seq,
            occurred_at=archived.occurred_at,
            written_at=archived.written_at,
            payload=archived.payload,
            actors=archived.actors,
            token_count=archived.token_count,
            state=EpisodeState.ARCHIVED,
            score_terms={},
        )
    )
    for episode in (active, archived):
        ctx.shape_a_retrieval_index.index_item(
            tenant_id="t1",
            item_id=episode.episode_id,
            source_zone=ZoneId.EPISODIC,
            text=episode.payload,
            vector=(0.1, 0.2, 0.3, 0.4),
            model_id="old-embed-model",
        )
    job = make_index_maintenance_job(ctx)
    outcome = job()
    assert outcome["reindexed"] == 1
    assert outcome["dropped"] == 1
    snapshot = ctx.shape_a_retrieval_index.catalog_snapshot("t1")
    assert [entry["item_id"] for entry in snapshot] == ["ep-active"]
    assert snapshot[0]["model_id"] == "new-embed-model"
    assert provider.calls == 1


def test_index_maintenance_without_provider_is_a_noop() -> None:
    """No embedding provider means no index maintenance work."""
    ctx = _ctx(provider=None)
    assert make_index_maintenance_job(ctx)() == {"reindexed": 0, "dropped": 0}


def test_recall_increments_episodic_access_count() -> None:
    """Assembling an episodic candidate bumps its access count for the score."""
    from dashanan.application.context_assembly_request import ContextAssemblyRequest
    from dashanan.domain.tenant_credential import sign_tenant_credential

    ctx = _ctx(provider=None)
    episode = _episode(0, _NOW, token_count=20)
    ctx.shape_a_episodic.append(episode)
    assert ctx.shape_a_episodic.access_count("t1", episode.episode_id) == 1
    credential = sign_tenant_credential(
        secret=_TENANT_CREDENTIAL_KEY,
        tenant_id="t1",
        issued_at=datetime.now(UTC),
    )
    ctx.memory_orchestrator.assemble_context(
        ContextAssemblyRequest(
            tenant_id="t1",
            session_id="s1",
            task="payload",
            token_budget=512,
            zones=[ZoneId.EPISODIC],
            tenant_credential=credential,
        )
    )
    assert ctx.shape_a_episodic.access_count("t1", episode.episode_id) == 2


def test_worker_from_env_rejects_invalid_f_cap(monkeypatch) -> None:
    """DASHANAN_EPISODIC_F_CAP must parse as an integer."""
    from dashanan.application.shape_a_lifecycle import worker_from_env

    monkeypatch.setenv("DASHANAN_LIFECYCLE_INTERVAL", "5")
    monkeypatch.setenv("DASHANAN_EPISODIC_F_CAP", "abc")
    try:
        worker_from_env(_ctx(provider=None))
    except ValueError:
        pass
    else:
        raise AssertionError("invalid f_cap must raise ValueError")
