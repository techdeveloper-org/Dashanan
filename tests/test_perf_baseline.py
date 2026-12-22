"""Performance baseline regression gate (G-06 closure).

A light, deterministic in-process latency smoke: 40 `POST /context/assemble` calls over a
seeded Shape A tenant, compared against the recorded baseline in
`docs/testing/perf-baseline.json`. It is deliberately a CATASTROPHIC-REGRESSION gate
(hard ceiling 2 s, 10x the recorded p95) rather than an SLA — timing on a shared CI runner
is noisy, but a change that turns assembly from ~20 ms into seconds must fail the build.

The external load-test numbers live in the same JSON file (`external_load_reference`),
produced by `scripts/load_test_api.py`; they are informational, not asserted here.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import AppContext, build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_BASELINE = json.loads(Path("docs/testing/perf-baseline.json").read_text(encoding="utf-8"))


def _token(scope: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"tenant_id": "tenant-a", "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


@pytest.fixture
def perf_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, AppContext]]:
    """Shape A client with Redis auto-detection disabled so the timing is deterministic."""
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    monkeypatch.delenv("DASHANAN_REDIS_URL", raising=False)
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as client:
        write_headers = {"Authorization": f"Bearer {_token('memory:write')}"}
        for index in range(20):
            client.post(
                "/memory/write",
                headers={**write_headers, "Idempotency-Key": str(uuid.uuid4())},
                json={
                    "session_id": "s1",
                    "content": {"text": f"item {index} launch code cobalt"},
                    "provenance": {"source_type": "user_stated", "purpose": "perf"},
                },
            )
        yield client, ctx


def test_context_assemble_p95_stays_under_the_recorded_regression_gate(
    perf_client: tuple[TestClient, AppContext],
) -> None:
    """p95 latency must stay below min(hard ceiling, baseline x regression factor)."""
    client, _ctx = perf_client
    headers = {"Authorization": f"Bearer {_token('context:read')}"}
    body = {"session_id": "s1", "task": "launch code", "token_budget": 512}

    latencies: list[float] = []
    for _ in range(40):
        start = time.perf_counter()
        response = client.post("/context/assemble", headers=headers, json=body)
        latencies.append((time.perf_counter() - start) * 1000.0)
        assert response.status_code == 200, response.text

    latencies.sort()
    p95 = latencies[int(len(latencies) * 0.95) - 1]
    ceiling = min(
        float(_BASELINE["hard_ceiling_ms"]),
        float(_BASELINE["baseline_p95_ms"]) * float(_BASELINE["regression_factor"]),
    )
    assert p95 < ceiling, (
        f"assemble p95 {p95:.1f} ms exceeds the regression gate {ceiling:.1f} ms "
        f"(baseline {_BASELINE['baseline_p95_ms']} ms, factor {_BASELINE['regression_factor']}x)"
    )


def test_baseline_file_carries_a_gate_and_a_date() -> None:
    """The recorded baseline must stay machine-readable: metric, date, baseline and gate."""
    for key in ("metric", "recorded", "baseline_p95_ms", "regression_factor", "hard_ceiling_ms"):
        assert key in _BASELINE, f"perf-baseline.json is missing {key}"
    assert float(_BASELINE["baseline_p95_ms"]) > 0
    assert float(_BASELINE["regression_factor"]) >= 1.0
