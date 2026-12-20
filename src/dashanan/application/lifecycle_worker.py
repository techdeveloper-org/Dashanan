"""LifecycleWorker: in-process periodic job runner for Shape A (NFR-005, OAQ-4).

Shape A has no broker and no separate worker containers (HLD Section 2): the
embedded library still needs the automatic lifecycle work that Shape B hands to
its rotation/index/provenance workers. `LifecycleWorker` is that driver: one
daemon thread that runs every registered job on a fixed interval, isolates a
failing job so the rest keep running, and exposes `run_once()` for tests and
deterministic sweeps.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class JobOutcome:
    """Outcome of one job run.

    Attributes:
        name: Registered job name.
        ok: True when the job returned normally.
        summary: Job-returned summary dict, or {"error": str} on failure.
    """

    name: str
    ok: bool
    summary: dict[str, Any] = field(default_factory=dict)


class LifecycleWorker:
    """Runs registered lifecycle jobs in a daemon thread on a fixed interval."""

    def __init__(
        self,
        jobs: Mapping[str, Callable[[], dict[str, Any]]],
        interval_seconds: float = 30.0,
    ) -> None:
        """Create a stopped worker.

        Args:
            jobs: Mapping of job name to zero-argument callable returning a
                summary dict.
            interval_seconds: Wait time between two sweeps; must be positive.

        Raises:
            ValueError: If `interval_seconds` is not positive.
        """
        if interval_seconds <= 0:
            raise ValueError(
                f"interval_seconds must be positive, got {interval_seconds}"
            )
        self._jobs = dict(jobs)
        self._interval = float(interval_seconds)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._last_outcomes: list[JobOutcome] = []
        self._last_run_at: float | None = None

    @property
    def interval_seconds(self) -> float:
        """Configured interval between sweeps."""
        return self._interval

    @property
    def last_outcomes(self) -> list[JobOutcome]:
        """Outcomes of the most recent sweep (empty before the first run)."""
        with self._lock:
            return list(self._last_outcomes)

    def run_once(self) -> list[JobOutcome]:
        """Run every job once under the single-writer run lock."""
        with self._run_lock:
            return self._run_jobs_once()

    def _run_jobs_once(self) -> list[JobOutcome]:
        """Run every job once, isolating failures per job.

        Returns:
            list[JobOutcome]: One outcome per registered job, in registration order.
        """
        outcomes: list[JobOutcome] = []
        for name, job in self._jobs.items():
            try:
                summary = job() or {}
                outcomes.append(JobOutcome(name=name, ok=True, summary=dict(summary)))
            except Exception as exc:
                logger.warning(
                    "lifecycle job failed",
                    extra={"job": name, "reason": str(exc)},
                    exc_info=True,
                )
                outcomes.append(
                    JobOutcome(name=name, ok=False, summary={"error": str(exc)})
                )
        with self._lock:
            self._last_outcomes = list(outcomes)
            self._last_run_at = time.time()
        return outcomes

    def start(self) -> None:
        """Start the daemon thread (idempotent while already running)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="dashanan-lifecycle"
        )
        self._thread.start()
        logger.info(
            "lifecycle worker started",
            extra={"jobs": list(self._jobs), "interval_seconds": self._interval},
        )

    def stop(self, timeout: float | None = 5.0) -> bool:
        """Signal the thread to stop and join it within `timeout`.

        Args:
            timeout: Seconds to wait for the thread; None waits forever.

        Returns:
            bool: True when the thread has stopped.
        """
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        alive = thread.is_alive()
        if alive:
            logger.warning("lifecycle worker did not stop in time")
        return not alive

    def status(self) -> dict[str, Any]:
        """Return a small status dict for /healthz-style reporting."""
        with self._lock:
            last_run_at = self._last_run_at
            outcomes = [
                {"name": o.name, "ok": o.ok, "summary": o.summary}
                for o in self._last_outcomes
            ]
        return {
            "running": bool(self._thread is not None and self._thread.is_alive()),
            "interval_seconds": self._interval,
            "jobs": list(self._jobs),
            "last_run_at": last_run_at,
            "last_outcomes": outcomes,
        }

    def _loop(self) -> None:
        """Thread body: sweep, then wait for the interval or the stop signal."""
        while not self._stop_event.is_set():
            self.run_once()
            self._stop_event.wait(self._interval)
