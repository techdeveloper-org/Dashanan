"""Shape A (embedded, offline) in-memory adapters for the Postgres-backed zones.

HLD Section 2 promises Shape A with no network dependency for any core zone
operation: Zones 2 (Episodic), 3 (Semantic), 7 (Provenance) and the Zone 8 hot
manifest are backed by embedded storage instead of Postgres. These adapters
implement the exact public method surface of ``SqlEpisodicRepository``,
``SqlSemanticRepository``, ``SqlProvenanceRepository`` and
``SqlManifestRepository`` entirely in-process, so the API host can serve every
zone with no database network dependency (NFR-005) and ``/readyz`` reports the
zones healthy in Shape A.

Semantics pinned to the SQL adapters (port parity):

- Tenant isolation is structural: every map is keyed by ``tenant_id`` first and
  a read for tenant A can never observe tenant B's rows.
- ``InMemoryEpisodicRepository.fetch`` returns ``MemoryItem`` objects whose score
  is ``Episode.decay(as_of)``, ordered ``occurred_at DESC, session_id DESC,
  seq DESC`` and capped at ``query.max_items`` -- identical to the SQL order.
- ``fetch_page`` uses keyset pagination over ``(occurred_at, seq)`` descending
  (no OFFSET) with a one-row over-fetch to compute ``has_more``.
- ``locate`` parses the public ``episode_id`` with ``Episode.parse_episode_id``
  and cross-checks the parsed tenant against the supplied ``tenant_id``.
- Provenance reads are ordered by ``write_timestamp`` ascending
  (``find_by_item_id``) or return the newest record (``find_latest_by_item_id``).
- Duplicate primary keys raise the same typed errors the SQL adapters raise
  (``ZoneRepositoryError`` / ``Zone8StorePortError``).

Durability note (stated, not hidden): these stores live in process memory and
do not survive a restart. A Shape A deployment that needs durability points the
same ports at SQLite; the API host keeps these singletons for one process
lifetime, matching the other in-memory Shape A adapters already in the tree.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from dashanan.application.zone8_consolidation_store import Zone8StorePortError
from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.episodic_query import EpisodicCursor, EpisodicPage
from dashanan.domain.exceptions import ZoneRepositoryError
from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.ports import Clock, ZoneQuery
from dashanan.domain.provenance_record import ProvenanceRecord
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId


class InMemoryEpisodicRepository:
    """Shape A Zone 2 adapter: append-only episodes held in process memory."""

    def __init__(self, clock: Clock) -> None:
        """Bind the adapter to its time source.

        Args:
            clock: Time source used by ``fetch`` when ``query.as_of`` is None.
        """
        self._clock = clock
        self._episodes: dict[tuple[str, str, int], Episode] = {}
        self._by_episode_id: dict[str, Episode] = {}
        self._access_counts: dict[str, int] = {}
        self._compression_generations: dict[str, int] = {}

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Return tenant-wide recency candidates as ``MemoryItem`` objects.

        Args:
            query: Zone query carrying tenant, optional as_of and max_items.

        Returns:
            list[MemoryItem]: Most-recent-first candidates scored by
                ``Episode.decay(as_of)``, capped at ``query.max_items``.

        Raises:
            ValueError: If ``query.tenant_id`` is blank.
            ZoneRepositoryError: If the zone cannot serve the fetch.
        """
        self._require_tenant(query.tenant_id)
        as_of = query.as_of or self._clock.now()
        try:
            episodes = [
                episode
                for episode in self._episodes.values()
                if episode.tenant_id == query.tenant_id
                and episode.occurred_at <= as_of
            ]
            episodes.sort(
                key=lambda e: (e.occurred_at, e.session_id, e.seq), reverse=True
            )
            episodes = episodes[: query.max_items]
            return [
                MemoryItem(
                    item_id=episode.episode_id,
                    source_zone=ZoneId.EPISODIC,
                    payload=episode.payload,
                    token_count=episode.token_count,
                    score=episode.decay(as_of),
                )
                for episode in episodes
            ]
        except Exception as exc:
            raise ZoneRepositoryError(
                zone=ZoneId.EPISODIC.value, reason=str(exc)
            ) from exc

    def fetch_page(
        self,
        tenant_id: str,
        session_id: str,
        page_size: int,
        cursor: EpisodicCursor | None = None,
    ) -> EpisodicPage:
        """Keyset-paginate one session's episodes, most-recent-first.

        Args:
            tenant_id: Tenant whose episodes are read.
            session_id: Session to page through.
            page_size: Maximum episodes in this page.
            cursor: Previous page's ``next_cursor``, or None for the first page.

        Returns:
            EpisodicPage: Page items, next cursor and has_more flag.

        Raises:
            ValueError: If an argument is blank or not positive.
            ZoneRepositoryError: If the zone cannot serve the read.
        """
        self._require_tenant(tenant_id)
        if not session_id.strip():
            raise ValueError("fetch_page requires a non-blank session_id")
        if page_size <= 0:
            raise ValueError(f"fetch_page requires page_size > 0, got {page_size}")

        try:
            episodes = [
                episode
                for episode in self._episodes.values()
                if episode.tenant_id == tenant_id and episode.session_id == session_id
            ]
            if cursor is not None:
                episodes = [
                    episode
                    for episode in episodes
                    if (episode.occurred_at, episode.seq)
                    < (cursor.after_occurred_at, cursor.after_seq)
                ]
            episodes.sort(key=lambda e: (e.occurred_at, e.seq), reverse=True)
            has_more = len(episodes) > page_size
            page_items = episodes[:page_size]
            next_cursor = (
                EpisodicCursor(
                    after_occurred_at=page_items[-1].occurred_at,
                    after_seq=page_items[-1].seq,
                )
                if has_more and page_items
                else None
            )
            return EpisodicPage(
                items=page_items, next_cursor=next_cursor, has_more=has_more
            )
        except Exception as exc:
            raise ZoneRepositoryError(
                zone=ZoneId.EPISODIC.value, reason=str(exc)
            ) from exc

    def locate(self, tenant_id: str, episode_id: str) -> Episode | None:
        """Resolve a public ``episode_id`` to its episode, cross-checking tenant.

        Args:
            tenant_id: Tenant the caller claims ownership under.
            episode_id: Public episode identifier to resolve.

        Returns:
            Optional[Episode]: The stored episode, or None when absent.

        Raises:
            ValueError: If ``tenant_id`` is blank, ``episode_id`` cannot be
                parsed, or the parsed tenant differs from ``tenant_id``.
        """
        self._require_tenant(tenant_id)
        parsed_tenant_id, session_id, seq = Episode.parse_episode_id(episode_id)
        if parsed_tenant_id != tenant_id:
            raise ValueError(
                f"episode_id {episode_id!r} does not belong to tenant "
                f"{tenant_id!r} (parsed tenant {parsed_tenant_id!r})"
            )
        return self._episodes.get((tenant_id, session_id, seq))

    def append(self, episode: Episode) -> None:
        """Append one episode; this adapter exposes no update or delete.

        Args:
            episode: Episode to store.

        Raises:
            ValueError: If ``episode.tenant_id`` is blank.
            ZoneRepositoryError: If the primary key already exists.
        """
        self._require_tenant(episode.tenant_id)
        key = (episode.tenant_id, episode.session_id, episode.seq)
        if key in self._episodes or episode.episode_id in self._by_episode_id:
            raise ZoneRepositoryError(
                zone=ZoneId.EPISODIC.value,
                reason=(
                    "duplicate episode primary key for tenant "
                    f"{episode.tenant_id!r} session {episode.session_id!r} seq {episode.seq}"
                ),
            )
        self._episodes[key] = episode
        self._by_episode_id[episode.episode_id] = episode

    def record_access(self, tenant_id: str, episode_id: str) -> bool:
        """Increment the read-triggered access count for one episode."""
        self._require_tenant(tenant_id)
        episode = self._by_episode_id.get(episode_id)
        if episode is None or episode.tenant_id != tenant_id:
            return False
        self._access_counts[episode_id] = self._access_counts.get(episode_id, 1) + 1
        return True

    def access_count(self, tenant_id: str, episode_id: str) -> int:
        """Return the episode's access count (a write counts as one access)."""
        self._require_tenant(tenant_id)
        episode = self._by_episode_id.get(episode_id)
        if episode is None or episode.tenant_id != tenant_id:
            return 0
        return self._access_counts.get(episode_id, 1)

    def get_episode(self, tenant_id: str, episode_id: str) -> Episode | None:
        """Return one episode by public id, or None when absent or foreign."""
        self._require_tenant(tenant_id)
        episode = self._by_episode_id.get(episode_id)
        if episode is None or episode.tenant_id != tenant_id:
            return None
        return episode

    def compression_generation(self, tenant_id: str, episode_id: str) -> int:
        """Return how many times the episode passed through COMPRESSED."""
        self._require_tenant(tenant_id)
        episode = self.get_episode(tenant_id, episode_id)
        if episode is None:
            return 0
        return int(self._compression_generations.get(episode_id, 0))

    def archive_episode(self, tenant_id: str, episode_id: str) -> bool:
        """Archive an episode that is currently COMPRESSED (AC-012 invariant)."""
        episode = self.get_episode(tenant_id, episode_id)
        if episode is None or episode.state is not EpisodeState.COMPRESSED:
            return False
        self.replace_episode(replace(episode, state=EpisodeState.ARCHIVED))
        return True

    def mark_compressed(
        self, tenant_id: str, episode_id: str
    ) -> tuple[int, int, int] | None:
        """Transition an episode to COMPRESSED and return (generation, before, after)."""
        episode = self.get_episode(tenant_id, episode_id)
        if episode is None:
            return None
        generation = self._compression_generations.get(episode_id, 0) + 1
        self._compression_generations[episode_id] = generation
        self.replace_episode(replace(episode, state=EpisodeState.COMPRESSED))
        return generation, episode.token_count, episode.token_count

    def update_score_terms(
        self, tenant_id: str, episode_id: str, terms: Mapping[str, float]
    ) -> bool:
        """Merge computed score terms (e.g. TaskRelevance) into an episode."""
        episode = self.get_episode(tenant_id, episode_id)
        if episode is None:
            return False
        merged = dict(episode.score_terms)
        merged.update({str(key): float(value) for key, value in terms.items()})
        self.replace_episode(replace(episode, score_terms=merged))
        return True

    def access_count_sample(self, tenant_id: str) -> list[int]:
        """Return one observed access count per episode of the tenant."""
        self._require_tenant(tenant_id)
        return [
            int(self._access_counts.get(episode.episode_id, 1))
            for episode in self.all_episodes(tenant_id)
        ]

    def list_items(self, tenant_id: str) -> list[MemoryItem]:
        """List every episode of the tenant as MemoryItems (for admin listing)."""
        self._require_tenant(tenant_id)
        now = self._clock.now()
        return [
            MemoryItem(
                item_id=episode.episode_id,
                source_zone=ZoneId.EPISODIC,
                payload=episode.payload,
                token_count=episode.token_count,
                score=episode.decay(now),
            )
            for episode in self.all_episodes(tenant_id)
        ]

    def tenants(self) -> frozenset[str]:
        """Return every tenant id currently holding at least one episode."""
        return frozenset(episode.tenant_id for episode in self._episodes.values())

    def all_episodes(self, tenant_id: str) -> list[Episode]:
        """Return every episode for one tenant, oldest first.

        Args:
            tenant_id: Tenant whose episodes are listed.

        Returns:
            list[Episode]: Episodes ordered by ``(occurred_at, seq)`` ascending.

        Raises:
            ValueError: If ``tenant_id`` is blank.
        """
        self._require_tenant(tenant_id)
        episodes = [
            episode
            for episode in self._episodes.values()
            if episode.tenant_id == tenant_id
        ]
        episodes.sort(key=lambda e: (e.occurred_at, e.session_id, e.seq))
        return episodes

    def delete_by_episode_id(self, tenant_id: str, episode_id: str) -> bool:
        """Delete one episode by its public id, tenant-checked."""
        self._require_tenant(tenant_id)
        episode = self._by_episode_id.get(episode_id)
        if episode is None or episode.tenant_id != tenant_id:
            return False
        self._by_episode_id.pop(episode_id, None)
        self._access_counts.pop(episode_id, None)
        self._compression_generations.pop(episode_id, None)
        self._episodes.pop((episode.tenant_id, episode.session_id, episode.seq), None)
        return True

    def replace_episode(self, episode: Episode) -> None:
        """Replace an existing episode in place (rotation state transitions).

        Args:
            episode: New version of an existing episode; the primary key must
                already be present.

        Raises:
            ValueError: If ``episode.tenant_id`` is blank.
            ZoneRepositoryError: If no episode with that key exists.
        """
        self._require_tenant(episode.tenant_id)
        key = (episode.tenant_id, episode.session_id, episode.seq)
        if key not in self._episodes:
            raise ZoneRepositoryError(
                zone=ZoneId.EPISODIC.value,
                reason=(
                    "replace_episode requires an existing episode for tenant "
                    f"{episode.tenant_id!r} session {episode.session_id!r} seq {episode.seq}"
                ),
            )
        self._episodes[key] = episode
        self._by_episode_id[episode.episode_id] = episode

    def _require_tenant(self, tenant_id: str) -> None:
        """Enforce a non-blank tenant id on every call."""
        if not tenant_id.strip():
            raise ValueError("tenant_id is required for every Episodic zone query")


class InMemorySemanticRepository:
    """Shape A Zone 3 adapter: semantic edges and general facts in memory."""

    def __init__(self) -> None:
        """Create an empty semantic store."""
        self._edges: dict[tuple[str, str], SemanticEdge] = {}
        self._facts: dict[tuple[str, str], GeneralFact] = {}

    def find_edges_by_subject(
        self, tenant_id: str, subject_ref: str
    ) -> list[SemanticEdge]:
        """Return tenant's edges for one subject, ordered by edge_id ascending.

        Args:
            tenant_id: Owning tenant.
            subject_ref: Subject reference to match.

        Returns:
            list[SemanticEdge]: Matching edges.

        Raises:
            ValueError: If ``tenant_id`` or ``subject_ref`` is blank.
        """
        self._require_tenant(tenant_id)
        if not subject_ref.strip():
            raise ValueError(
                "find_edges_by_subject requires a non-blank subject_ref"
            )
        rows = [
            edge
            for (edge_tenant, _edge_id), edge in self._edges.items()
            if edge_tenant == tenant_id and edge.subject_ref == subject_ref
        ]
        rows.sort(key=lambda edge: edge.edge_id)
        return rows

    def find_edges_by_object(
        self, tenant_id: str, object_ref: str
    ) -> list[SemanticEdge]:
        """Return tenant's edges for one object, ordered by edge_id ascending.

        Args:
            tenant_id: Owning tenant.
            object_ref: Object reference to match.

        Returns:
            list[SemanticEdge]: Matching edges.

        Raises:
            ValueError: If ``tenant_id`` or ``object_ref`` is blank.
        """
        self._require_tenant(tenant_id)
        if not object_ref.strip():
            raise ValueError("find_edges_by_object requires a non-blank object_ref")
        rows = [
            edge
            for (edge_tenant, _edge_id), edge in self._edges.items()
            if edge_tenant == tenant_id and edge.object_ref == object_ref
        ]
        rows.sort(key=lambda edge: edge.edge_id)
        return rows

    def get_general_fact(self, tenant_id: str, fact_id: str) -> GeneralFact | None:
        """Return the general fact with this id, or `None` (Zone 6 projection read-back, R-5)."""
        return self.find_fact_by_id(tenant_id, fact_id)

    def find_fact_by_id(self, tenant_id: str, fact_id: str) -> GeneralFact | None:
        """Return one general fact by primary key, or None when absent.

        Args:
            tenant_id: Owning tenant.
            fact_id: Fact identifier.

        Returns:
            Optional[GeneralFact]: The fact, or None.

        Raises:
            ValueError: If ``tenant_id`` or ``fact_id`` is blank.
        """
        self._require_tenant(tenant_id)
        if not fact_id.strip():
            raise ValueError("find_fact_by_id requires a non-blank fact_id")
        return self._facts.get((tenant_id, fact_id))

    def delete_edges_by_subject(
        self, tenant_id: str, subject_ref: str
    ) -> tuple[str, ...]:
        """Delete every edge for one subject and return the deleted edge ids.

        Args:
            tenant_id: Owning tenant.
            subject_ref: Subject whose edges are deleted.

        Returns:
            tuple[str, ...]: Sorted identifiers of the deleted edges.

        Raises:
            ValueError: If ``tenant_id`` or ``subject_ref`` is blank.
        """
        self._require_tenant(tenant_id)
        if not subject_ref.strip():
            raise ValueError(
                "delete_edges_by_subject requires a non-blank subject_ref"
            )
        doomed = [
            key
            for key, edge in self._edges.items()
            if key[0] == tenant_id and edge.subject_ref == subject_ref
        ]
        deleted = sorted(self._edges[key].edge_id for key in doomed)
        for key in doomed:
            del self._edges[key]
        return tuple(deleted)

    def delete_facts_by_subject_scope(
        self, tenant_id: str, subject_scope: str
    ) -> tuple[str, ...]:
        """Delete every general fact whose subject_scope matches, returning fact ids."""
        self._require_tenant(tenant_id)
        if not subject_scope.strip():
            raise ValueError("delete_facts_by_subject_scope requires a non-blank subject_scope")
        doomed = [
            key
            for key, fact in self._facts.items()
            if key[0] == tenant_id and fact.subject_scope == subject_scope
        ]
        deleted = sorted(self._facts[key].fact_id for key in doomed)
        for key in doomed:
            del self._facts[key]
        return tuple(deleted)

    def update_score_terms(
        self, tenant_id: str, fact_id: str, terms: Mapping[str, float]
    ) -> bool:
        """Merge computed score terms into one general fact."""
        self._require_tenant(tenant_id)
        key = (tenant_id, fact_id)
        fact = self._facts.get(key)
        if fact is None:
            return False
        merged = dict(fact.score_terms)
        merged.update({str(name): float(value) for name, value in terms.items()})
        self._facts[key] = replace(fact, score_terms=merged)
        return True

    def get_edge(self, tenant_id: str, edge_id: str) -> SemanticEdge | None:
        """Return the edge with this id, or `None` (Zone 6 projection read-back, R-5)."""
        return self._edges.get((tenant_id, edge_id))

    def insert_edge(self, edge: SemanticEdge) -> None:
        """Insert one semantic edge.

        Args:
            edge: Edge to store.

        Raises:
            ValueError: If ``edge.tenant_id`` is blank.
            ZoneRepositoryError: If the primary key already exists.
        """
        self._require_tenant(edge.tenant_id)
        key = (edge.tenant_id, edge.edge_id)
        if key in self._edges:
            raise ZoneRepositoryError(
                zone=ZoneId.SEMANTIC.value,
                reason=f"duplicate semantic edge id {edge.edge_id!r}",
            )
        self._edges[key] = edge

    def insert_general_fact(self, fact: GeneralFact) -> None:
        """Insert one general fact.

        Args:
            fact: Fact to store.

        Raises:
            ValueError: If ``fact.tenant_id`` is blank.
            ZoneRepositoryError: If the primary key already exists.
        """
        self._require_tenant(fact.tenant_id)
        key = (fact.tenant_id, fact.fact_id)
        if key in self._facts:
            raise ZoneRepositoryError(
                zone=ZoneId.SEMANTIC.value,
                reason=f"duplicate general fact id {fact.fact_id!r}",
            )
        self._facts[key] = fact

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Serve the ZoneRepository read contract for Zone 3.

        Returns one MemoryItem per semantic edge and general fact of the
        tenant, each payload carrying the human-readable fact text. When
        ``query.task`` is supplied, only items whose payload shares at least
        one lowercase task token are returned (a deterministic lexical filter,
        not a ranking); with no task every item is a candidate. Ordering is
        item_id ascending so results are stable across calls.

        Args:
            query: Per-zone query from the Orchestrator.

        Returns:
            list[MemoryItem]: Up to ``query.max_items`` candidates.

        Raises:
            ValueError: If ``query.tenant_id`` is blank.
        """
        self._require_tenant(query.tenant_id)
        tokens = _task_tokens(query.task)
        candidates: list[MemoryItem] = []
        for (tenant, _edge_id), edge in self._edges.items():
            if tenant != query.tenant_id:
                continue
            payload = f"{edge.subject_ref} {edge.predicate} {edge.object_ref}"
            candidates.append(
                MemoryItem(
                    item_id=edge.edge_id,
                    source_zone=ZoneId.SEMANTIC,
                    payload=payload,
                    token_count=max(1, len(payload.split())),
                )
            )
        for (tenant, _fact_id), fact in self._facts.items():
            if tenant != query.tenant_id:
                continue
            candidates.append(
                MemoryItem(
                    item_id=fact.fact_id,
                    source_zone=ZoneId.SEMANTIC,
                    payload=fact.statement,
                    token_count=max(1, len(fact.statement.split())),
                )
            )
        if tokens:
            candidates = [
                item for item in candidates if tokens & set(item.payload.lower().split())
            ]
        candidates.sort(key=lambda item: item.item_id)
        return candidates[: query.max_items]

    def _require_tenant(self, tenant_id: str) -> None:
        """Enforce a non-blank tenant id on every call."""
        if not tenant_id.strip():
            raise ValueError("tenant_id is required for every Semantic zone query")

    def tenants(self) -> frozenset[str]:
        """Return every tenant id with a semantic edge or general fact."""
        tenants = {tenant for tenant, _edge in self._edges}
        tenants.update(tenant for tenant, _fact in self._facts)
        return frozenset(tenants)

class InMemoryProvenanceRepository:
    """Shape A Zone 7 adapter: append-only provenance chain held in memory."""

    def __init__(self) -> None:
        """Create an empty provenance store."""
        self._records: list[ProvenanceRecord] = []
        self._provenance_ids: set[str] = set()
        self._record_hashes: set[str] = set()

    def find_by_item_id(
        self, tenant_id: str, item_id: str
    ) -> list[ProvenanceRecord]:
        """Return one fact's lineage, oldest first (AC-007).

        Args:
            tenant_id: Owning tenant.
            item_id: Fact whose lineage is requested.

        Returns:
            list[ProvenanceRecord]: Records ordered by write_timestamp ascending.

        Raises:
            ValueError: If ``tenant_id`` or ``item_id`` is blank.
        """
        self._require_tenant(tenant_id)
        if not item_id.strip():
            raise ValueError("find_by_item_id requires a non-blank item_id")
        rows = [
            record
            for record in self._records
            if record.tenant_id == tenant_id and record.item_id == item_id
        ]
        rows.sort(key=lambda record: record.write_timestamp)
        return rows

    def find_latest_by_item_id(
        self, tenant_id: str, item_id: str
    ) -> ProvenanceRecord | None:
        """Return the most recently written record for one fact, or None.

        Args:
            tenant_id: Owning tenant.
            item_id: Fact whose latest record is requested.

        Returns:
            Optional[ProvenanceRecord]: Newest record or None.

        Raises:
            ValueError: If ``tenant_id`` or ``item_id`` is blank.
        """
        records = self.find_by_item_id(tenant_id, item_id)
        return records[-1] if records else None

    def append(self, record: ProvenanceRecord) -> None:
        """Append one provenance record, rejecting duplicate ids or hashes.

        Args:
            record: Already-hashed provenance record to persist.

        Raises:
            ValueError: If ``record.tenant_id`` is blank.
            ZoneRepositoryError: On a duplicate provenance id or record hash.
        """
        self._require_tenant(record.tenant_id)
        if record.provenance_id in self._provenance_ids:
            raise ZoneRepositoryError(
                zone=ZoneId.PROVENANCE.value,
                reason=f"duplicate provenance_id {record.provenance_id!r}",
            )
        if record.record_hash in self._record_hashes:
            raise ZoneRepositoryError(
                zone=ZoneId.PROVENANCE.value,
                reason=f"duplicate record_hash {record.record_hash!r}",
            )
        self._records.append(record)
        self._provenance_ids.add(record.provenance_id)
        self._record_hashes.add(record.record_hash)

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Serve the ZoneRepository read contract for Zone 7.

        One MemoryItem per item_id with a provenance record for the tenant,
        carrying a compact provenance summary as payload (source_type,
        confidence, conflict_status). Ordering is item_id ascending.

        Args:
            query: Per-zone query from the Orchestrator.

        Returns:
            list[MemoryItem]: Up to ``query.max_items`` candidates.

        Raises:
            ValueError: If ``query.tenant_id`` is blank.
        """
        self._require_tenant(query.tenant_id)
        latest: dict[str, ProvenanceRecord] = {}
        for record in self._records:
            if record.tenant_id != query.tenant_id:
                continue
            current = latest.get(record.item_id)
            if current is None or record.write_timestamp >= current.write_timestamp:
                latest[record.item_id] = record
        items: list[MemoryItem] = []
        for item_id in sorted(latest):
            record = latest[item_id]
            payload = (
                f"provenance item={item_id} source_type={record.source_type.value} "
                f"confidence={record.confidence:.3f} conflict_status={record.conflict_status.value}"
            )
            items.append(
                MemoryItem(
                    item_id=item_id,
                    source_zone=ZoneId.PROVENANCE,
                    payload=payload,
                    token_count=max(1, len(payload.split())),
                )
            )
        return items[: query.max_items]

    def _require_tenant(self, tenant_id: str) -> None:
        """Enforce a non-blank tenant id on every call."""
        if not tenant_id.strip():
            raise ValueError("tenant_id is required for every Provenance zone query")


class InMemoryManifestRepository:
    """Shape A Zone 8 hot-manifest adapter: one dict row per (tenant, item)."""

    def __init__(self) -> None:
        """Create an empty manifest store."""
        self._rows: dict[tuple[str, str], ManifestEntry] = {}

    def find_by_item_id(self, tenant_id: str, item_id: str) -> ManifestEntry | None:
        """Resolve one archived item to its manifest row.

        Args:
            tenant_id: Owning tenant.
            item_id: Archived item identifier.

        Returns:
            Optional[ManifestEntry]: The manifest row, or None.

        Raises:
            ValueError: If ``tenant_id`` or ``item_id`` is blank.
        """
        self._require_tenant(tenant_id)
        if not item_id.strip():
            raise ValueError("find_by_item_id requires a non-blank item_id")
        return self._rows.get((tenant_id, item_id))

    def insert_batch(self, entries: Sequence[ManifestEntry]) -> None:
        """Atomically insert a batch of manifest rows.

        Either every entry is stored or none is -- a duplicate primary key
        rejects the whole batch, mirroring the SQL transaction.

        Args:
            entries: Manifest rows to insert.

        Raises:
            ValueError: If an entry has a blank tenant or item id.
            Zone8StorePortError: If a primary key already exists.
        """
        validated: list[ManifestEntry] = []
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            self._require_tenant(entry.tenant_id)
            if not entry.item_id.strip():
                raise ValueError("insert_batch requires a non-blank item_id")
            key = (entry.tenant_id, entry.item_id)
            if key in self._rows or key in seen:
                raise Zone8StorePortError(
                    f"InMemoryManifestRepository.insert_batch failed: duplicate "
                    f"manifest key for item {entry.item_id!r}"
                )
            seen.add(key)
            validated.append(entry)
        for entry in validated:
            self._rows[(entry.tenant_id, entry.item_id)] = entry

    def delete_by_item_ids(
        self, tenant_id: str, item_ids: Sequence[str]
    ) -> tuple[ManifestEntry, ...]:
        """Delete manifest rows for ``item_ids`` and return the removed entries."""
        self._require_tenant(tenant_id)
        removed: list[ManifestEntry] = []
        for item_id in item_ids:
            entry = self._rows.pop((tenant_id, item_id), None)
            if entry is not None:
                removed.append(entry)
        return tuple(removed)

    def list_by_tenant(self, tenant_id: str) -> list[ManifestEntry]:
        """Return every manifest row of one tenant, item_id ascending.

        Args:
            tenant_id: Owning tenant.

        Returns:
            list[ManifestEntry]: Manifest rows for the tenant.

        Raises:
            ValueError: If ``tenant_id`` is blank.
        """
        self._require_tenant(tenant_id)
        rows = [entry for (tenant, _item_id), entry in self._rows.items() if tenant == tenant_id]
        rows.sort(key=lambda entry: entry.item_id)
        return rows

    def _require_tenant(self, tenant_id: str) -> None:
        """Enforce a non-blank tenant id on every call."""
        if not tenant_id.strip():
            raise ValueError("tenant_id is required for every Zone 8 manifest query")

    def tenants(self) -> frozenset[str]:
        """Return every tenant id present in the manifest."""
        return frozenset(tenant for tenant, _item in self._rows)

def _task_tokens(task: str | None) -> frozenset[str]:
    """Lowercase whitespace tokens of a task string, empty when absent.

    Args:
        task: Optional task string.

    Returns:
        frozenset[str]: Lowercase tokens used for the deterministic lexical filter.
    """
    if not task:
        return frozenset()
    return frozenset(token for token in task.lower().split() if token)


class InMemoryConsolidationZoneRepository:
    """Shape A Zone 8 `ZoneRepository`: archived items read from manifest + object store."""

    def __init__(
        self,
        manifest: InMemoryManifestRepository,
        read_range: Callable[[str, ByteRange], bytes],
    ) -> None:
        """Bind the adapter to its manifest and blob-range reader.

        Args:
            manifest: Shape A manifest repository rows are read from.
            read_range: Callable ``(blob_id, byte_range) -> bytes`` reading a
                stored slice (Zone 8 object store ``get_range``).
        """
        self._manifest = manifest
        self._read_range = read_range

    def fetch(self, query: ZoneQuery) -> list[MemoryItem]:
        """Serve the ZoneRepository read contract for Zone 8.

        Candidates are manifest rows of the tenant whose blob slice decodes
        as text (UTF-8 with replacement for undecodable bytes). With a task
        supplied, only items sharing a task token survive the lexical filter.

        Args:
            query: Per-zone query from the Orchestrator.

        Returns:
            list[MemoryItem]: Up to ``query.max_items`` archived candidates.

        Raises:
            ValueError: If ``query.tenant_id`` is blank.
        """
        if not query.tenant_id.strip():
            raise ValueError("tenant_id is required for every Consolidation zone query")
        tokens = _task_tokens(query.task)
        items: list[MemoryItem] = []
        for entry in self._manifest.list_by_tenant(query.tenant_id):
            if len(items) >= query.max_items:
                break
            raw = self._read_range(entry.blob_id, entry.byte_range)
            payload = raw.decode("utf-8", errors="replace")
            if tokens and not (tokens & set(payload.lower().split())):
                continue
            items.append(
                MemoryItem(
                    item_id=entry.item_id,
                    source_zone=ZoneId.CONSOLIDATION,
                    payload=payload,
                    token_count=max(1, len(payload.split())),
                )
            )
        return items

    def tenants(self) -> frozenset[str]:
        """Return every tenant id present in the backing manifest."""
        lister = getattr(self._manifest, "tenants", None)
        return frozenset(lister()) if callable(lister) else frozenset()

