"""Measure Dashanan HTTP API latency over a real loopback socket.

Run: python scripts/bench_api.py [--iterations 50] [--port 8791]
Optional: set DASHANAN_EMBEDDING_URL to exercise local embeddings in recall.

Every number is measured here with time.perf_counter() over real HTTP
requests served by uvicorn in the same process; nothing is estimated.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import jwt
import uvicorn

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "bench-tenant"


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": _TENANT, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 3600},
        _JWT_KEY,
        algorithm="HS256",
    )


def _request(url: str, data: bytes | None, headers: dict[str, str]) -> float:
    start = time.perf_counter()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()
    return (time.perf_counter() - start) * 1000.0


def _summarize(name: str, samples: list[float]) -> str:
    ordered = sorted(samples)
    p50 = statistics.median(ordered)
    p99 = ordered[min(len(ordered) - 1, int(round(0.99 * (len(ordered) - 1))))]
    return f"{name:<28} n={len(samples):<4} p50={p50:8.3f} ms  p99={p99:8.3f} ms  mean={statistics.mean(ordered):8.3f} ms"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=50)
    parser.add_argument("--port", type=int, default=8791)
    args = parser.parse_args()

    provider = None
    emb_url = os.environ.get("DASHANAN_EMBEDDING_URL", "").strip()
    if emb_url:
        from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider

        provider = ArcEmbeddingProvider(base_url=emb_url)
        try:
            provider.embed_text("probe")
            print(f"embedding provider: {provider.model_id} at {emb_url}")
        except Exception as exc:  # noqa: BLE001
            print(f"embedding provider unreachable ({exc}); running lexical-only")
            provider = None

    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )
    app = create_app(ctx)
    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{args.port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1).read()
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)

    write_headers = {
        "Authorization": f"Bearer {_token('memory:write')}",
        "Content-Type": "application/json",
        "Idempotency-Key": str(uuid.uuid4()),
    }
    read_headers = {"Authorization": f"Bearer {_token('context:read')}", "Content-Type": "application/json"}

    for _ in range(3):
        _request(base + "/readyz", None, {})
        _request(
            base + "/memory/write",
            json.dumps(
                {
                    "session_id": "warmup",
                    "content": {"text": "warmup fact", "zone_hint": "2-episodic"},
                    "provenance": {"source_type": "user_stated", "purpose": "bench"},
                }
            ).encode(),
            {**write_headers, "Idempotency-Key": str(uuid.uuid4())},
        )

    lines = []
    samples = [_request(base + "/healthz", None, {}) for _ in range(args.iterations)]
    lines.append(_summarize("GET /healthz", samples))
    samples = [_request(base + "/readyz", None, {}) for _ in range(args.iterations)]
    lines.append(_summarize("GET /readyz", samples))
    write_samples = []
    for i in range(args.iterations):
        payload = json.dumps(
            {
                "session_id": f"bench-{i}",
                "content": {"text": f"benchmark fact number {i}", "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "bench"},
            }
        ).encode()
        write_samples.append(
            _request(
                base + "/memory/write",
                payload,
                {**write_headers, "Idempotency-Key": str(uuid.uuid4())},
            )
        )
    lines.append(_summarize("POST /memory/write", write_samples))
    assemble_payload = json.dumps(
        {"session_id": "bench-0", "task": "benchmark fact", "token_budget": 512}
    ).encode()
    samples = [_request(base + "/context/assemble", assemble_payload, read_headers) for _ in range(args.iterations)]
    lines.append(_summarize("POST /context/assemble", samples))

    label = f"with {provider.model_id} embeddings" if provider else "lexical only (no embedding provider)"
    print(f"iterations={args.iterations} mode={label}")
    for line in lines:
        print(line)
    server.should_exit = True
    thread.join(timeout=5)


if __name__ == "__main__":
    main()
