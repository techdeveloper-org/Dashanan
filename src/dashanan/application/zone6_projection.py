"""Zone 6 projection rebuild from owning memory zones (HLD 3.7).

Zone 6 owns no primary facts; every entry is derived from an item owned by
Zones 2/3/4/5/8. This module scans those source zones for one tenant or all
tenants and projects the current text into the Zone 6 hybrid index using the
configured embedding provider. It is used by ``POST /zones/6-retrieval-index/
reindex`` and the lifecycle index-maintenance job so a restart with an empty
derived index, a delayed provider recovery, or an embedding model change can
always rebuild Zone 6 from authoritative storage.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dashanan.domain.ports import ZoneQuery
from dashanan.domain.residency_gate import embedding_allowed
from dashanan.domain.zone import ZoneId

logger = logging.getLogger(__name__)


class Zone6RebuildError(RuntimeError):
    """Raised when a forced rebuild cannot re-embed one source item."""


@dataclass(frozen=True, slots=True)
class SourceProjection:
    """One source-zone item that must exist in the Zone 6 index."""

    tenant_id: str
    item_id: str
    source_zone: ZoneId
    text: str
    updated_at: datetime | None = None


def collect_source_tenants(context: Any) -> set[str]:
    """Return every tenant id present in a Zone 6 source zone or the index."""
    tenants: set[str] = set()
    for attribute in (
        "shape_a_episodic",
        "shape_a_semantic",
        "procedural_repository",
        "entity_memory_repository",
        "shape_a_manifest",
        "shape_a_retrieval_index",
    ):
        repository = getattr(context, attribute, None)
        lister = getattr(repository, "tenants", None)
        if not callable(lister):
            continue
        try:
            tenants.update(str(tenant) for tenant in lister())
        except Exception:  # noqa: BLE001 -- one zone tenant scan is best effort
            logger.warning("source tenant scan failed", extra={"zone": attribute})
    return tenants


def collect_source_projections(context: Any, tenant_id: str) -> dict[str, SourceProjection]:
    """Collect the desired Zone 6 projection for one tenant from owning zones."""
    desired: dict[str, SourceProjection] = {}

    episodic = getattr(context, "shape_a_episodic", None)
    if episodic is not None:
        all_episodes = getattr(episodic, "all_episodes", None)
        if callable(all_episodes):
            for episode in all_episodes(tenant_id):
                if episode.state.value == "archived":
                    continue
                if not episode.payload.strip():
                    continue
                desired[episode.episode_id] = SourceProjection(
                    tenant_id=tenant_id,
                    item_id=episode.episode_id,
                    source_zone=ZoneId.EPISODIC,
                    text=episode.payload,
                    updated_at=episode.written_at,
                )

    semantic = getattr(context, "shape_a_semantic", None)
    if semantic is not None:
        try:
            items = semantic.fetch(
                ZoneQuery(
                    tenant_id=tenant_id,
                    task=None,
                    query_embedding=None,
                    max_items=1_000_000,
                    min_provenance_conf=0.0,
                )
            )
        except Exception:  # noqa: BLE001 -- source read failure must not hide other zones
            logger.warning("semantic projection scan failed", extra={"tenant_id": tenant_id})
            items = []
        for item in items:
            if item.payload.strip():
                desired.setdefault(
                    item.item_id,
                    SourceProjection(
                        tenant_id=tenant_id,
                        item_id=item.item_id,
                        source_zone=ZoneId.SEMANTIC,
                        text=item.payload,
                    ),
                )

    for attribute, zone in (
        ("procedural_repository", ZoneId.PROCEDURAL),
        ("entity_memory_repository", ZoneId.ENTITY),
    ):
        repository = getattr(context, attribute, None)
        lister = getattr(repository, "list_items", None)
        if not callable(lister):
            continue
        try:
            items = lister(tenant_id)
        except Exception:  # noqa: BLE001
            logger.warning("projection scan failed", extra={"zone": attribute})
            items = []
        for item in items:
            if item.payload.strip():
                desired.setdefault(
                    item.item_id,
                    SourceProjection(
                        tenant_id=tenant_id,
                        item_id=item.item_id,
                        source_zone=item.source_zone or zone,
                        text=item.payload,
                    ),
                )

    consolidation = getattr(context, "shape_a_consolidation", None)
    if consolidation is not None:
        try:
            items = consolidation.fetch(
                ZoneQuery(
                    tenant_id=tenant_id,
                    task=None,
                    query_embedding=None,
                    max_items=1_000_000,
                    min_provenance_conf=0.0,
                )
            )
        except Exception:  # noqa: BLE001
            logger.warning("consolidation projection scan failed", extra={"tenant_id": tenant_id})
            items = []
        for item in items:
            if item.payload.strip():
                desired.setdefault(
                    item.item_id,
                    SourceProjection(
                        tenant_id=tenant_id,
                        item_id=item.item_id,
                        source_zone=ZoneId.CONSOLIDATION,
                        text=item.payload,
                    ),
                )
    return desired


def zone6_needs_model_rebuild(context: Any) -> bool:
    """True when any indexed Zone 6 entry was produced by a different model id."""
    provider = getattr(context, "embedding_provider", None)
    if provider is None or not embedding_allowed(provider=provider, embedding_residency=None):
        return False
    model_id = str(getattr(provider, "model_id", "unknown"))
    index = context.shape_a_retrieval_index
    for tenant in collect_source_tenants(context):
        for entry in index.catalog_snapshot(tenant):
            if entry.get("model_id") != model_id:
                return True
    return False


def rebuild_zone6_from_sources(
    context: Any,
    *,
    tenant_id: str | None = None,
    force: bool = True,
    fail_on_error: bool = False,
) -> dict[str, int]:
    """Rebuild Zone 6 projections from owning zones.

    Args:
        context: Shape A application context exposing source repositories, the
            retrieval index and the embedding provider.
        tenant_id: Restrict to one tenant, or ``None`` for every tenant.
        force: Re-embed every source item even when the index already has the
            same model and text; explicit reindex requests force, lifecycle
            maintenance does incremental work.
        fail_on_error: Raise ``Zone6RebuildError`` on the first provider
            failure instead of logging and continuing.

    Returns:
        dict[str, int]: Counts of re-embedded items, dropped stale entries,
        errors and tenants processed.
    """
    provider = getattr(context, "embedding_provider", None)
    index = context.shape_a_retrieval_index
    if provider is None or not embedding_allowed(provider=provider, embedding_residency=None):
        return {"reindexed": 0, "dropped": 0, "errors": 0, "tenants": 0}
    model_id = str(getattr(provider, "model_id", "unknown"))
    tenants = (
        [tenant_id]
        if tenant_id is not None
        else sorted(collect_source_tenants(context))
    )
    reindexed = 0
    dropped = 0
    errors = 0
    for tenant in tenants:
        try:
            desired = collect_source_projections(context, tenant)
        except Exception as exc:
            if fail_on_error:
                raise Zone6RebuildError(f"source scan failed for tenant {tenant}: {exc}") from exc
            logger.warning("zone 6 source scan failed", extra={"tenant_id": tenant})
            continue
        existing = {entry["item_id"]: entry for entry in index.catalog_snapshot(tenant)}
        for item_id in sorted(existing):
            if item_id not in desired:
                index.delete_item(tenant, item_id)
                dropped += 1
        for item_id in sorted(desired):
            item = desired[item_id]
            entry = existing.get(item_id)
            if (
                entry is not None
                and not force
                and entry.get("model_id") == model_id
                and entry.get("text") == item.text
            ):
                continue
            try:
                vector = tuple(
                    provider.embed_text(
                        item.text,
                        embedding_residency=None,
                        tenant_id=tenant,
                    )
                )
                indexer = getattr(index, "index_source_item", index.index_item)
                indexer(
                    tenant_id=tenant,
                    item_id=item.item_id,
                    source_zone=item.source_zone,
                    text=item.text,
                    vector=vector,
                    model_id=model_id,
                    updated_at=item.updated_at,
                )
                reindexed += 1
            except Exception as exc:
                errors += 1
                if fail_on_error:
                    raise Zone6RebuildError(
                        f"re-embed failed for item {item.item_id}: {exc}"
                    ) from exc
                logger.warning(
                    "zone 6 rebuild re-embed failed",
                    extra={"tenant_id": tenant, "item_id": item.item_id},
                )
    return {
        "reindexed": reindexed,
        "dropped": dropped,
        "errors": errors,
        "tenants": len(tenants),
    }
