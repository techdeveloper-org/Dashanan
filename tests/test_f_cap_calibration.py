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
