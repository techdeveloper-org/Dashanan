"""Concurrency load test for the Dashanan HTTP API over loopback.

Run:
    python scripts/load_test_api.py [--workers 16] [--iterations 25] [--port 8796]

Each worker performs mixed requests (GET /readyz, POST /context/assemble,
POST /memory/write) against a uvicorn server bound to 127.0.0.1. Prints
measured p50/p95/p99 latency per endpoint, throughput and error count.
Optional: set DASHANAN_EMBEDDING_URL to include local embeddings.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import jwt
import uvicorn

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "load-tenant"


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": _TENANT,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 3600,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _timed(url: str, data: bytes | None, headers: dict[str, str]) -> tuple[float, int]:
    start = time.perf_counter()
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        exc.read()
        status = exc.code
    except Exception:  # noqa: BLE001
        status = 0
    return (time.perf_counter() - start) * 1000.0, status


def _percentile(ordered: list[float], fraction: float) -> float:
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--iterations", type=int, default=25)
    parser.add_argument("--port", type=int, default=8796)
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
            print(f"embedding provider unreachable ({exc}); lexical-only")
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

    read_headers = {"Authorization": f"Bearer {_token('context:read')}", "Content-Type": "application/json"}
    write_auth = {"Authorization": f"Bearer {_token('memory:write')}", "Content-Type": "application/json"}
    assemble_payload = json.dumps(
        {"session_id": "load", "task": "load test probe", "token_budget": 512}
    ).encode()

    for i in range(5):
        _timed(
            base + "/memory/write",
            json.dumps(
                {
                    "session_id": f"seed-{i}",
                    "content": {"text": f"seed fact number {i} probe", "zone_hint": "2-episodic"},
                    "provenance": {"source_type": "user_stated", "purpose": "load"},
                }
            ).encode(),
            {**write_auth, "Idempotency-Key": str(uuid.uuid4())},
        )

    latencies: dict[str, list[float]] = {"readyz": [], "assemble": [], "write": []}
    lock = threading.Lock()

    def worker(worker_index: int) -> None:
        for iteration in range(args.iterations):
            ready_ms, ready_status = _timed(base + "/readyz", None, {})
            assemble_ms, assemble_status = _timed(
                base + "/context/assemble", assemble_payload, read_headers
            )
            write_ms, write_status = _timed(
                base + "/memory/write",
                json.dumps(
                    {
                        "session_id": f"w{worker_index}-{iteration}",
                        "content": {
                            "text": f"load fact {worker_index}-{iteration} probe",
                            "zone_hint": "2-episodic",
                        },
                        "provenance": {"source_type": "user_stated", "purpose": "load"},
                    }
                ).encode(),
                {**write_auth, "Idempotency-Key": str(uuid.uuid4())},
            )
            with lock:
                latencies["readyz"].append(ready_ms if ready_status in (200, 429) else -1.0)
                latencies["assemble"].append(assemble_ms if assemble_status in (200, 429) else -1.0)
                latencies["write"].append(write_ms if write_status in (202, 429) else -1.0)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(worker, range(args.workers)))
    elapsed = time.perf_counter() - started

    total_requests = sum(len(values) for values in latencies.values())
    print(f"workers={args.workers} iterations={args.iterations} total_requests={total_requests} wall_s={elapsed:.2f}")
    print(f"throughput={total_requests / elapsed:.1f} req/s")
    for name, values in latencies.items():
        failures = [v for v in values if v < 0]
        clean = sorted(v for v in values if v >= 0)
        if not clean:
            print(f"{name:<10} no successful samples")
            continue
        print(
            f"{name:<10} n={len(clean):<5} p50={statistics.median(clean):7.2f}ms "
            f"p95={_percentile(clean, 0.95):7.2f}ms p99={_percentile(clean, 0.99):7.2f}ms "
            f"errors={len(failures)}"
        )
    server.should_exit = True
    thread.join(timeout=5)
    return 0 if all(not [v for v in values if v < 0] for values in latencies.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
