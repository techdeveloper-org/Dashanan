"""Provenance write-ahead outbox relay (HLD ADR-010, OAQ-8).

Writes enqueue their `ProvenanceRecord` in the outbox and immediately attempt
a drain into Zone 7, so the normal path stays synchronous. When the sink is
unavailable the record stays pending and the lifecycle relay job retries it,
which is the transactional-outbox guarantee ADR-010 requires.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)


class ProvenanceOutboxRelay:
    """Bounded pending queue in front of a Zone 7 provenance sink."""

    def __init__(self, sink: Any, max_pending: int = 10_000) -> None:
        """Create a relay around a sink exposing ``append(record)``.

        Args:
            sink: Provenance repository receiving records.
            max_pending: Cap on queued-but-undelivered records; must be positive.

        Raises:
            ValueError: If ``max_pending`` is not positive.
        """
        if max_pending <= 0:
            raise ValueError(f"max_pending must be positive, got {max_pending}")
        self._sink = sink
        self._max_pending = max_pending
        self._pending: list[Any] = []
        self._lock = threading.Lock()
        # Serialises drains: without it two concurrent `submit()` calls could both
        # observe the same `_pending[0]`, append it twice (duplicate provenance_id)
        # and pop two records for one delivery.
        self._drain_lock = threading.Lock()

    def pending_count(self) -> int:
        """Return how many records wait for delivery."""
        with self._lock:
            return len(self._pending)

    def submit(self, record: Any) -> int:
        """Enqueue one record and attempt an immediate drain.

        Args:
            record: The ProvenanceRecord to deliver.

        Returns:
            int: Records still pending after the drain attempt.

        Raises:
            OverflowError: If the pending queue is at capacity.
        """
        with self._lock:
            if len(self._pending) >= self._max_pending:
                raise OverflowError(
                    f"provenance outbox full ({self._max_pending} pending records)"
                )
            self._pending.append(record)
        self.drain_once()
        return self.pending_count()

    def drain_once(self, batch_size: int = 100) -> dict[str, int]:
        """Deliver up to ``batch_size`` pending records to the sink.

        Args:
            batch_size: Maximum records attempted in this call.

        Returns:
            dict[str, int]: ``relayed`` count and ``remaining`` pending count.
        """
        relayed = 0
        with self._drain_lock:
            for _ in range(batch_size):
                with self._lock:
                    if not self._pending:
                        break
                    # pop before appending: the record is owned by this drainer, so no
                    # other thread can deliver it a second time
                    record = self._pending.pop(0)
                try:
                    self._sink.append(record)
                except Exception as exc:  # noqa: BLE001 -- keep pending for the relay job
                    with self._lock:
                        self._pending.insert(0, record)
                    logger.warning("provenance outbox relay failed; record stays pending: %s", exc)
                    break
                relayed += 1
        return {"relayed": relayed, "remaining": self.pending_count()}
