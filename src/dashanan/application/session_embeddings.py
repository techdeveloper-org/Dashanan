"""Per-session embedding means for UserAffinity scoring (HLD 12G, OAQ-19).

Each (tenant, session, model) keeps the running mean of the query embeddings
that session has assembled with. UserAffinity for a session is the raw cosine
between its current query embedding and the mean of the OTHER sessions' means;
the scoring layer normalizes that cosine with the adapter calibration.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dashanan.domain.vector_entry import cosine_similarity


class SessionEmbeddingStore:
    """Running session-embedding means, optionally persisted in SQLite."""

    def __init__(self, path: str | Path | None = None) -> None:
        """Create the store; with ``path`` it persists to that SQLite file."""
        self._lock = threading.Lock()
        self._mem: dict[tuple[str, str, str], tuple[list[float], int]] = {}
        self._conn: sqlite3.Connection | None = None
        if path is not None:
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS session_embeddings ("
                "tenant_id TEXT NOT NULL, session_id TEXT NOT NULL, model_id TEXT NOT NULL, "
                "vector_sum TEXT NOT NULL, sample_count INTEGER NOT NULL, "
                "PRIMARY KEY (tenant_id, session_id, model_id))"
            )
            self._conn.commit()
            for tenant, session, model, raw, count in self._conn.execute(
                "SELECT tenant_id, session_id, model_id, vector_sum, sample_count "
                "FROM session_embeddings"
            ):
                self._mem[(tenant, session, model)] = ([float(v) for v in json.loads(raw)], int(count))

    def record(
        self, tenant_id: str, session_id: str, model_id: str, vector: Sequence[float]
    ) -> tuple[float, ...]:
        """Fold one query embedding into the session's running mean."""
        values = [float(v) for v in vector]
        key = (tenant_id, session_id, model_id)
        with self._lock:
            existing = self._mem.get(key)
            if existing is None:
                total, count = values, 1
            else:
                prior_sum, prior_count = existing
                if len(prior_sum) != len(values):
                    total, count = values, 1
                else:
                    total = [a + b for a, b in zip(prior_sum, values, strict=True)]
                    count = prior_count + 1
            self._mem[key] = (total, count)
            if self._conn is not None:
                self._conn.execute(
                    "INSERT OR REPLACE INTO session_embeddings"
                    "(tenant_id, session_id, model_id, vector_sum, sample_count) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (tenant_id, session_id, model_id, json.dumps(total), count),
                )
                self._conn.commit()
            return tuple(value / count for value in total)

    def mean_for(
        self, tenant_id: str, session_id: str, model_id: str
    ) -> tuple[float, ...] | None:
        """Return one session's mean embedding, or None."""
        with self._lock:
            entry = self._mem.get((tenant_id, session_id, model_id))
            if entry is None or entry[1] <= 0:
                return None
            total, count = entry
            return tuple(value / count for value in total)

    def user_affinity_cosine(
        self, tenant_id: str, session_id: str, model_id: str, current_vector: Sequence[float]
    ) -> float | None:
        """Cosine between the current query and the mean of the OTHER sessions' means."""
        current = tuple(float(v) for v in current_vector)
        with self._lock:
            others: list[tuple[float, ...]] = []
            for (tenant, session, model), (total, count) in self._mem.items():
                if tenant != tenant_id or model != model_id or session == session_id:
                    continue
                if count > 0 and len(total) == len(current):
                    others.append(tuple(value / count for value in total))
        if not others:
            return None
        dimension = len(others[0])
        mean_other = tuple(
            sum(vector[index] for vector in others) / len(others)
            for index in range(dimension)
        )
        return cosine_similarity(current, mean_other)

    def stats(self) -> dict[str, Any]:
        """Return a small diagnostic summary."""
        with self._lock:
            return {"sessions": len(self._mem)}
