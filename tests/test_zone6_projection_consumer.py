"""R-5: the Zone 6 side of DASH-STORY-014's projection event.

`Zone3IndexProjector` publishes a content-free envelope after every durable Zone 3 write.
`Zone6ProjectionConsumer` is the consumer that was missing (residual R-5): it reads the
record back from Zone 3 by id, renders its indexing text, embeds it and writes it into the
Zone 6 retrieval index.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import build_app_context
from dashanan.application.zone6_projection_consumer import (
    EVENT_TYPE_GENERAL_FACT_PROJECTED,
    EVENT_TYPE_SEMANTIC_EDGE_PROJECTED,
    Zone6ProjectionConsumer,
)
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hybrid_retrieval_index_repository import HybridRetrievalIndexRepository
from dashanan.infrastructure.in_memory_lexical_index import InMemoryLexicalIndex
from dashanan.infrastructure.in_memory_shape_a_repositories import InMemorySemanticRepository
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _Clock:
    def now(self) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class _Embedder:
    model_id = "test-embedder"

    def embed_text(self, text: str, **_kwargs: object) -> list[float]:
        return [1.0, 0.0] if "located" in text else [0.0, 1.0]


def _index() -> HybridRetrievalIndexRepository:
    return HybridRetrievalIndexRepository(
        vector_index=InMemoryVectorIndex(), lexical_index=InMemoryLexicalIndex()
    )


def _edge(tenant: str = "tenant-a", edge_id: str = "edge-1") -> SemanticEdge:
    return SemanticEdge(
        tenant_id=tenant,
        edge_id=edge_id,
        subject_ref="entity-subject",
        predicate="located_in",
        object_ref="entity-object",
    )


def _fact(tenant: str = "tenant-a", fact_id: str = "fact-1") -> GeneralFact:
    return GeneralFact(
        tenant_id=tenant,
        fact_id=fact_id,
        statement="a city in a country",
        subject_scope="locale",
        state=Any,  # placeholder replaced below
    )


def test_edge_projection_event_is_indexed_into_zone6() -> None:
    zone3 = InMemorySemanticRepository()
    zone3.insert_edge(_edge())
    index = _index()
    embedder = _Embedder()
    consumer = Zone6ProjectionConsumer(
        reader=zone3,
        index_port=index,
        embedder=lambda text: (tuple(embedder.embed_text(text)), embedder.model_id),
        clock=_Clock(),
    )
    assert consumer.consume(
        EVENT_TYPE_SEMANTIC_EDGE_PROJECTED,
        {"tenant_id": "tenant-a", "item_id": "edge-1", "zone": ZoneId.SEMANTIC.value},
    ) is True
    items = index.fetch(
        ZoneQuery(tenant_id="tenant-a", task="located entity", query_embedding=(1.0, 0.0),
                  max_items=10, min_provenance_conf=0.0)
    )
    assert [item.item_id for item in items] == ["edge-1"]
    assert items[0].source_zone is ZoneId.SEMANTIC


def test_general_fact_projection_event_is_indexed_into_zone6() -> None:
    from dashanan.domain.semantic_memory import SemanticState

    zone3 = InMemorySemanticRepository()
    fact = GeneralFact(
        tenant_id="tenant-a",
        fact_id="fact-1",
        statement="a city in a country",
        subject_scope="locale",
        state=SemanticState.ACTIVE,
    )
    zone3.insert_general_fact(fact)
    index = _index()
    consumer = Zone6ProjectionConsumer(
        reader=zone3,
        index_port=index,
        embedder=lambda text: ((0.0, 1.0), "test-embedder"),
        clock=_Clock(),
    )
    assert consumer.consume(
        EVENT_TYPE_GENERAL_FACT_PROJECTED,
        {"tenant_id": "tenant-a", "item_id": "fact-1", "zone": ZoneId.SEMANTIC.value},
    ) is True
    items = index.fetch(
        ZoneQuery(tenant_id="tenant-a", task="city country", query_embedding=None,
                  max_items=10, min_provenance_conf=0.0)
    )
    assert [item.item_id for item in items] == ["fact-1"]


def test_unknown_record_is_not_indexed_and_never_raises() -> None:
    consumer = Zone6ProjectionConsumer(
        reader=InMemorySemanticRepository(),
        index_port=_index(),
        embedder=lambda text: ((1.0, 0.0), "m"),
        clock=_Clock(),
    )
    assert consumer.consume(
        EVENT_TYPE_SEMANTIC_EDGE_PROJECTED, {"tenant_id": "t", "item_id": "missing"}
    ) is False
    assert consumer.consume("some.other.event", {"tenant_id": "t", "item_id": "x"}) is False
    assert consumer.consume(EVENT_TYPE_SEMANTIC_EDGE_PROJECTED, {}) is False


def test_consumer_without_embedding_provider_skips_indexing() -> None:
    zone3 = InMemorySemanticRepository()
    zone3.insert_edge(_edge())
    consumer = Zone6ProjectionConsumer(reader=zone3, index_port=_index(), embedder=None, clock=_Clock())
    assert consumer.consume(
        EVENT_TYPE_SEMANTIC_EDGE_PROJECTED, {"tenant_id": "tenant-a", "item_id": "edge-1"}
    ) is False


def test_index_failure_is_swallowed_not_raised() -> None:
    class _BrokenIndex:
        def index_item(self, **_kwargs: object) -> None:
            raise RuntimeError("zone 6 down")

    zone3 = InMemorySemanticRepository()
    zone3.insert_edge(_edge())
    consumer = Zone6ProjectionConsumer(
        reader=zone3, index_port=_BrokenIndex(), embedder=lambda text: ((1.0,), "m"), clock=_Clock()
    )
    assert consumer.consume(
        EVENT_TYPE_SEMANTIC_EDGE_PROJECTED, {"tenant_id": "tenant-a", "item_id": "edge-1"}
    ) is False


def test_api_entity_write_projects_the_semantic_edge_into_zone6() -> None:
    """Through the real app: a Zone 3/5 write now lands in the Zone 6 retrieval index."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_Embedder(),
    )
    import time

    import jwt

    now = int(time.time())
    token = jwt.encode(
        {"tenant_id": "tenant-a", "scope": "memory:write", "aud": "dashanan-data-plane",
         "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )
    with TestClient(app_module.create_app(ctx)) as client:
        response = client.post(
            "/memory/write",
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "r5-key-1"},
            json={
                "session_id": "s-r5",
                "content": {
                    "text": "alice located in berlin",
                    "predicate": "located_in",
                    "index_reverse": True,
                    "entity_refs": [
                        {"entity_id": "entity-subject", "role": "subject"},
                        {"entity_id": "entity-object", "role": "object"},
                    ],
                },
                "provenance": {"source_type": "user_stated", "purpose": "r5", "retrieval_context_hash": "0" * 64},
            },
        )
    assert response.status_code in (202, 207), response.text
    assert ctx.zone6_projection_consumer is not None
    assert ctx.shape_a_retrieval_index.catalog_snapshot("tenant-a"), "zone 6 index must hold the projected edge"
