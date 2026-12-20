"""Tests for the in-process LifecycleWorker scheduler (Phase 4)."""

from __future__ import annotations

import threading
import time

import pytest

from dashanan.application.lifecycle_worker import JobOutcome, LifecycleWorker


def test_worker_rejects_non_positive_interval() -> None:
    """interval_seconds must be positive."""
    with pytest.raises(ValueError):
        LifecycleWorker({}, interval_seconds=0)
    with pytest.raises(ValueError):
        LifecycleWorker({}, interval_seconds=-1)


def test_run_once_executes_every_job_in_registration_order() -> None:
    """run_once runs every registered job and reports outcomes in order."""
    calls: list[str] = []
    worker = LifecycleWorker(
        {
            "first": lambda: (calls.append("first") or {"n": 1}),
            "second": lambda: (calls.append("second") or {"n": 2}),
        }
    )
    outcomes = worker.run_once()
    assert calls == ["first", "second"]
    assert [o.name for o in outcomes] == ["first", "second"]
    assert all(o.ok for o in outcomes)
    assert outcomes[1].summary == {"n": 2}


def test_run_once_isolates_a_failing_job_from_the_rest() -> None:
    """One raising job yields ok=False and the remaining jobs still run."""

    def boom() -> dict:
        raise RuntimeError("kaboom")

    worker = LifecycleWorker({"boom": boom, "fine": lambda: {"ok": 1}})
    outcomes = worker.run_once()
    by_name = {o.name: o for o in outcomes}
    assert by_name["boom"].ok is False
    assert "kaboom" in by_name["boom"].summary["error"]
    assert by_name["fine"].ok is True
    assert by_name["fine"].summary == {"ok": 1}


def test_run_once_treats_none_summary_as_empty_dict() -> None:
    """A job returning None still produces a valid outcome."""
    worker = LifecycleWorker({"j": lambda: None})
    outcomes = worker.run_once()
    assert outcomes == [JobOutcome(name="j", ok=True, summary={})]


def test_start_runs_jobs_on_interval_and_stop_terminates_thread() -> None:
    """start spawns a daemon thread that sweeps repeatedly; stop joins it."""
    runs = 0
    lock = threading.Lock()

    def job() -> dict:
        nonlocal runs
        with lock:
            runs += 1
        return {"runs": runs}

    worker = LifecycleWorker({"counter": job}, interval_seconds=0.01)
    assert worker.status()["running"] is False
    worker.start()
    deadline = time.time() + 2.0
    while runs < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert worker.status()["running"] is True
    assert runs >= 2
    assert worker.stop(timeout=2.0) is True
    assert worker.status()["running"] is False
    assert len(worker.last_outcomes) == 1
    assert worker.last_outcomes[0].name == "counter"


def test_stop_before_start_returns_true() -> None:
    """stop on a never-started worker is a safe no-op."""
    worker = LifecycleWorker({"j": lambda: {}})
    assert worker.stop() is True


def test_status_reports_outcome_summaries_after_run() -> None:
    """status exposes the last run timestamp, jobs and outcome summaries."""
    worker = LifecycleWorker({"j": lambda: {"archived": 3}})
    assert worker.status()["last_run_at"] is None
    worker.run_once()
    status = worker.status()
    assert status["jobs"] == ["j"]
    assert status["last_run_at"] is not None
    assert status["last_outcomes"] == [
        {"name": "j", "ok": True, "summary": {"archived": 3}}
    ]
