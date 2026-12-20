"""AC-023 deterministic tie-break: newest updated_at first, then lowest item_id."""

from __future__ import annotations

from datetime import UTC, datetime

from dashanan.domain.lexical_doc import LexicalDoc
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hybrid_retrieval_index_repository import (
    HybridRetrievalIndexRepository,
)
from dashanan.infrastructure.in_memory_lexical_index import InMemoryLexicalIndex
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex

_OLD = datetime(2026, 1, 1, tzinfo=UTC)
_NEW = datetime(2026, 2, 1, tzinfo=UTC)


def test_vector_search_prefers_newer_updated_at_on_score_tie() -> None:
    """Equal cosine scores rank the newer entry first, then item_id ascending."""
    index = InMemoryVectorIndex()
    index.upsert(
        VectorEntry(
            tenant_id="t",
            item_id="a-old",
            source_zone=ZoneId.EPISODIC,
            model_id="m",
            vector=(1.0, 0.0),
            updated_at=_OLD,
        )
    )
    index.upsert(
        VectorEntry(
            tenant_id="t",
            item_id="z-new",
            source_zone=ZoneId.EPISODIC,
            model_id="m",
            vector=(1.0, 0.0),
            updated_at=_NEW,
        )
    )
    assert index.search("t", (1.0, 0.0), top_k=2) == ["z-new", "a-old"]


def test_vector_search_breaks_full_tie_by_item_id_ascending() -> None:
    """When scores and timestamps both tie, the lowest item_id comes first."""
    index = InMemoryVectorIndex()
    for item_id in ("b", "a", "c"):
        index.upsert(
            VectorEntry(
                tenant_id="t",
                item_id=item_id,
                source_zone=ZoneId.EPISODIC,
                model_id="m",
                vector=(1.0, 0.0),
                updated_at=_NEW,
            )
        )
    assert index.search("t", (1.0, 0.0), top_k=3) == ["a", "b", "c"]


def test_lexical_search_prefers_newer_updated_at_on_score_tie() -> None:
    """BM25 ties rank the newer document first."""
    index = InMemoryLexicalIndex()
    for item_id, ts in (("a-old", _OLD), ("z-new", _NEW)):
        index.upsert(
            LexicalDoc(
                tenant_id="t",
                item_id=item_id,
                source_zone=ZoneId.EPISODIC,
                text="alpha beta",
                updated_at=ts,
            )
        )
    assert index.search("t", "alpha", top_k=2) == ["z-new", "a-old"]


def test_hybrid_fetch_prefers_newer_updated_at_on_fused_tie() -> None:
    """Hybrid RRF ties use the newest catalog timestamp before item_id."""
    repo = HybridRetrievalIndexRepository(
        vector_index=InMemoryVectorIndex(), lexical_index=InMemoryLexicalIndex()
    )
    for item_id, ts in (("a-old", _OLD), ("z-new", _NEW)):
        repo.index_item(
            tenant_id="t",
            item_id=item_id,
            source_zone=ZoneId.EPISODIC,
            text="alpha beta",
            vector=(0.5, 0.5),
            model_id="m",
            updated_at=ts,
        )
    items = repo.fetch(
        ZoneQuery(
            tenant_id="t",
            task="alpha",
            query_embedding=None,
            max_items=2,
            min_provenance_conf=0.0,
        )
    )
    assert [item.item_id for item in items] == ["z-new", "a-old"]
