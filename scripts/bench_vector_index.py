"""Measure InMemoryVectorIndex search latency: numpy fast path vs reference.

Run: python scripts/bench_vector_index.py [--sizes 1000,5000,10000] [--dim 384]

Prints measured p50/p99 milliseconds per query for both paths. Every number
comes from time.perf_counter() over the queries executed right here.
"""

from __future__ import annotations

import argparse
import os
import random
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def _build_index(n: int, dim: int, rng: random.Random) -> InMemoryVectorIndex:
    index = InMemoryVectorIndex()
    for i in range(n):
        index.upsert(
            VectorEntry(
                tenant_id="bench",
                item_id=f"item-{i}",
                source_zone=ZoneId.EPISODIC,
                model_id="bench-model",
                vector=tuple(rng.uniform(-1, 1) for _ in range(dim)),
                quantization="none",
            )
        )
    return index


def _bench(index: InMemoryVectorIndex, queries: list[tuple[float, ...]], top_k: int) -> tuple[float, float]:
    samples: list[float] = []
    for query in queries:
        start = time.perf_counter()
        index.search("bench", query, top_k)
        samples.append((time.perf_counter() - start) * 1000.0)
    samples.sort()
    p50 = statistics.median(samples)
    p99 = samples[min(len(samples) - 1, round(0.99 * (len(samples) - 1)))]
    return p50, p99


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", default="1000,5000,10000")
    parser.add_argument("--dim", type=int, default=384)
    parser.add_argument("--queries", type=int, default=30)
    parser.add_argument("--top-k", type=int, default=10)
    args = parser.parse_args()
    sizes = [int(x) for x in args.sizes.split(",") if x.strip()]

    print(f"dim={args.dim} queries={args.queries} top_k={args.top_k}")
    print(
        f"{'n':>7}  {'numpy p50 ms':>13}  {'numpy p99 ms':>13}  {'ref p50 ms':>11}  "
        f"{'ref p99 ms':>11}  {'speedup p50':>12}  {'cache KB':>9}  {'raw f32 KB':>10}"
    )
    for n in sizes:
        rng = random.Random(1234)
        index = _build_index(n, args.dim, rng)
        queries = [tuple(rng.uniform(-1, 1) for _ in range(args.dim)) for _ in range(args.queries)]
        os.environ.pop("DASHANAN_DISABLE_NUMPY", None)
        index.search("bench", queries[0], args.top_k)
        numpy_p50, numpy_p99 = _bench(index, queries, args.top_k)
        cache_kb = index.cache_nbytes("bench") / 1024.0
        raw_f32_kb = n * args.dim * 4 / 1024.0
        os.environ["DASHANAN_DISABLE_NUMPY"] = "1"
        ref_p50, ref_p99 = _bench(index, queries, args.top_k)
        os.environ.pop("DASHANAN_DISABLE_NUMPY", None)
        print(
            f"{n:>7}  {numpy_p50:>13.3f}  {numpy_p99:>13.3f}  {ref_p50:>11.3f}  {ref_p99:>11.3f}  "
            f"{ref_p50 / numpy_p50:>11.2f}x  {cache_kb:>9.1f}  {raw_f32_kb:>10.1f}"
        )


if __name__ == "__main__":
    main()
