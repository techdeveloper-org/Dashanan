"""Multi-stage performance run (performance-testing-engineer tasks 2-5).

Stages: Smoke (2 workers x 5) -> Load (16 x 25) -> Spike (32 x 10) -> short Soak (8
workers, 60 s). Records per-endpoint latency distributions (p50/p90/p95/p99), Apdex with
an endpoint-specific T, the derived VU from `VU = TPS x (R + t_think)`, a Welch t-test +
Cohen's d between the Load and Spike assemble distributions, and the Little's-Law pool
estimate `L = lambda x W` with 2-3x headroom.

Usage:
    DASHANAN_REDIS_AUTO=0 python scripts/perf_stages.py --label l1-only
    python scripts/perf_stages.py --label redis-l2      # with a reachable Redis L2
Writes docs/testing/d3-perf-stages-<label>.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import jwt
import uvicorn

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "perf-tenant"
ROOT = Path(__file__).resolve().parents[1]
# Apdex thresholds (T) per endpoint, ms — the "satisfied within T, tolerating within 4T" rule
_APDEX_T = {"readyz": 50.0, "assemble": 100.0, "write": 100.0}


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": _TENANT, "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 3600},
        _JWT_KEY,
        algorithm="HS256",
    )


def _timed(url: str, data: bytes | None, headers: dict[str, str]) -> tuple[float, int]:
    start = time.perf_counter()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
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


def _pct(ordered: list[float], fraction: float) -> float:
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return round(ordered[index], 2)


def _apdex(samples: list[float], t_ms: float) -> float:
    if not samples:
        return 0.0
    satisfied = sum(1 for s in samples if s <= t_ms)
    tolerating = sum(1 for s in samples if t_ms < s <= 4 * t_ms)
    return round((satisfied + 0.5 * tolerating) / len(samples), 3)


def _welch(a: list[float], b: list[float]) -> dict[str, float]:
    """Welch's t statistic with Welch-Satterthwaite df plus Cohen's d."""
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    na, nb = len(a), len(b)
    se = math.sqrt(va / na + vb / nb)
    t = (ma - mb) / se if se else 0.0
    df_num = (va / na + vb / nb) ** 2
    df_den = (va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1)
    df = df_num / df_den if df_den else 0.0
    pooled = math.sqrt((va + vb) / 2) or 1.0
    return {
        "mean_a_ms": round(ma, 2),
        "mean_b_ms": round(mb, 2),
        "t": round(t, 3),
        "df": round(df, 1),
        "cohens_d": round((ma - mb) / pooled, 3),
    }


def _run_stage(base: str, workers: int, iterations: int, read_headers: dict[str, str],
               write_auth: dict[str, str], assemble_payload: bytes, deadline: float | None = None) -> dict[str, Any]:
    samples: dict[str, list[float]] = {"readyz": [], "assemble": [], "write": []}
    errors = 0
    throttled = 0
    lock = threading.Lock()

    def worker(index: int) -> None:
        nonlocal errors, throttled
        for j in range(iterations):
            if deadline is not None and time.monotonic() > deadline:
                return
            lat, status = _timed(base + "/readyz", None, {})
            with lock:
                samples["readyz"].append(lat)
                errors += int(status != 200)

            lat, status = _timed(base + "/context/assemble", assemble_payload, read_headers)
            with lock:
                samples["assemble"].append(lat)
                errors += int(status != 200)
                throttled += int(status == 429)

            body = json.dumps(
                {
                    "session_id": "perf",
                    "content": {"text": f"perf note {index}-{j}"},
                    "provenance": {"source_type": "user_stated", "purpose": "perf"},
                }
            ).encode()
            lat, status = _timed(
                base + "/memory/write",
                body,
                {**write_auth, "Idempotency-Key": str(uuid.uuid4())},
            )
            with lock:
                samples["write"].append(lat)
                if status == 429:
                    throttled += 1
                else:
                    errors += int(status not in (202, 207))

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in [pool.submit(worker, i) for i in range(workers)]:
            fut.result()
    wall = time.perf_counter() - started
    total_requests = sum(len(v) for v in samples.values())
    out: dict[str, Any] = {
        "workers": workers,
        "iterations_per_worker": iterations if deadline is None else None,
        "wall_seconds": round(wall, 2),
        "requests": total_requests,
        "errors": errors,
        "throttled_429": throttled,
        "throughput_rps": round(total_requests / wall, 1) if wall else 0.0,
        "endpoints": {},
    }
    for name, values in samples.items():
        ordered = sorted(values)
        out["endpoints"][name] = {
            "n": len(values),
            "p50_ms": _pct(ordered, 0.50),
            "p90_ms": _pct(ordered, 0.90),
            "p95_ms": _pct(ordered, 0.95),
            "p99_ms": _pct(ordered, 0.99),
            "max_ms": _pct(ordered, 1.0),
            "apdex_T_ms": _APDEX_T[name],
            "apdex": _apdex(values, _APDEX_T[name]),
        }
    out["_samples"] = samples
    return out


def main() -> int:
    """Run the four stages against an embedded uvicorn server and write the JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", default="default")
    parser.add_argument("--port", type=int, default=8797)
    parser.add_argument("--soak-seconds", type=float, default=60.0)
    args = parser.parse_args()

    # the per-tenant token buckets are sized for interactive traffic; a closed-loop load
    # generator would otherwise measure 429 backpressure instead of latency
    os.environ.setdefault("DASHANAN_WRITE_RATE_CAPACITY", "100000000")
    os.environ.setdefault("DASHANAN_WRITE_RATE_REFILL_PER_SECOND", "1000000")
    os.environ.setdefault("DASHANAN_READ_RATE_CAPACITY", "100000000")
    os.environ.setdefault("DASHANAN_READ_RATE_REFILL_PER_SECOND", "1000000")

    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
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
    assemble_payload = json.dumps({"session_id": "perf", "task": "perf probe", "token_budget": 512}).encode()

    stages: dict[str, Any] = {}
    stages["smoke"] = _run_stage(base, 2, 5, read_headers, write_auth, assemble_payload)
    stages["load"] = _run_stage(base, 16, 25, read_headers, write_auth, assemble_payload)
    stages["spike"] = _run_stage(base, 32, 10, read_headers, write_auth, assemble_payload)
    stages["short_soak"] = _run_stage(
        base, 8, 10_000, read_headers, write_auth, assemble_payload,
        deadline=time.monotonic() + args.soak_seconds,
    )

    # Welch + Cohen between Load and Spike assemble distributions
    welch = _welch(stages["load"]["_samples"]["assemble"], stages["spike"]["_samples"]["assemble"])

    # derived VU for the Load stage: VU = TPS x (R + t_think) ; t_think = 0 (closed-loop client)
    load_assemble = stages["load"]["endpoints"]["assemble"]
    tps_assemble = load_assemble["n"] / stages["load"]["wall_seconds"] if stages["load"]["wall_seconds"] else 0.0
    derived_vu = tps_assemble * ((load_assemble["p50_ms"] / 1000.0) + 0.0)

    # Little's Law pool estimate from the Load stage write rate + median DB-bound latency
    write_tps = stages["load"]["endpoints"]["write"]["n"] / stages["load"]["wall_seconds"]
    mean_write_s = stages["load"]["endpoints"]["write"]["p50_ms"] / 1000.0
    l_pool = write_tps * mean_write_s
    pool_estimate = {
        "write_tps_load_stage": round(write_tps, 1),
        "p50_write_seconds": round(mean_write_s, 4),
        "little_law_L": round(l_pool, 2),
        "recommended_pool_with_2_3x_headroom": [round(max(2.0, l_pool * 2), 1), round(max(3.0, l_pool * 3), 1)],
        "documented_design": "docs/phase-1.5-design/connection-pooling-design.md",
    }

    for stage in stages.values():
        stage.pop("_samples", None)

    report = {
        "label": args.label,
        "cache_mode": "redis-l2" if os.environ.get("DASHANAN_REDIS_URL") or os.environ.get("DASHANAN_REDIS_AUTO", "1") != "0" else "in-process L1 only",
        "host": {"platform": sys.platform, "python": sys.version.split()[0], "note": "developer laptop — not a production capacity proof"},
        "stages": stages,
        "analysis": {
            "derived_vu_load_stage": round(derived_vu, 2),
            "throughput_tps_load_assemble": round(tps_assemble, 1),
            "welch_load_vs_spike_assemble": welch,
            "pool_estimate": pool_estimate,
            "soak": {
                "seconds": args.soak_seconds,
                "note": "short soak (60 s); a full 30-minute soak was not run in this engagement",
            },
        },
    }
    out = ROOT / "docs" / "testing" / f"d3-perf-stages-{args.label}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[{args.label}] cache_mode={report['cache_mode']}")
    for name, st in stages.items():
        a = st["endpoints"]["assemble"]
        print(f"  {name:10s} rps={st['throughput_rps']:7.1f} err={st['errors']} throttled={st['throttled_429']} assemble p50={a['p50_ms']} p95={a['p95_ms']} p99={a['p99_ms']} apdex={a['apdex']}")
    print("  welch:", welch)
    print("  derived VU:", round(derived_vu, 2), "| pool L:", round(l_pool, 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
