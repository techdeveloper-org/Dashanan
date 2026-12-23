"""Zone6ProjectionConsumer: the Zone 6 side of DASH-STORY-014's projection event (R-5).

`Zone3IndexProjector` publishes a `zone3.semantic_edge.projected` /
`zone3.general_fact.projected` envelope (tenant_id, item_id, zone — never the content)
after every durable Zone 3 write. Until this module existed nothing in `src/` consumed
that event, so a `SemanticEdge` or `GeneralFact` never reached the Zone 6 retrieval index
(the gap recorded as residual R-5 and guarded by
`tests/integration/test_cross_zone_zone3_zone6_projection_gap.py`).

The consumer reads the record back from Zone 3 by id (the envelope carries no content),
derives the projection text deterministically, embeds it through the injected provider and
writes it through the injected Zone-6 index port. Like the projector, every failure is
swallowed and logged: projection is recall degradation, never a write failure (HLD 3.7,
OAQ-16). It imports only domain types and the two structural Protocols below — no
infrastructure module and no concrete Zone-6 class.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId

logger = logging.getLogger(__name__)

EVENT_TYPE_SEMANTIC_EDGE_PROJECTED = "zone3.semantic_edge.projected"
EVENT_TYPE_GENERAL_FACT_PROJECTED = "zone3.general_fact.projected"


@runtime_checkable
class Zone3RecordReader(Protocol):
    """Read-back seam over the Zone 3 owned store."""

    def get_edge(self, tenant_id: str, edge_id: str) -> SemanticEdge | None:
        """Return the edge with this id, or `None` when it is unknown."""
        ...

    def get_general_fact(self, tenant_id: str, fact_id: str) -> GeneralFact | None:
        """Return the general fact with this id, or `None` when it is unknown."""
        ...


@runtime_checkable
class Zone6IndexPort(Protocol):
    """Write seam over the Zone 6 retrieval index (`index_item` shape)."""

    def index_item(
        self,
        *,
        tenant_id: str,
        item_id: str,
        source_zone: ZoneId,
        text: str,
        vector: tuple[float, ...],
        model_id: str,
        updated_at: datetime | None = None,
    ) -> None:
        """Index one item. See `HybridRetrievalIndexRepository.index_item`."""
        ...


class Zone6ProjectionConsumer:
    """Turns Zone 3 projection envelopes into Zone 6 index entries."""

    def __init__(
        self,
        *,
        reader: Zone3RecordReader,
        index_port: Zone6IndexPort,
        embedder: Callable[[str], tuple[tuple[float, ...], str]] | None = None,
        clock: Any | None = None,
    ) -> None:
        """Compose the consumer.

        Args:
            reader: Zone 3 read-back (`get_edge` / `get_general_fact`).
            index_port: Zone 6 index writer.
            embedder: `text -> (vector, model_id)`. `None` means no embedding
                provider is configured, in which case the event is consumed and
                dropped with a log line (same posture as the API write path's
                own `_index_written_item`, which also needs a provider).
            clock: Optional clock exposing `now()`.
        """
        self._reader = reader
        self._index_port = index_port
        self._embedder = embedder
        self._clock = clock

    def consume(self, event_type: str, payload: dict[str, object]) -> bool:
        """Index the record named by `payload`; never raises.

        Returns:
            bool: True when the record was found and indexed.
        """
        try:
            tenant_id = str(payload.get("tenant_id", ""))
            item_id = str(payload.get("item_id", ""))
            if not tenant_id or not item_id:
                logger.warning("zone6 projection: envelope missing tenant_id/item_id")
                return False
            text = self._projection_text(event_type, tenant_id, item_id)
            if text is None:
                return False
            if self._embedder is None:
                logger.info(
                    "zone6 projection skipped: no embedding provider configured",
                    extra={"item_id": item_id, "event_type": event_type},
                )
                return False
            vector, model_id = self._embedder(text)
            self._index_port.index_item(
                tenant_id=tenant_id,
                item_id=item_id,
                source_zone=ZoneId.SEMANTIC,
                text=text,
                vector=tuple(vector),
                model_id=model_id,
                updated_at=self._clock.now() if self._clock is not None else None,
            )
            return True
        except Exception as exc:  # noqa: BLE001 -- recall degradation, never data loss
            logger.warning(
                "zone6 projection failed; the Zone 3 write is unaffected: %s", exc,
                extra={"event_type": event_type, "payload_keys": sorted(payload)},
            )
            return False

    def _projection_text(self, event_type: str, tenant_id: str, item_id: str) -> str | None:
        """Read the record from Zone 3 and render its indexing text."""
        if event_type == EVENT_TYPE_SEMANTIC_EDGE_PROJECTED:
            edge = self._reader.get_edge(tenant_id, item_id)
            if edge is None:
                return None
            predicate = edge.predicate.replace("_", " ")
            return f"{edge.subject_ref} {predicate} {edge.object_ref}"
        if event_type == EVENT_TYPE_GENERAL_FACT_PROJECTED:
            fact = self._reader.get_general_fact(tenant_id, item_id)
            return None if fact is None else str(fact.statement)
        return None
