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
from dataclasses import replace
from datetime import timedelta
from typing import Any, Callable, Optional

from dashanan.api.composition import AppContext
from dashanan.application.lifecycle_worker import LifecycleWorker
from dashanan.domain.episode import EpisodeState

logger = logging.getLogger(__name__)

DEFAULT_EPISODIC_CAPACITY_PER_TENANT = 100_000


def make_evict_expired_working_job(
    context: AppContext,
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
    context: AppContext,
    *,
    capacity_per_tenant: int = DEFAULT_EPISODIC_CAPACITY_PER_TENANT,
    max_age_seconds: Optional[float] = None,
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


def build_shape_a_lifecycle_worker(
    context: AppContext,
    *,
    interval_seconds: float = 30.0,
    capacity_per_tenant: int = DEFAULT_EPISODIC_CAPACITY_PER_TENANT,
    max_age_seconds: Optional[float] = None,
) -> LifecycleWorker:
    """Build a worker with both Shape A lifecycle jobs registered.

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
            "evict_expired_working": make_evict_expired_working_job(context),
            "episodic_backstop": make_episodic_backstop_job(
                context,
                capacity_per_tenant=capacity_per_tenant,
                max_age_seconds=max_age_seconds,
            ),
        },
        interval_seconds=interval_seconds,
    )


def worker_from_env(context: AppContext) -> Optional[LifecycleWorker]:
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
    return build_shape_a_lifecycle_worker(
        context,
        interval_seconds=interval,
        capacity_per_tenant=capacity,
        max_age_seconds=max_age,
    )
