"""Audit v11 fixes: /zones real counts/health, force sweep, HNSW tie-break, .mcp.json."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

import dashanan.infrastructure.hnsw_vector_index as hnsw_module
from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.procedure import Procedure, hash_task_signature
from dashanan.domain.semantic_memory import GeneralFact
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hnsw_vector_index import HnswVectorIndex
from dashanan.infrastructure.working_memory_lru_repository import (
    WorkingMemoryLRURepository,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC)


class _Clock:
    def __init__(self) -> None:
        self.now_value = _NOW

    def now(self) -> dt.datetime:
        return self.now_value

    def advance(self, **kwargs: Any) -> None:
        self.now_value = self.now_value + dt.timedelta(**kwargs)


def _token(scope: str, tenant_id: str = "tenant-a") -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(scope)}"}


def _ctx() -> Any:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=None,
    )


def test_zones_endpoint_reports_real_shape_a_counts_and_health() -> None:
    ctx = _ctx()
    ctx.shape_a_episodic.append(
        Episode(
            tenant_id="tenant-a",
            session_id="s1",
            episode_id="ep-1",
            seq=0,
            occurred_at=_NOW,
            written_at=_NOW,
            payload="zoned episode",
            actors=("user",),
            token_count=2,
            state=EpisodeState.ACTIVE,
        )
    )
    ctx.shape_a_semantic.insert_general_fact(
        GeneralFact(
            tenant_id="tenant-a",
            fact_id="fact-1",
            statement="a fact",
            subject_scope="world",
        )
    )
    ctx.procedural_repository.commit(
        Procedure(
            tenant_id="tenant-a",
            task_signature_hash=hash_task_signature("task"),
            steps=("one",),
            success_count=1,
            failure_count=0,
            last_used_at=_NOW,
        )
    )
    ctx.entity_memory_repository.write_attribute(
        "tenant-a", "entity-1", "city", "pune", "prov-1"
    )
    ctx.working_repository.put("tenant-a", "s1", "w-1", "working item", 2)
    app = create_app(ctx)
    with TestClient(app) as client:
        response = client.get("/zones", headers=_auth("admin:zones"))
        assert response.status_code == 200, response.text
        zones = {zone["zone"]: zone for zone in response.json()["zones"]}
        assert zones["1-working"]["item_count"] == 1
        assert zones["2-episodic"]["item_count"] == 1
        assert zones["3-semantic"]["item_count"] == 1
        assert zones["4-procedural"]["item_count"] == 1
        assert zones["5-entity"]["item_count"] == 1
        assert all(zone["health"] == "healthy" for zone in zones.values()), zones
        assert zones["2-episodic"]["capacity_utilization"] > 0
        detail = client.get("/zones/2-episodic", headers=_auth("admin:zones"))
        assert detail.status_code == 200
        assert detail.json()["item_count"] == 1
        assert detail.json()["health"] == "healthy"


def test_force_zone_sweep_runs_real_working_eviction_job() -> None:
    ctx = _ctx()
    clock = _Clock()
    repo = WorkingMemoryLRURepository(clock=clock, idle_ttl_seconds=1.0)
    repo.put("tenant-a", "s1", "w-1", "expires", 1)
    ctx.working_repository = repo
    clock.advance(seconds=10)
    app = create_app(ctx)
    with TestClient(app) as client:
        response = client.post("/zones/1-working/sweep", headers=_auth("admin:zones"))
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        final: dict[str, Any] = {}
        deadline = time.time() + 5.0
        while time.time() < deadline:
            final = client.get(f"/jobs/{job_id}", headers=_auth("admin:zones")).json()
            if final["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        assert final["status"] == "succeeded", final
    assert repo.session_item_count("tenant-a", "s1") == 0


def _hnsw_index(monkeypatch: pytest.MonkeyPatch, backend: str | None) -> HnswVectorIndex:
    if backend is not None:
        monkeypatch.setattr(hnsw_module, "hnsw_backend", lambda: backend)
    return HnswVectorIndex()


def _tie_entries() -> list[VectorEntry]:
    return [
        VectorEntry(
            tenant_id="t1",
            item_id="z-old",
            source_zone=ZoneId.EPISODIC,
            vector=(1.0, 0.0, 0.0),
            model_id="m1",
            updated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        ),
        VectorEntry(
            tenant_id="t1",
            item_id="z-new",
            source_zone=ZoneId.EPISODIC,
            vector=(1.0, 0.0, 0.0),
            model_id="m1",
            updated_at=dt.datetime(2026, 1, 3, tzinfo=dt.UTC),
        ),
        VectorEntry(
            tenant_id="t1",
            item_id="a-new",
            source_zone=ZoneId.EPISODIC,
            vector=(1.0, 0.0, 0.0),
            model_id="m1",
            updated_at=dt.datetime(2026, 1, 3, tzinfo=dt.UTC),
        ),
    ]


@pytest.mark.parametrize("backend", [None, "pure-python"])
def test_hnsw_search_enforces_ac023_tie_break(
    monkeypatch: pytest.MonkeyPatch, backend: str | None
) -> None:
    if backend is None and not hnsw_module.hnsw_available():
        pytest.skip("hnswlib not installed")
    index = _hnsw_index(monkeypatch, backend)
    for entry in _tie_entries():
        index.upsert(entry)
    hits = index.search("t1", (1.0, 0.0, 0.0), 3)
    assert hits == ["a-new", "z-new", "z-old"]


def test_mcp_json_registration_is_valid_and_stdio_initializes() -> None:
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
    assert "mcpServers" in config and "dashanan-memory" in config["mcpServers"]
    entry = config["mcpServers"]["dashanan-memory"]
    assert entry["args"] == ["-m", "dashanan.mcp"]
    assert entry["env"]["PYTHONPATH"] == "src"
    env = dict(os.environ)
    env.update(entry["env"])
    process = subprocess.Popen(
        [sys.executable, *entry["args"]],
        cwd=str(root),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            )
            + chr(10)
        )
        process.stdin.flush()
        line = process.stdout.readline()
        response = json.loads(line)
        assert response["result"]["serverInfo"]["name"] == "dashanan-memory"
    finally:
        if process.stdin:
            process.stdin.close()
        process.wait(timeout=10)
