"""Measure p1/p99 pairwise cosine calibration for an embedding model (HLD 12G, OAQ-19).

Usage:
    python scripts/calibrate_embeddings.py [--url URL] [--model MODEL] [--out FILE]

Embeds a fixed calibration corpus through intel-arc `/v1/embeddings`,
computes all pairwise cosine similarities, and reports the 1st and 99th
percentiles (adapter-calibrated min-max bounds). With `--out`, writes
`{model_id: {"cos_min": ..., "cos_max": ...}}` which
`ArcEmbeddingProvider` loads via `DASHANAN_EMBEDDING_CALIBRATION_FILE`.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
from collections.abc import Sequence

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dashanan.domain.vector_entry import cosine_similarity
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider

CALIBRATION_CORPUS: tuple[str, ...] = (
    "The launch code is cobalt.",
    "Deploy the release on Friday evening.",
    "What is the capital of France?",
    "Postgres stores provenance records in zone seven.",
    "The user prefers concise answers with code examples.",
    "Retrieve the memory item with the highest score.",
    "Working memory keeps recent turns for thirty minutes.",
    "Episodic memory decays over a two day half-life.",
    "Consolidation stores long term summaries after archival.",
    "The invoice number is 4471 and was paid in March.",
    "Test coverage gates the release branch.",
    "Rotate the API signing key every ninety days.",
    "The GPU runs the embedding model on the local machine.",
    "Redis caches assembled context for five seconds.",
    "Encrypt personal identifiers before persistence.",
    "Aadhaar and PAN numbers are tokenized at the write gate.",
    "Docker compose starts Postgres, Redis and Qdrant.",
    "The backup finished without errors.",
    "Schedule the appointment for Tuesday morning.",
    "Kubernetes restarts the pod after the health check fails.",
)


def compute_calibration(vectors: Sequence[Sequence[float]]) -> dict[str, object]:
    """Compute p1/p99 of all pairwise cosine similarities."""
    pairs = [
        cosine_similarity(tuple(a), tuple(b))
        for a, b in itertools.combinations(vectors, 2)
    ]
    if not pairs:
        return {"sample_size": len(vectors), "pairs": 0, "cos_min": None, "cos_max": None}
    ordered = sorted(pairs)

    def percentile(fraction: float) -> float:
        index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
        return ordered[index]

    return {
        "sample_size": len(vectors),
        "pairs": len(ordered),
        "cos_min": percentile(0.01),
        "cos_max": percentile(0.99),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=os.environ.get("ARC_RUNNER_URL")
        or os.environ.get("DASHANAN_EMBEDDING_URL")
        or "http://127.0.0.1:11434",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DASHANAN_EMBEDDING_MODEL") or "all-minilm-l6-v2",
    )
    parser.add_argument("--out", default=None, help="Write calibration JSON file here")
    args = parser.parse_args(argv)
    provider = ArcEmbeddingProvider(
        base_url=args.url, model=args.model, cache_ttl_seconds=0.0, max_retries=1
    )
    vectors = [provider.embed_text(text) for text in CALIBRATION_CORPUS]
    report = {"model_id": args.model, **compute_calibration(vectors)}
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    args.model: {
                        "cos_min": report["cos_min"],
                        "cos_max": report["cos_max"],
                        "sample_size": report["sample_size"],
                        "pairs": report["pairs"],
                    }
                },
                handle,
                indent=2,
            )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
