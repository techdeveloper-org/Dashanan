"""Shape A lifecycle jobs: working-memory expiry sweep and episodic backstop.

These jobs are the in-process counterpart of Shape B's rotation worker
(HLD Section 6): they run on a `LifecycleWorker` tick so Shape A is not left
without any automatic lifecycle movement. The episodic backstop implements
the OAQ-4 forced-archive guarantee (capacity cap and/or max age) -- it does
not replace the score-driven rotation sweep, it guarantees liveness when no
score-driven transition fires (HLD ADR-016 ordering: promotion never competes
with eviction).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any, Protocol

from dashanan.application.lifecycle_worker import LifecycleWorker
from dashanan.application.memory_score_engine import MemoryScoreEngine, ScoreInputs
from dashanan.application.residency_gate import embedding_allowed
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.rotation_state import (
    RotationState,
    RotationTransitionError,
    guarded_transition,
)
from dashanan.domain.zone import ZoneId

logger = logging.getLogger(__name__)

class ShapeAContextPort(Protocol):
    """Minimal view of the Shape A application context the jobs rely on."""

    clock: Any
    working_repository: Any
    shape_a_episodic: Any
    shape_a_retrieval_index: Any
    shape_a_provenance_conflict: Any
    event_bus: Any
    embedding_provider: Any


DEFAULT_EPISODIC_CAPACITY_PER_TENANT = 100_000
EPISODIC_HALF_LIFE_SECONDS = 172_800.0
EPISODIC_COMPRESS_THRESHOLD = 0.35
EPISODIC_F_CAP = 100
WORKING_PROMOTE_THRESHOLD = 0.70
EPISODIC_FAST_TRACK_TOKEN_THRESHOLD = 64
EPISODIC_FAST_TRACK_MAX_AGE_SECONDS = 3600.0


def make_evict_expired_working_job(
    context: ShapeAContextPort,
) -> Callable[[], dict[str, Any]]:
    """Build a job sweeping idle-TTL expiry for every known working session.

    Args:
        context: Shape A application context.

    Returns:
        Callable[[], dict[str, Any]]: Job returning session and evicted counts.
    """

    def job() -> dict[str, Any]:
        sessions = context.working_repository.sessions()
        evicted = 0
        for tenant_id, session_id in sessions:
            evicted += len(context.working_repository.evict_expired(tenant_id, session_id))
        return {"sessions": len(sessions), "evicted": evicted}

    return job


def make_episodic_backstop_job(
    context: ShapeAContextPort,
    *,
    capacity_per_tenant: int = DEFAULT_EPISODIC_CAPACITY_PER_TENANT,
    max_age_seconds: float | None = None,
) -> Callable[[], dict[str, Any]]:
    """Build the OAQ-4 episodic forced-archive backstop job.

    For every tenant, episodes beyond ``capacity_per_tenant`` (oldest first)
    and episodes older than ``max_age_seconds`` are moved to
    ``EpisodeState.ARCHIVED`` and removed from the Zone 6 retrieval index.
    Already-archived episodes are skipped, so repeated runs are idempotent.

    Args:
        context: Shape A application context.
        capacity_per_tenant: Maximum active+compressed episodes kept per
            tenant; must be positive.
        max_age_seconds: Optional max age before forced archival; must be
            positive when given.

    Returns:
        Callable[[], dict[str, Any]]: Job returning tenants scanned and
        archived count.
    """
    if capacity_per_tenant <= 0:
        raise ValueError(
            f"capacity_per_tenant must be positive, got {capacity_per_tenant}"
        )
    if max_age_seconds is not None and max_age_seconds <= 0:
        raise ValueError(f"max_age_seconds must be positive, got {max_age_seconds}")

    def job() -> dict[str, Any]:
        episodic = context.shape_a_episodic
        index = context.shape_a_retrieval_index
        archived = 0
        tenants = episodic.tenants()
        for tenant_id in tenants:
            episodes = episodic.all_episodes(tenant_id)
            victims: dict[str, Any] = {}
            if len(episodes) > capacity_per_tenant:
                overflow = len(episodes) - capacity_per_tenant
                for episode in episodes[:overflow]:
                    victims[episode.episode_id] = episode
            if max_age_seconds is not None:
                cutoff = context.clock.now() - timedelta(seconds=max_age_seconds)
                for episode in episodes:
                    if episode.occurred_at < cutoff:
                        victims[episode.episode_id] = episode
            for episode in victims.values():
                if episode.state is EpisodeState.ARCHIVED:
                    continue
                episodic.replace_episode(replace(episode, state=EpisodeState.ARCHIVED))
                archived += 1
                try:
                    index.delete_item(tenant_id, episode.episode_id)
                except Exception as exc:  # noqa: BLE001 -- derived projection
                    logger.warning(
                        "episodic backstop index delete failed",
                        extra={
                            "tenant_id": tenant_id,
                            "episode_id": episode.episode_id,
                            "reason": str(exc),
                        },
                    )
        return {"tenants": len(tenants), "archived": archived}

    return job


def make_episodic_rotation_sweep_job(
    context: ShapeAContextPort,
    *,
    half_life_seconds: float = EPISODIC_HALF_LIFE_SECONDS,
    compress_threshold: float = EPISODIC_COMPRESS_THRESHOLD,
    f_cap: int = EPISODIC_F_CAP,
    access_count: int = 1,
) -> Callable[[], dict[str, Any]]:
    """Build the score-driven ACTIVE -> COMPRESSED episodic rotation sweep.

    For every ACTIVE episode of every tenant, computes the composite
    ``MemoryScore`` with ``MemoryScoreEngine`` (Recency from ``occurred_at``
    against ``half_life_seconds``, Frequency from ``access_count`` and
    ``f_cap``, Importance default 0.5, ProvenanceConfidence read from the
    latest provenance record or 0.5 when absent, UserAffinity/TaskRelevance
    absent because Shape A tracks no cosine calibration yet) and applies the
    locked ``guarded_transition(ACTIVE -> COMPRESSED)`` when the score falls
    below ``compress_threshold``.

    Defaults follow HLD Section 12A / OAQ-20: Zone 2 half-life 172800 s,
    compress threshold 0.35, f_cap 100 (OAQ-20 marks f_cap as an `[ASSUMED]`
    starting value).

    Args:
        context: Shape A application context.
        half_life_seconds: Episodic half-life; must be positive.
        compress_threshold: Score below which an ACTIVE item is compressed.
        f_cap: Frequency saturation cap; must be at least 1.
        access_count: Access count used for the Frequency term (Shape A does
            not track per-item reads yet); must be non-negative.

    Returns:
        Callable[[], dict[str, Any]]: Job returning tenants scanned,
        evaluated and compressed counts.
    """
    if half_life_seconds <= 0:
        raise ValueError(f"half_life_seconds must be positive, got {half_life_seconds}")
    if not (0.0 <= compress_threshold <= 1.0):
        raise ValueError(
            f"compress_threshold must be in [0, 1], got {compress_threshold}"
        )
    if f_cap < 1:
        raise ValueError(f"f_cap must be at least 1, got {f_cap}")
    if access_count < 0:
        raise ValueError(f"access_count must be non-negative, got {access_count}")

    def job() -> dict[str, Any]:
        engine = MemoryScoreEngine()
        episodic = context.shape_a_episodic
        provenance = context.shape_a_provenance_conflict
        now = context.clock.now()
        tenants = episodic.tenants()
        evaluated = 0
        compressed = 0
        skipped = 0
        for tenant_id in tenants:
            for episode in episodic.all_episodes(tenant_id):
                if episode.state is not EpisodeState.ACTIVE:
                    continue
                record = provenance.find_latest_by_item_id(tenant_id, episode.episode_id)
                confidence = float(record.confidence) if record is not None else 0.5
                access_lookup = getattr(episodic, "access_count", None)
                episode_accesses = (
                    max(1, int(access_lookup(tenant_id, episode.episode_id)))
                    if access_lookup is not None
                    else access_count
                )
                inputs = ScoreInputs(
                    dt_seconds=(now - episode.occurred_at).total_seconds(),
                    half_life_seconds=half_life_seconds,
                    access_count=episode_accesses,
                    f_cap=f_cap,
                    importance_tag=None,
                    provenance_confidence=confidence,
                    user_cosine=None,
                    task_cosine=None,
                    cos_min=0.0,
                    cos_max=1.0,
                )
                evaluated += 1
                score = engine.score(inputs)
                if score.value >= compress_threshold:
                    continue
                try:
                    guarded_transition(RotationState.ACTIVE, RotationState.COMPRESSED)
                except RotationTransitionError:
                    skipped += 1
                    continue
                episodic.replace_episode(
                    replace(episode, state=EpisodeState.COMPRESSED)
                )
                compressed += 1
        return {
            "tenants": len(tenants),
            "evaluated": evaluated,
            "compressed": compressed,
            "skipped": skipped,
        }

    return job


def make_working_promotion_job(
    context: ShapeAContextPort,
    *,
    promote_threshold: float = WORKING_PROMOTE_THRESHOLD,
) -> Callable[[], dict[str, Any]]:
    """Build the AC-018 promotion sweep: commit target write, publish, then evict.

    For each Working Memory item whose score (`mean(score_terms)`, 0.0 when no
    terms) reaches ``promote_threshold`` (HLD 12A default 0.70, OAQ-2):

    1. append the episode to Zone 2 (durable target-zone write);
    2. publish ``memory.promoted`` on the context event bus;
    3. best-effort Zone 6 index the promoted payload;
    4. only then remove the item from Zone 1.

    An append failure leaves the item in Zone 1 (never lost), because the
    exception propagates out of the job before the eviction step.

    Args:
        context: Shape A application context.
        promote_threshold: Score at/above which an item is promoted.

    Returns:
        Callable[[], dict[str, Any]]: Job returning promoted count.
    """
    if not (0.0 <= promote_threshold <= 1.0):
        raise ValueError(
            f"promote_threshold must be in [0, 1], got {promote_threshold}"
        )

    def job() -> dict[str, Any]:
        working = context.working_repository
        episodic = context.shape_a_episodic
        index = context.shape_a_retrieval_index
        provider = getattr(context, "embedding_provider", None)
        promoted = 0
        for tenant_id, session_id in working.sessions():
            for item in working.items_for_session(tenant_id, session_id, sweep_expired=False):
                if not item.score_terms:
                    continue
                score = sum(item.score_terms.values()) / len(item.score_terms)
                if score < promote_threshold:
                    continue
                page = episodic.fetch_page(tenant_id, session_id, 1)
                seq = page.items[0].seq + 1 if page.items else 0
                episode = Episode(
                    tenant_id=tenant_id,
                    session_id=session_id,
                    episode_id=item.item_id,
                    seq=seq,
                    occurred_at=item.written_at,
                    written_at=context.clock.now(),
                    payload=item.payload,
                    actors=(),
                    token_count=item.token_count,
                    state=EpisodeState.ACTIVE,
                    score_terms=dict(item.score_terms),
                )
                episodic.append(episode)
                context.event_bus.publish(
                    "memory.promoted",
                    {
                        "tenant_id": tenant_id,
                        "session_id": session_id,
                        "item_id": item.item_id,
                        "from_zone": "working",
                        "to_zone": "episodic",
                        "score": score,
                    },
                )
                if (
                    provider is not None
                    and embedding_allowed(provider=provider, embedding_residency=None)
                ):
                    try:
                        vector = tuple(provider.embed_text(item.payload))
                        index.index_item(
                            tenant_id=tenant_id,
                            item_id=item.item_id,
                            source_zone=ZoneId.EPISODIC,
                            text=item.payload,
                            vector=vector,
                            model_id=str(getattr(provider, "model_id", "unknown")),
                            updated_at=context.clock.now(),
                        )
                    except Exception:  # noqa: BLE001 -- derived projection
                        logger.warning("promoted item index failed", extra={"item_id": item.item_id})
                working.delete_item(tenant_id, item.item_id)
                promoted += 1
        return {"promoted": promoted}

    return job


def make_episodic_fast_track_job(
    context: ShapeAContextPort,
    *,
    token_threshold: int = EPISODIC_FAST_TRACK_TOKEN_THRESHOLD,
    max_age_seconds: float = EPISODIC_FAST_TRACK_MAX_AGE_SECONDS,
) -> Callable[[], dict[str, Any]]:
    """Build the OAQ-12 fast-track archive job (payload_tokens < 64).

    An ACTIVE episode whose token count is below ``token_threshold`` and whose
    age is at least ``max_age_seconds`` goes straight to ARCHIVED and leaves
    the Zone 6 index, skipping the intermediate COMPRESSED state.

    Args:
        context: Shape A application context.
        token_threshold: Token cap for eligibility (HLD OAQ-12: 64).
        max_age_seconds: Minimum age before fast-track archival.

    Returns:
        Callable[[], dict[str, Any]]: Job returning archived count.
    """
    if token_threshold <= 0:
        raise ValueError(f"token_threshold must be positive, got {token_threshold}")
    if max_age_seconds <= 0:
        raise ValueError(f"max_age_seconds must be positive, got {max_age_seconds}")

    def job() -> dict[str, Any]:
        episodic = context.shape_a_episodic
        index = context.shape_a_retrieval_index
        now = context.clock.now()
        archived = 0
        tenants = episodic.tenants()
        for tenant_id in tenants:
            for episode in episodic.all_episodes(tenant_id):
                if episode.state is not EpisodeState.ACTIVE:
                    continue
                if episode.token_count >= token_threshold:
                    continue
                if (now - episode.occurred_at).total_seconds() < max_age_seconds:
                    continue
                episodic.replace_episode(replace(episode, state=EpisodeState.ARCHIVED))
                archived += 1
                try:
                    index.delete_item(tenant_id, episode.episode_id)
                except Exception as exc:  # noqa: BLE001 -- derived projection
                    logger.warning(
                        "fast-track index delete failed",
                        extra={"tenant_id": tenant_id, "episode_id": episode.episode_id, "reason": str(exc)},
                    )
        return {"tenants": len(tenants), "fast_track_archived": archived}

    return job


def make_provenance_outbox_relay_job(
    context: ShapeAContextPort,
    *,
    batch_size: int = 100,
) -> Callable[[], dict[str, Any]]:
    """Build the job draining the provenance outbox into Zone 7 (ADR-010).

    Args:
        context: Shape A application context exposing ``provenance_outbox_relay``.
        batch_size: Maximum records relayed per run.

    Returns:
        Callable[[], dict[str, Any]]: Job returning relayed/remaining counts.
    """
    if batch_size <= 0:
        raise ValueError(f"batch_size must be positive, got {batch_size}")

    def job() -> dict[str, Any]:
        relay = getattr(context, "provenance_outbox_relay", None)
        if relay is None:
            return {"relayed": 0, "remaining": 0}
        return dict(relay.drain_once(batch_size=batch_size))

    return job


def make_index_maintenance_job(context: ShapeAContextPort) -> Callable[[], dict[str, Any]]:
    """Build the Zone 6 maintenance job: rebuild on model change, drop archived.

    Re-embeds indexed items whose recorded ``model_id`` differs from the
    configured embedding provider (embedding model change = full Zone 6
    rebuild) and removes index entries whose source episode is archived or no
    longer present. Gated by the residency gate; skipped when no provider is
    bound.

    Args:
        context: Shape A application context.

    Returns:
        Callable[[], dict[str, Any]]: Job returning reindexed/dropped counts.
    """

    def job() -> dict[str, Any]:
        provider = getattr(context, "embedding_provider", None)
        index = context.shape_a_retrieval_index
        episodic = context.shape_a_episodic
        tenants = episodic.tenants()
        if provider is None or not embedding_allowed(provider=provider, embedding_residency=None):
            return {"reindexed": 0, "dropped": 0}
        model_id = getattr(provider, "model_id", None)
        reindexed = 0
        dropped = 0
        for tenant_id in tenants:
            snapshot = index.catalog_snapshot(tenant_id)
            if not snapshot:
                continue
            episodes = {episode.episode_id: episode for episode in episodic.all_episodes(tenant_id)}
            for entry in snapshot:
                episode = episodes.get(entry["item_id"])
                if episode is None or episode.state is EpisodeState.ARCHIVED:
                    index.delete_item(tenant_id, entry["item_id"])
                    dropped += 1
                    continue
                if entry["model_id"] == model_id:
                    continue
                try:
                    vector = tuple(provider.embed_text(entry["text"]))
                    index.index_item(
                        tenant_id=tenant_id,
                        item_id=entry["item_id"],
                        source_zone=entry["source_zone"],
                        text=entry["text"],
                        vector=vector,
                        model_id=str(model_id),
                        updated_at=entry["updated_at"],
                    )
                    reindexed += 1
                except Exception as exc:  # noqa: BLE001 -- keep serving old vectors
                    logger.warning(
                        "index maintenance re-embed failed",
                        extra={"tenant_id": tenant_id, "item_id": entry["item_id"], "reason": str(exc)},
                    )
        return {"reindexed": reindexed, "dropped": dropped}

    return job


def build_shape_a_lifecycle_worker(
    context: ShapeAContextPort,
    *,
    interval_seconds: float = 30.0,
    capacity_per_tenant: int = DEFAULT_EPISODIC_CAPACITY_PER_TENANT,
    max_age_seconds: float | None = None,
    episodic_f_cap: int = EPISODIC_F_CAP,
) -> LifecycleWorker:
    """Build a worker with the Shape A lifecycle jobs registered.

    Args:
        context: Shape A application context.
        interval_seconds: Sweep interval.
        capacity_per_tenant: Episodic capacity cap passed to the backstop.
        max_age_seconds: Optional episodic max age passed to the backstop.

    Returns:
        LifecycleWorker: Stopped worker ready for ``start()`` or ``run_once()``.
    """
    return LifecycleWorker(
        {
            "working_promotion": make_working_promotion_job(context),
            "evict_expired_working": make_evict_expired_working_job(context),
            "episodic_rotation_sweep": make_episodic_rotation_sweep_job(
                context, f_cap=episodic_f_cap
            ),
            "episodic_fast_track": make_episodic_fast_track_job(context),
            "episodic_backstop": make_episodic_backstop_job(
                context,
                capacity_per_tenant=capacity_per_tenant,
                max_age_seconds=max_age_seconds,
            ),
            "provenance_outbox_relay": make_provenance_outbox_relay_job(context),
            "index_maintenance": make_index_maintenance_job(context),
        },
        interval_seconds=interval_seconds,
    )


def worker_from_env(context: ShapeAContextPort) -> LifecycleWorker | None:
    """Build a worker from ``DASHANAN_LIFECYCLE_*`` environment variables.

    Environment:
        DASHANAN_LIFECYCLE_INTERVAL: Seconds between sweeps. Unset, empty or
            ``0`` disables the worker (returns None).
        DASHANAN_LIFECYCLE_EPISODIC_CAPACITY: Episodic capacity per tenant
            (default 100000).
        DASHANAN_LIFECYCLE_EPISODIC_MAX_AGE: Optional max age in seconds.

    Args:
        context: Shape A application context.

    Returns:
        Optional[LifecycleWorker]: Configured worker, or None when disabled.

    Raises:
        ValueError: If a set numeric variable cannot be parsed or is not valid.
    """
    raw_interval = os.environ.get("DASHANAN_LIFECYCLE_INTERVAL", "").strip()
    if not raw_interval:
        return None
    interval = float(raw_interval)
    if interval <= 0:
        return None
    raw_capacity = os.environ.get("DASHANAN_LIFECYCLE_EPISODIC_CAPACITY", "").strip()
    capacity = (
        int(raw_capacity) if raw_capacity else DEFAULT_EPISODIC_CAPACITY_PER_TENANT
    )
    raw_max_age = os.environ.get("DASHANAN_LIFECYCLE_EPISODIC_MAX_AGE", "").strip()
    max_age = float(raw_max_age) if raw_max_age else None
    raw_f_cap = os.environ.get("DASHANAN_EPISODIC_F_CAP", "").strip()
    f_cap = int(raw_f_cap) if raw_f_cap else EPISODIC_F_CAP
    return build_shape_a_lifecycle_worker(
        context,
        interval_seconds=interval,
        capacity_per_tenant=capacity,
        max_age_seconds=max_age,
        episodic_f_cap=f_cap,
    )
