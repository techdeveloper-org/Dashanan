"""SQLite-backed Shape A adapters: durable standalone persistence (WAL mode).

These subclasses extend the in-memory Shape A repositories with write-through
persistence to one SQLite file (`DASHANAN_SHAPE_A_DB`), so a restart reloads
episodes, semantic edges/facts, provenance records and Zone 8 manifest rows.
Schema migrations are idempotent (`CREATE TABLE IF NOT EXISTS` plus a
`schema_migrations` version row). All reads stay inherited from the in-memory
implementations, giving port-contract parity by construction.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.ports import Clock
from dashanan.domain.provenance_record import (
    ConflictStatus,
    ProvenanceRecord,
    ProvenanceUpdateEntry,
    SourceType,
)
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge, SemanticState
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_shape_a_repositories import (
    InMemoryEpisodicRepository,
    InMemoryManifestRepository,
    InMemoryProvenanceRepository,
    InMemorySemanticRepository,
)

_TYPE_REGISTRY: dict[str, Any] = {
    cls.__name__: cls
    for cls in (
        Episode,
        EpisodeState,
        SemanticEdge,
        SemanticState,
        GeneralFact,
        ProvenanceRecord,
        ProvenanceUpdateEntry,
        SourceType,
        ConflictStatus,
        ManifestEntry,
        ByteRange,
        ZoneId,
    )
}


def encode_value(value: Any) -> Any:
    """Encode a domain value to JSON-safe tagged structures."""
    if isinstance(value, Enum):
        return {"__enum__": type(value).__name__, "value": value.value}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return {"__dt__": value.isoformat()}
    if is_dataclass(value) and not isinstance(value, type):
        return {
            "__type__": type(value).__name__,
            "fields": {f.name: encode_value(getattr(value, f.name)) for f in fields(value)},
        }
    if isinstance(value, tuple):
        return {"__tuple__": [encode_value(item) for item in value]}
    if isinstance(value, Mapping):
        return {"__map__": [[encode_value(k), encode_value(v)] for k, v in value.items()]}
    if isinstance(value, list):
        return [encode_value(item) for item in value]
    raise TypeError(f"unsupported value for SQLite encoding: {type(value).__name__}")


def decode_value(value: Any) -> Any:
    """Decode tagged JSON structures back into domain values."""
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "__enum__" in value:
        return _TYPE_REGISTRY[value["__enum__"]](value["value"])
    if "__dt__" in value:
        return datetime.fromisoformat(value["__dt__"])
    if "__tuple__" in value:
        return tuple(decode_value(item) for item in value["__tuple__"])
    if "__map__" in value:
        return {decode_value(k): decode_value(v) for k, v in value["__map__"]}
    if "__type__" in value:
        cls = _TYPE_REGISTRY[value["__type__"]]
        return cls(**{name: decode_value(raw) for name, raw in value["fields"].items()})
    return value


class _SqliteDatabase:
    """One SQLite connection with WAL mode, idempotent schema and a write lock."""

    def __init__(self, path: str | Path) -> None:
        """Open the database file and apply migrations."""
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._migrate()

    def _migrate(self) -> None:
        """Create tables and record migration version 1 (idempotent)."""
        with self._lock, self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS episodes ("
                "tenant_id TEXT NOT NULL, session_id TEXT NOT NULL, seq INTEGER NOT NULL, "
                "episode_id TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, session_id, seq))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS semantic_edges ("
                "tenant_id TEXT NOT NULL, edge_id TEXT NOT NULL, subject_ref TEXT NOT NULL, "
                "data TEXT NOT NULL, PRIMARY KEY (tenant_id, edge_id))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS semantic_facts ("
                "tenant_id TEXT NOT NULL, fact_id TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, fact_id))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS provenance ("
                "provenance_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, "
                "item_id TEXT NOT NULL, data TEXT NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS manifest ("
                "tenant_id TEXT NOT NULL, item_id TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, item_id))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS episode_access ("
                "episode_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, "
                "access_count INTEGER NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS episode_compression ("
                "episode_id TEXT PRIMARY KEY, generation INTEGER NOT NULL)"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)",
                (datetime.now(UTC).isoformat(),),
            )

    def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        """Run one write statement under the connection lock."""
        with self._lock, self._conn:
            self._conn.execute(sql, params)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Run one read query under the connection lock."""
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def close(self) -> None:
        """Close the connection."""
        with self._lock:
            self._conn.close()


class SqliteEpisodicRepository(InMemoryEpisodicRepository):
    """Durable Zone 2 episodic repository (inherited reads, write-through SQLite)."""

    def __init__(self, path: str | Path, clock: Clock) -> None:
        """Open the database and reload existing episodes."""
        InMemoryEpisodicRepository.__init__(self, clock)
        self._db = _SqliteDatabase(path)
        for (raw,) in self._db.query("SELECT data FROM episodes ORDER BY rowid"):
            episode = decode_value(json.loads(raw))
            InMemoryEpisodicRepository.append(self, episode)
        for episode_id, count in self._db.query("SELECT episode_id, access_count FROM episode_access"):
            self._access_counts[episode_id] = int(count)
        for episode_id, generation in self._db.query(
            "SELECT episode_id, generation FROM episode_compression"
        ):
            self._compression_generations[episode_id] = int(generation)

    def append(self, episode: Episode) -> None:
        """Validate/append in memory, then persist the row."""
        InMemoryEpisodicRepository.append(self, episode)
        self._persist(episode)

    def replace_episode(self, episode: Episode) -> None:
        """Replace in memory, then update the stored row."""
        InMemoryEpisodicRepository.replace_episode(self, episode)
        self._persist(episode)

    def delete_by_episode_id(self, tenant_id: str, episode_id: str) -> bool:
        """Delete in memory and from SQLite."""
        removed = InMemoryEpisodicRepository.delete_by_episode_id(self, tenant_id, episode_id)
        if removed:
            self._db.execute(
                "DELETE FROM episodes WHERE tenant_id = ? AND episode_id = ?",
                (tenant_id, episode_id),
            )
            self._db.execute("DELETE FROM episode_access WHERE episode_id = ?", (episode_id,))
            self._db.execute(
                "DELETE FROM episode_compression WHERE episode_id = ?", (episode_id,)
            )
        return removed

    def record_access(self, tenant_id: str, episode_id: str) -> bool:
        """Increment and persist one episode's access count."""
        changed = InMemoryEpisodicRepository.record_access(self, tenant_id, episode_id)
        if changed:
            self._db.execute(
                "INSERT OR REPLACE INTO episode_access(episode_id, tenant_id, access_count) "
                "VALUES (?, ?, ?)",
                (episode_id, tenant_id, self._access_counts.get(episode_id, 2)),
            )
        return changed

    def mark_compressed(
        self, tenant_id: str, episode_id: str
    ) -> tuple[int, int, int] | None:
        """Transition to COMPRESSED in memory (write-through) and persist generation."""
        outcome = InMemoryEpisodicRepository.mark_compressed(self, tenant_id, episode_id)
        if outcome is not None:
            self._db.execute(
                "INSERT OR REPLACE INTO episode_compression(episode_id, generation) VALUES (?, ?)",
                (episode_id, outcome[0]),
            )
        return outcome

    def _persist(self, episode: Episode) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO episodes(tenant_id, session_id, seq, episode_id, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                episode.tenant_id,
                episode.session_id,
                episode.seq,
                episode.episode_id,
                json.dumps(encode_value(episode)),
            ),
        )


class SqliteSemanticRepository(InMemorySemanticRepository):
    """Durable Zone 3 semantic repository backed by SQLite."""

    def __init__(self, path: str | Path) -> None:
        """Open the database and reload edges and facts."""
        InMemorySemanticRepository.__init__(self)
        self._db = _SqliteDatabase(path)
        for (raw,) in self._db.query("SELECT data FROM semantic_edges"):
            InMemorySemanticRepository.insert_edge(self, decode_value(json.loads(raw)))
        for (raw,) in self._db.query("SELECT data FROM semantic_facts"):
            InMemorySemanticRepository.insert_general_fact(self, decode_value(json.loads(raw)))

    def insert_edge(self, edge: SemanticEdge) -> None:
        """Insert in memory then persist."""
        InMemorySemanticRepository.insert_edge(self, edge)
        self._db.execute(
            "INSERT OR REPLACE INTO semantic_edges(tenant_id, edge_id, subject_ref, data) "
            "VALUES (?, ?, ?, ?)",
            (edge.tenant_id, edge.edge_id, edge.subject_ref, json.dumps(encode_value(edge))),
        )

    def insert_general_fact(self, fact: GeneralFact) -> None:
        """Insert in memory then persist."""
        InMemorySemanticRepository.insert_general_fact(self, fact)
        self._db.execute(
            "INSERT OR REPLACE INTO semantic_facts(tenant_id, fact_id, data) VALUES (?, ?, ?)",
            (fact.tenant_id, fact.fact_id, json.dumps(encode_value(fact))),
        )

    def delete_edges_by_subject(self, tenant_id: str, subject_ref: str) -> tuple[str, ...]:
        """Delete in memory then remove the stored rows."""
        deleted = InMemorySemanticRepository.delete_edges_by_subject(self, tenant_id, subject_ref)
        if deleted:
            self._db.execute(
                "DELETE FROM semantic_edges WHERE tenant_id = ? AND subject_ref = ?",
                (tenant_id, subject_ref),
            )
        return deleted


class SqliteProvenanceRepository(InMemoryProvenanceRepository):
    """Durable Zone 7 provenance repository backed by SQLite."""

    def __init__(self, path: str | Path) -> None:
        """Open the database and replay the hash-chained records in order."""
        InMemoryProvenanceRepository.__init__(self)
        self._db = _SqliteDatabase(path)
        for (raw,) in self._db.query("SELECT data FROM provenance ORDER BY rowid"):
            InMemoryProvenanceRepository.append(self, decode_value(json.loads(raw)))

    def append(self, record: ProvenanceRecord) -> None:
        """Append in memory (validating hashes) then persist."""
        InMemoryProvenanceRepository.append(self, record)
        self._db.execute(
            "INSERT OR REPLACE INTO provenance(provenance_id, tenant_id, item_id, data) "
            "VALUES (?, ?, ?, ?)",
            (
                record.provenance_id,
                record.tenant_id,
                record.item_id,
                json.dumps(encode_value(record)),
            ),
        )


class SqliteManifestRepository(InMemoryManifestRepository):
    """Durable Zone 8 manifest repository backed by SQLite."""

    def __init__(self, path: str | Path) -> None:
        """Open the database and reload manifest rows."""
        InMemoryManifestRepository.__init__(self)
        self._db = _SqliteDatabase(path)
        for (raw,) in self._db.query("SELECT data FROM manifest"):
            entry = decode_value(json.loads(raw))
            InMemoryManifestRepository.insert_batch(self, [entry])

    def insert_batch(self, entries: Sequence[ManifestEntry]) -> None:
        """Insert in memory then persist every row."""
        InMemoryManifestRepository.insert_batch(self, entries)
        for entry in entries:
            self._db.execute(
                "INSERT OR REPLACE INTO manifest(tenant_id, item_id, data) VALUES (?, ?, ?)",
                (
                    entry.tenant_id,
                    entry.item_id,
                    json.dumps(encode_value(entry)),
                ),
            )
