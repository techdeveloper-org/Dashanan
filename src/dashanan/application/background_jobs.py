"""Small daemon-thread runner for asynchronous admin jobs (Zone 6 reindex)."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class BackgroundJobRunner:
    """FIFO daemon worker executing submitted callables off the request thread."""

    def __init__(self, *, max_pending: int = 128, name: str = "dashanan-admin-jobs") -> None:
        """Configure queue bounds and daemon thread name."""
        if max_pending <= 0:
            raise ValueError("max_pending must be positive")
        self._queue: queue.Queue[tuple[str, Callable[[], Any] | None]] = queue.Queue(
            maxsize=max_pending
        )
        self._name = name
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def submit(self, job_id: str, fn: Callable[[], Any]) -> None:
        """Queue one job, starting the daemon worker on first use."""
        with self._lock:
            if self._stopped:
                raise RuntimeError("job runner is stopped")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name=self._name, daemon=True
                )
                self._thread.start()
        self._queue.put_nowait((job_id, fn))

    def _run(self) -> None:
        while True:
            job_id, fn = self._queue.get()
            try:
                if fn is None:
                    return
                fn()
            except Exception:
                logger.exception("background admin job failed", extra={"job_id": job_id})
            finally:
                self._queue.task_done()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Stop accepting new jobs and signal the daemon thread to exit."""
        with self._lock:
            self._stopped = True
            thread = self._thread
        if thread is None:
            return
        self._queue.put(("__shutdown__", None))
        thread.join(timeout=timeout)
