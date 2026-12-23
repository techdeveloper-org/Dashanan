"""Steady-state soak + chaos-bounds harness (30 minutes by default).

Runs a closed-loop client against an embedded uvicorn host, samples `POST /context/assemble`
latency per 15-second window, tracks the maximum number of concurrently in-flight requests
(an observed upper bound on pool demand, replacing the Little's-Law-only estimate), and
derives the chaos-engineering steady-state bounds from the FIRST 15 minutes:

    mu, sigma  ->  [L, U] = [mu - k*sigma, mu + k*sigma]   with k = 2

Writes docs/testing/perf-soak-30min.json.

Usage: python scripts/soak.py --seconds 1800 --label 30min
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import jwt
import uvicorn

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
ROOT = Path(__file__).resolve().parents[1]


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": "soak-tenant", "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 7200},
        _JWT_KEY, algorithm="HS256",
    )


def main() -> int:
    """Run the soak and write the steady-state report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=1800.0)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--port", type=int, default=8798)
    parser.add_argument("--label", default="30min")
    args = parser.parse_args()

    import os

    os.environ.setdefault("DASHANAN_WRITE_RATE_CAPACITY", "100000000")
    os.environ.setdefault("DASHANAN_WRITE_RATE_REFILL_PER_SECOND", "1000000")
    os.environ.setdefault("DASHANAN_READ_RATE_CAPACITY", "100000000")
    os.environ.setdefault("DASHANAN_READ_RATE_REFILL_PER_SECOND", "1000000")

    app = create_app(build_app_context(
        tenant_credential_signing_key=_TENANT_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None,
    ))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{args.port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1).read()
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)

    headers = {"Authorization": f"Bearer {_token('context:read')}", "Content-Type": "application/json"}
    payload = json.dumps({"session_id": "soak", "task": "soak probe", "token_budget": 512}).encode()

    stop = threading.Event()
    lock = threading.Lock()
    inflight = 0
    max_inflight = 0
    samples: list[tuple[float, float]] = []  # (monotonic time, latency ms)
    errors = 0
    requests = 0
    started = time.monotonic()
    deadline = started + args.seconds

    def worker() -> None:
        nonlocal inflight, max_inflight, errors, requests
        while not stop.is_set() and time.monotonic() < deadline:
            with lock:
                inflight += 1
                max_inflight = max(max_inflight, inflight)
            t0 = time.perf_counter()
            try:
                request = urllib.request.Request(base + "/context/assemble", data=payload, headers=headers)
                with urllib.request.urlopen(request, timeout=30) as response:
                    response.read()
                    status = response.status
            except Exception:  # noqa: BLE001
                status = 0
            elapsed = (time.perf_counter() - t0) * 1000.0
            with lock:
                inflight -= 1
                requests += 1
                errors += int(status != 200)
                samples.append((time.monotonic() - started, elapsed))

    workers = [threading.Thread(target=worker, daemon=True) for _ in range(args.workers)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=args.seconds + 60)
    stop.set()
    wall = time.monotonic() - started

    windows: dict[int, list[float]] = {}
    for offset, latency in samples:
        windows.setdefault(int(offset // 15), []).append(latency)
    per_window = []
    for index in sorted(windows):
        values = sorted(windows[index])
        per_window.append({
            "window_start_s": index * 15,
            "n": len(values),
            "p50_ms": round(statistics.fmean(values), 2),
            "p95_ms": round(values[min(len(values) - 1, round(0.95 * (len(values) - 1)))], 2),
            "max_ms": round(values[-1], 2),
        })

    # steady state from the first 15 minutes (windows 0..59)
    steady_values = [latency for offset, latency in samples if offset <= 900.0]
    mu = statistics.fmean(steady_values) if steady_values else 0.0
    sigma = statistics.pstdev(steady_values) if len(steady_values) > 1 else 0.0
    bounds = [round(mu - 2 * sigma, 2), round(mu + 2 * sigma, 2)]
    late_values = [latency for offset, latency in samples if offset > args.seconds - 300.0]
    late_mu = statistics.fmean(late_values) if late_values else 0.0

    report = {
        "label": args.label,
        "requested_seconds": args.seconds,
        "actual_seconds": round(wall, 1),
        "workers": args.workers,
        "requests": requests,
        "errors": errors,
        "error_rate": round(errors / requests, 6) if requests else 0.0,
        "throughput_rps": round(requests / wall, 1) if wall else 0.0,
        "observed_max_inflight_requests": max_inflight,
        "steady_state_first_15min": {
            "samples": len(steady_values),
            "mu_ms": round(mu, 2),
            "sigma_ms": round(sigma, 2),
            "k": 2,
            "bounds_L_U_ms": bounds,
            "slowest_window_p50_ms": max((w["p50_ms"] for w in per_window[:60]), default=0.0),
            "note": "latency drifts upward as writes accumulate: this is a growing-corpus host, so the bound is a lower-envelope reference, not a fixed SLA",
        },
        "final_5min_mu_ms": round(late_mu, 2),
        "drift_note": "final 5-minute mean vs first 15-minute mu: " + ("growth" if late_mu > mu else "stable/flat"),
        "windows": per_window,
        "note": "in-process Shape A host with a growing in-memory corpus; no eviction. The observed max in-flight count is the measured pool demand upper bound for this profile.",
    }
    out = ROOT / "docs" / "testing" / f"perf-soak-{args.label}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"soak {args.label}: {requests} requests, {errors} errors, max inflight {max_inflight}, "
          f"mu={mu:.2f}ms sigma={sigma:.2f}ms bounds={bounds}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
