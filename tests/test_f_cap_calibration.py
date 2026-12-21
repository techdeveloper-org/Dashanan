"""f_cap telemetry calibration tests (HLD OAQ-20)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from dashanan.api import state as st
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.f_cap_calibration import calibrate_f_cap
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_shape_a_repositories import (
    InMemoryEpisodicRepository,
)
from dashanan.infrastructure.sqlite_shape_a import SqliteEpisodicRepository
from scripts.calibrate_f_cap import main as calibrate_main

_TS = datetime(2026, 1, 1, tzinfo=UTC)


class _FixedClock:
    """Clock returning a fixed instant."""

    def now(self) -> datetime:
        return _TS


def test_calibrate_f_cap_empty_sample_returns_none_not_a_number() -> None:
    """No telemetry means no suggested value (never an invented number)."""
    report = calibrate_f_cap([])
    assert report["suggested_f_cap"] is None
    assert report["sample_size"] == 0


def test_calibrate_f_cap_computes_percentiles_and_suggested_value() -> None:
    """Percentiles use nearest-rank on the sorted sample; suggestion is ceil(p95)."""
    report = calibrate_f_cap(list(range(1, 101)))
    assert report["sample_size"] == 100
    assert report["min"] == 1
    assert report["max"] == 100
    assert report["p50"] == 50
    assert report["p95"] == 95
    assert report["suggested_f_cap"] == 95
    assert report["mean"] == 50.5
    skewed = calibrate_f_cap([1] * 99 + [10])
    assert skewed["p95"] == 1
    assert skewed["suggested_f_cap"] == 1


def test_zone_config_defaults_match_hld_oaq20_starting_values() -> None:
    """Working 20 / Episodic 100 f_cap defaults are exposed on the config."""
    store = st.ZoneConfigStore()
    assert store.get("tenant-a", ZoneId.WORKING).f_cap == 20
    assert store.get("tenant-a", ZoneId.EPISODIC).f_cap == 100


def _episode(seq: int) -> Episode:
    """Build one episode with a valid identifier."""
    return Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id=f"ep-{seq}",
        seq=seq,
        occurred_at=_TS,
        written_at=_TS,
        payload=f"payload {seq}",
        actors=("user",),
        token_count=4,
        state=EpisodeState.ACTIVE,
        score_terms={},
    )


def test_in_memory_access_count_sample_reflects_recorded_reads() -> None:
    """The sample reports 1 for never-read items and the true count otherwise."""
    repo = InMemoryEpisodicRepository(clock=_FixedClock())
    repo.append(_episode(0))
    repo.append(_episode(1))
    repo.record_access("t1", "ep-0")
    repo.record_access("t1", "ep-0")
    assert repo.access_count_sample("t1") == [3, 1]


def test_sqlite_access_count_sample_survives_restart(tmp_path: Path) -> None:
    """Persisted access counts feed the calibration sample after restart."""
    db_path = tmp_path / "telemetry.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    repo.append(_episode(0))
    repo.append(_episode(1))
    for _ in range(4):
        repo.record_access("t1", "ep-1")
    reopened = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    assert reopened.access_count_sample("t1") == [1, 5]
    assert calibrate_f_cap(reopened.access_count_sample("t1"))["suggested_f_cap"] == 5


def test_calibrate_script_prints_json_report_for_db(tmp_path: Path, capsys) -> None:
    """scripts/calibrate_f_cap.py prints the per-tenant stats and apply hint."""
    db_path = tmp_path / "cli.db"
    repo = SqliteEpisodicRepository(db_path, clock=_FixedClock())
    repo.append(_episode(0))
    for _ in range(7):
        repo.record_access("t1", "ep-0")
    exit_code = calibrate_main(["--db", str(db_path)])
    assert exit_code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["tenants"]["t1"]["suggested_f_cap"] == 8
    assert "PUT /zones/2-episodic/config" in output["apply_hint"]
    assert calibrate_main(["--db", str(tmp_path / "missing.db")]) == 2


def test_runtime_f_cap_uses_telemetry_when_sample_is_sufficient() -> None:
    """With >=30 observed episodes, effective f_cap comes from measured p95."""
    from dashanan.api.composition import build_app_context

    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    for seq in range(30):
        ctx.shape_a_episodic.append(_episode(seq))
    assert ctx.episodic_rotation_runtime.f_cap_resolution("t1")["source"] == "default"
    assert ctx.episodic_rotation_runtime.f_cap_for("t1") == 100
    for episode in ctx.shape_a_episodic.all_episodes("t1"):
        ctx.shape_a_episodic.record_access("t1", episode.episode_id)
        ctx.shape_a_episodic.record_access("t1", episode.episode_id)
    fresh = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    fresh.shape_a_episodic = ctx.shape_a_episodic
    from dashanan.application.shape_a_rotation import ShapeARotationRuntime

    runtime = ShapeARotationRuntime(fresh)
    resolution = runtime.f_cap_resolution("t1")
    assert resolution["source"] == "telemetry"
    assert resolution["telemetry_sample"] == 30
    assert resolution["f_cap"] == 3
    assert runtime.f_cap_for("t1") == 3


def test_runtime_f_cap_explicit_config_and_explicit_param_override_telemetry() -> None:
    """Operator overrides (zone config PUT or explicit runtime param) beat telemetry."""
    from dashanan.api.composition import build_app_context
    from dashanan.application.shape_a_rotation import ShapeARotationRuntime

    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    for seq in range(40):
        ctx.shape_a_episodic.append(_episode(seq))
        for _ in range(2):
            ctx.shape_a_episodic.record_access("t1", f"ep-{seq}")
    store = st.ZoneConfigStore()
    entry = store.get("t1", ZoneId.EPISODIC)
    assert entry.f_cap == 100 and entry.f_cap_configured is False
    import dataclasses

    store.put("t1", dataclasses.replace(entry, f_cap=77))
    ctx.zone_config_store = store
    runtime = ShapeARotationRuntime(ctx)
    config_resolution = runtime.f_cap_resolution("t1")
    assert config_resolution == {"f_cap": 77, "source": "config"}
    explicit_runtime = ShapeARotationRuntime(ctx, f_cap=42)
    assert explicit_runtime.f_cap_resolution("t1") == {"f_cap": 42, "source": "explicit"}


def test_runtime_f_cap_threshold_is_env_configurable(monkeypatch) -> None:
    """DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE=1 lets a tiny read sample drive f_cap."""
    from dashanan.api.composition import build_app_context

    monkeypatch.setenv("DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE", "1")
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=bytes(range(32)),
        postgres_pool=None,
    )
    ctx.shape_a_episodic.append(_episode(0))
    ctx.shape_a_episodic.record_access("t1", "ep-0")
    ctx.shape_a_episodic.record_access("t1", "ep-0")
    resolution = ctx.episodic_rotation_runtime.f_cap_resolution("t1")
    assert resolution["source"] == "telemetry"
    assert resolution["telemetry_sample"] == 1
    assert resolution["f_cap"] == 3
