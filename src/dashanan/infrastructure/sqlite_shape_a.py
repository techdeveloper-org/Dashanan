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
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry
from dashanan.domain.entity_record import EntityAttributeRecord
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.ports import Clock, ZoneQuery
from dashanan.domain.procedure import Procedure, ProcedureState
from dashanan.domain.provenance_record import (
    ConflictStatus,
    ProvenanceRecord,
    ProvenanceUpdateEntry,
    SourceType,
)
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge, SemanticState
from dashanan.domain.vector_entry import VectorQuantization
from dashanan.domain.working_item import WorkingItem
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.entity_memory_repository import EntityMemoryRepository
from dashanan.infrastructure.hybrid_retrieval_index_repository import (
    DEFAULT_CANDIDATE_K,
    HybridRetrievalIndexRepository,
)
from dashanan.infrastructure.in_memory_procedural_memory_repository import (
    InMemoryProceduralMemoryRepository,
)
from dashanan.infrastructure.in_memory_shape_a_repositories import (
    InMemoryEpisodicRepository,
    InMemoryManifestRepository,
    InMemoryProvenanceRepository,
    InMemorySemanticRepository,
)
from dashanan.infrastructure.in_memory_subject_to_item_index import (
    InMemorySubjectToItemIndex,
)
from dashanan.infrastructure.working_memory_lru_repository import (
    WorkingMemoryLRURepository,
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
        WorkingItem,
        Procedure,
        ProcedureState,
        EntityAttributeRecord,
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
                "CREATE TABLE IF NOT EXISTS procedures ("
                "tenant_id TEXT NOT NULL, task_signature_hash TEXT NOT NULL, "
                "data TEXT NOT NULL, PRIMARY KEY (tenant_id, task_signature_hash))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS entity_attributes ("
                "tenant_id TEXT NOT NULL, entity_id TEXT NOT NULL, attribute_name TEXT NOT NULL, "
                "data TEXT NOT NULL, PRIMARY KEY (tenant_id, entity_id, attribute_name))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS entity_aliases ("
                "tenant_id TEXT NOT NULL, entity_id TEXT NOT NULL, alias TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, entity_id, alias))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS subject_items ("
                "tenant_id TEXT NOT NULL, subject_id TEXT NOT NULL, item_id TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, subject_id, item_id))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS working_items ("
                "tenant_id TEXT NOT NULL, session_id TEXT NOT NULL, item_id TEXT NOT NULL, "
                "data TEXT NOT NULL, PRIMARY KEY (tenant_id, session_id, item_id))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS vector_index ("
                "tenant_id TEXT NOT NULL, item_id TEXT NOT NULL, source_zone TEXT NOT NULL, "
                "text TEXT NOT NULL, vector TEXT NOT NULL, model_id TEXT NOT NULL, "
                "updated_at TEXT, PRIMARY KEY (tenant_id, item_id))"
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
                "CREATE INDEX IF NOT EXISTS idx_episodes_tenant_session "
                "ON episodes(tenant_id, session_id, seq)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_episode_id "
                "ON episodes(tenant_id, episode_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_semantic_edges_subject "
                "ON semantic_edges(tenant_id, subject_ref)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_semantic_facts_tenant "
                "ON semantic_facts(tenant_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_tenant_item "
                "ON provenance(tenant_id, item_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_manifest_tenant ON manifest(tenant_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_subject_items_subject "
                "ON subject_items(tenant_id, subject_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_working_tenant_session "
                "ON working_items(tenant_id, session_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episode_access_tenant "
                "ON episode_access(tenant_id)"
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

    def update_score_terms(self, tenant_id: str, fact_id: str, terms: Any) -> bool:
        """Update in memory and persist the fact row."""
        updated = InMemorySemanticRepository.update_score_terms(self, tenant_id, fact_id, terms)
        if updated:
            fact = self._facts.get((tenant_id, fact_id))
            self._db.execute(
                "UPDATE semantic_facts SET data = ? WHERE tenant_id = ? AND fact_id = ?",
                (json.dumps(encode_value(fact)), tenant_id, fact_id),
            )
        return updated

    def delete_facts_by_subject_scope(
        self, tenant_id: str, subject_scope: str
    ) -> tuple[str, ...]:
        """Delete matching facts in memory and in SQLite."""
        deleted = InMemorySemanticRepository.delete_facts_by_subject_scope(
            self, tenant_id, subject_scope
        )
        if deleted:
            placeholders = ",".join("?" for _ in deleted)
            self._db.execute(
                f"DELETE FROM semantic_facts WHERE tenant_id = ? AND fact_id IN ({placeholders})",
                (tenant_id, *deleted),
            )
        return deleted


class SqliteProceduralRepository(InMemoryProceduralMemoryRepository):
    """Durable Zone 4 procedural memory backed by SQLite."""

    def __init__(self, path: str | Path, event_bus: Any, clock: Clock) -> None:
        """Open the database and reload stored procedures."""
        InMemoryProceduralMemoryRepository.__init__(self, event_bus=event_bus, clock=clock)
        self._db = _SqliteDatabase(path)
        for (raw,) in self._db.query("SELECT data FROM procedures"):
            procedure = decode_value(json.loads(raw))
            self._procedures[(procedure.tenant_id, procedure.task_signature_hash)] = procedure

    def _persist(self, procedure: Procedure) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO procedures(tenant_id, task_signature_hash, data) "
            "VALUES (?, ?, ?)",
            (
                procedure.tenant_id,
                procedure.task_signature_hash,
                json.dumps(encode_value(procedure)),
            ),
        )

    def commit(self, procedure: Procedure) -> None:
        """Commit in memory then persist."""
        InMemoryProceduralMemoryRepository.commit(self, procedure)
        self._persist(procedure)

    def update_score_terms(
        self, tenant_id: str, task_signature_hash: str, terms: Any
    ) -> bool:
        """Update in memory then persist."""
        updated = InMemoryProceduralMemoryRepository.update_score_terms(
            self, tenant_id, task_signature_hash, terms
        )
        if updated:
            procedure = self._procedures.get((tenant_id, task_signature_hash))
            if procedure is not None:
                self._persist(procedure)
        return updated

    def delete_by_task_signature_hash(
        self, tenant_id: str, task_signature_hash: str
    ) -> bool:
        """Delete in memory and in SQLite."""
        removed = InMemoryProceduralMemoryRepository.delete_by_task_signature_hash(
            self, tenant_id, task_signature_hash
        )
        if removed:
            self._db.execute(
                "DELETE FROM procedures WHERE tenant_id = ? AND task_signature_hash = ?",
                (tenant_id, task_signature_hash),
            )
        return removed


class SqliteEntityMemoryRepository(EntityMemoryRepository):
    """Durable Zone 5 entity memory (attributes + aliases) backed by SQLite."""

    def __init__(self, path: str | Path, clock: Clock, event_bus: Any) -> None:
        """Open the database and reload attributes/aliases."""
        EntityMemoryRepository.__init__(self, clock=clock, event_bus=event_bus)
        self._db = _SqliteDatabase(path)
        self._loading = True
        for (raw,) in self._db.query("SELECT data FROM entity_attributes"):
            attribute = decode_value(json.loads(raw))
            bucket = self._entity_attributes.setdefault(
                (attribute.tenant_id, attribute.entity_id), {}
            )
            bucket[attribute.attribute_name] = attribute
        for tenant_id, entity_id, alias in self._db.query(
            "SELECT tenant_id, entity_id, alias FROM entity_aliases"
        ):
            EntityMemoryRepository.register_alias(self, tenant_id, entity_id, alias)
        self._loading = False

    def write_attribute(
        self,
        tenant_id: str,
        entity_id: str,
        attribute_name: str,
        value: str,
        provenance_id: str,
        updated_at: Any = None,
    ) -> Any:
        """Write in memory then persist the attribute row."""
        result = EntityMemoryRepository.write_attribute(
            self, tenant_id, entity_id, attribute_name, value, provenance_id, updated_at
        )
        attribute = self._entity_attributes.get((tenant_id, entity_id), {}).get(attribute_name)
        if attribute is not None and not self._loading:
            self._db.execute(
                "INSERT OR REPLACE INTO entity_attributes"
                "(tenant_id, entity_id, attribute_name, data) VALUES (?, ?, ?, ?)",
                (
                    tenant_id,
                    entity_id,
                    attribute_name,
                    json.dumps(encode_value(attribute)),
                ),
            )
        return result

    def register_alias(self, tenant_id: str, entity_id: str, alias: str) -> None:
        """Register in memory then persist the alias row."""
        EntityMemoryRepository.register_alias(self, tenant_id, entity_id, alias)
        if not self._loading:
            self._db.execute(
                "INSERT OR IGNORE INTO entity_aliases(tenant_id, entity_id, alias) VALUES (?, ?, ?)",
                (tenant_id, entity_id, alias),
            )

    def erase_entity(self, tenant_id: str, entity_id: str) -> tuple[str, ...]:
        """Erase in memory then delete attribute and alias rows."""
        removed = EntityMemoryRepository.erase_entity(self, tenant_id, entity_id)
        self._db.execute(
            "DELETE FROM entity_attributes WHERE tenant_id = ? AND entity_id = ?",
            (tenant_id, entity_id),
        )
        self._db.execute(
            "DELETE FROM entity_aliases WHERE tenant_id = ? AND entity_id = ?",
            (tenant_id, entity_id),
        )
        return removed


class SqliteHybridRetrievalIndexRepository(HybridRetrievalIndexRepository):
    """Durable derived Zone 6 cache reloaded on restart; still rebuildable from sources."""

    def __init__(
        self,
        path: str | Path,
        vector_index: Any,
        lexical_index: Any,
        candidate_k: int = DEFAULT_CANDIDATE_K,
    ) -> None:
        """Open the database, compose the hybrid index and reload cached entries."""
        self._db = _SqliteDatabase(path)
        HybridRetrievalIndexRepository.__init__(
            self, vector_index=vector_index, lexical_index=lexical_index, candidate_k=candidate_k
        )
        rows = self._db.query(
            "SELECT tenant_id, item_id, source_zone, text, vector, model_id, updated_at "
            "FROM vector_index ORDER BY rowid"
        )
        from dashanan.domain.vector_entry import decode_zone6_item_id

        for tenant_id, item_id, raw_zone, text, raw_vector, model_id, raw_updated in rows:
            updated_at = datetime.fromisoformat(raw_updated) if raw_updated else None
            HybridRetrievalIndexRepository.index_item(
                self,
                tenant_id=str(tenant_id),
                item_id=decode_zone6_item_id(str(item_id)),
                source_zone=ZoneId(str(raw_zone)),
                text=str(text),
                vector=tuple(float(value) for value in json.loads(raw_vector)),
                model_id=str(model_id),
                updated_at=updated_at,
            )

    def index_item(
        self,
        tenant_id: str,
        item_id: str,
        source_zone: ZoneId,
        text: str,
        vector: tuple[float, ...],
        model_id: str,
        quantization: VectorQuantization = VectorQuantization.FLOAT32,
        updated_at: datetime | None = None,
    ) -> None:
        """Index in memory then persist the derived row for fast restart recovery."""
        HybridRetrievalIndexRepository.index_item(
            self,
            tenant_id=tenant_id,
            item_id=item_id,
            source_zone=source_zone,
            text=text,
            vector=vector,
            model_id=model_id,
            quantization=quantization,
            updated_at=updated_at,
        )
        self._db.execute(
            "INSERT OR REPLACE INTO vector_index"
            "(tenant_id, item_id, source_zone, text, vector, model_id, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id,
                item_id,
                source_zone.value,
                text,
                json.dumps(list(vector)),
                model_id,
                updated_at.isoformat() if updated_at is not None else None,
            ),
        )

    def delete_item(self, tenant_id: str, item_id: str) -> None:
        """Delete from memory and from the SQLite cache."""
        from dashanan.domain.vector_entry import encode_zone6_item_id

        HybridRetrievalIndexRepository.delete_item(self, tenant_id, item_id)
        self._db.execute(
            "DELETE FROM vector_index WHERE tenant_id = ? AND item_id = ?",
            (tenant_id, encode_zone6_item_id(item_id)),
        )


class SqliteSubjectToItemIndex(InMemorySubjectToItemIndex):
    """SQLite-persisted subject -> item index."""



    def __init__(self, path: str | Path) -> None:
        """Load existing mappings."""
        InMemorySubjectToItemIndex.__init__(self)
        self._db = _SqliteDatabase(path)
        for tenant_id, subject_id, item_id in self._db.query(
            "SELECT tenant_id, subject_id, item_id FROM subject_items"
        ):
            InMemorySubjectToItemIndex.add(self, tenant_id, subject_id, item_id)

    def add(self, tenant_id: str, subject_id: str, item_id: str) -> None:
        """Add in memory then persist."""
        InMemorySubjectToItemIndex.add(self, tenant_id, subject_id, item_id)
        self._db.execute(
            "INSERT OR IGNORE INTO subject_items(tenant_id, subject_id, item_id) VALUES (?, ?, ?)",
            (tenant_id, subject_id, item_id),
        )

    def remove(self, tenant_id: str, subject_id: str) -> bool:
        """Remove in memory then delete persisted rows."""
        removed = InMemorySubjectToItemIndex.remove(self, tenant_id, subject_id)
        if removed:
            self._db.execute(
                "DELETE FROM subject_items WHERE tenant_id = ? AND subject_id = ?",
                (tenant_id, subject_id),
            )
        return removed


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



    def delete_by_item_ids(
        self, tenant_id: str, item_ids: Sequence[str]
    ) -> tuple[ManifestEntry, ...]:
        """Delete rows in memory and in SQLite."""
        removed = InMemoryManifestRepository.delete_by_item_ids(self, tenant_id, item_ids)
        for entry in removed:
            self._db.execute(
                "DELETE FROM manifest WHERE tenant_id = ? AND item_id = ?",
                (tenant_id, entry.item_id),
            )
        return removed

class SqliteWorkingMemoryRepository(WorkingMemoryLRURepository):
    """Durable Zone 1 Working Memory backed by the same SQLite file."""

    def __init__(
        self,
        path: str | Path,
        clock: Clock,
        capacity_per_session: int = 200,
        idle_ttl_seconds: float = 1800.0,
    ) -> None:
        """Open the database and reload live items ordered by last access."""
        WorkingMemoryLRURepository.__init__(
            self,
            clock=clock,
            capacity_per_session=capacity_per_session,
            idle_ttl_seconds=idle_ttl_seconds,
        )
        self._db = _SqliteDatabase(path)
        self._loading = True
        rows = self._db.query("SELECT data FROM working_items")
        loaded = [decode_value(json.loads(raw)) for (raw,) in rows]
        loaded.sort(key=lambda item: (item.last_access_at, item.item_id))
        for item in loaded:
            session_items = self._sessions.setdefault(
                (item.tenant_id, item.session_id), OrderedDict()
            )
            session_items[item.item_id] = item
        self._loading = False

    def _flush(self) -> None:
        """Rewrite the working_items table from the in-memory sessions."""
        if self._loading:
            return
        with self._sessions_guard:
            snapshot = [
                item
                for session_items in self._sessions.values()
                for item in session_items.values()
            ]
        self._db.execute("DELETE FROM working_items")
        for item in snapshot:
            self._db.execute(
                "INSERT OR REPLACE INTO working_items(tenant_id, session_id, item_id, data) "
                "VALUES (?, ?, ?, ?)",
                (
                    item.tenant_id,
                    item.session_id,
                    item.item_id,
                    json.dumps(encode_value(item)),
                ),
            )

    def put(
        self,
        tenant_id: str,
        session_id: str,
        item_id: str,
        payload: str,
        token_count: int,
        score_terms: dict[str, float] | None = None,
    ) -> WorkingItem:
        """Write one item (inherited semantics) then flush to SQLite."""
        item = WorkingMemoryLRURepository.put(
            self, tenant_id, session_id, item_id, payload, token_count, score_terms
        )
        self._flush()
        return item

    def get(self, tenant_id: str, session_id: str, item_id: str) -> WorkingItem | None:
        """Read one item (refreshing access recency) and flush the idle sweep."""
        item = WorkingMemoryLRURepository.get(self, tenant_id, session_id, item_id)
        self._flush()
        return item

    def evict_expired(self, tenant_id: str, session_id: str) -> list[str]:
        """Force the idle sweep and persist removals."""
        evicted = WorkingMemoryLRURepository.evict_expired(self, tenant_id, session_id)
        self._flush()
        return evicted

    def delete_item(self, tenant_id: str, item_id: str) -> bool:
        """Delete one item and persist the removal."""
        removed = WorkingMemoryLRURepository.delete_item(self, tenant_id, item_id)
        self._flush()
        return removed

    def session_item_count(self, tenant_id: str, session_id: str) -> int:
        """Count live items after a lazy sweep, persisting any expiry."""
        count = WorkingMemoryLRURepository.session_item_count(self, tenant_id, session_id)
        self._flush()
        return count

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Serve fetch after flushing any lazy expiry sweeps."""
        items = WorkingMemoryLRURepository.fetch(self, query)
        self._flush()
        return items

    def update_score_terms(
        self, tenant_id: str, item_id: str, terms: Any
    ) -> bool:
        """Update in memory then flush to SQLite."""
        updated = WorkingMemoryLRURepository.update_score_terms(self, tenant_id, item_id, terms)
        self._flush()
        return updated

    def items_for_session(
        self, tenant_id: str, session_id: str, *, sweep_expired: bool = True
    ) -> list[WorkingItem]:
        """Snapshot one session's items after flushing any expiry sweep."""
        items = WorkingMemoryLRURepository.items_for_session(
            self, tenant_id, session_id, sweep_expired=sweep_expired
        )
        self._flush()
        return items
