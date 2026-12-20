"""pytest-benchmark harness for the retrieval hot paths (small, fast sizes)."""

from __future__ import annotations

import random

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def test_bench_vector_search_1000_vectors(benchmark) -> None:
    """Record p50/p99 latency for 1000 x 64-d cosine search."""
    rng = random.Random(7)
    index = InMemoryVectorIndex()
    for i in range(1000):
        index.upsert(
            VectorEntry(
                tenant_id="bench",
                item_id=f"item-{i}",
                source_zone=ZoneId.EPISODIC,
                model_id="m",
                vector=tuple(rng.uniform(-1, 1) for _ in range(64)),
            )
        )
    query = tuple(rng.uniform(-1, 1) for _ in range(64))
    result = benchmark(index.search, "bench", query, 10)
    assert len(result) == 10


def test_bench_lexical_search_1000_docs(benchmark) -> None:
    """Record p50/p99 latency for 1000-doc BM25 search."""
    from dashanan.domain.lexical_doc import LexicalDoc
    from dashanan.infrastructure.in_memory_lexical_index import InMemoryLexicalIndex

    index = InMemoryLexicalIndex()
    for i in range(1000):
        index.upsert(
            LexicalDoc(
                tenant_id="bench",
                item_id=f"doc-{i}",
                source_zone=ZoneId.EPISODIC,
                text=f"alpha beta gamma {i} launch code note",
            )
        )
    result = benchmark(index.search, "bench", "alpha launch code", 10)
    assert len(result) == 10
