"""Audit v12 fixes: MCP protocol audit coverage + automatic model-change rebuild."""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.application.zone6_projection import (
    rebuild_zone6_from_sources,
    zone6_needs_model_rebuild,
)
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC)


class _FakeEmbedding:
    is_local = True

    def __init__(self, model_id: str) -> None:
        self.model_id = model_id
        self.calls = 0

    def embed_text(self, text: str, **_kwargs: object) -> tuple[float, ...]:
        self.calls += 1
        bucket = sum(ord(ch) for ch in text) % 4
        return tuple(1.0 if i == bucket else 0.0 for i in range(4))


def _ctx(provider: object) -> Any:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def test_mcp_audit_logs_protocol_methods_and_tool_protocol_errors(tmp_path: Path) -> None:
    audit_path = tmp_path / "audit.jsonl"
    server = DashananMCPServer(
        _ctx(_FakeEmbedding("m1")),
        tenant_id="tenant-audit",
        audit_logger=AuditLogger(path=str(audit_path), salt="s"),
    )
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
        }
    )
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    server.handle({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {}},
        }
    )
    server.handle({"jsonrpc": "2.0", "id": 6, "method": "unknown/method"})
    lines = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
    ]
    routes = [(line["route"], line["outcome"]) for line in lines]
    assert ("mcp.method.tools.list", "not_initialized") in routes
    assert ("mcp.method.initialize", "ok") in routes
    assert ("mcp.notifications.initialized", "ok") in routes
    assert ("mcp.method.tools.list", "ok") in routes
    assert ("mcp.method.resources.list", "ok") in routes
    assert any(
        route == "mcp.tools.call.memory_remember"
        and outcome.startswith("protocol_error")
        for route, outcome in routes
    )
    assert ("mcp.method.unknown.method", "method_not_found") in routes
    assert all(line["actor"] != "tenant-audit" and len(line["actor"]) == 16 for line in lines)
    assert "tenant-audit" not in audit_path.read_text(encoding="utf-8")


def test_startup_automatically_rebuilds_zone6_on_embedding_model_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DASHANAN_SHAPE", "A")
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(tmp_path / "shape_a.sqlite3"))
    old_provider = _FakeEmbedding("old-embed-model")
    ctx1 = _ctx(old_provider)
    ctx1.shape_a_episodic.append(
        Episode(
            tenant_id="t1",
            session_id="s1",
            episode_id="ep-auto-model",
            seq=0,
            occurred_at=_NOW,
            written_at=_NOW,
            payload="automatic model change rebuild payload",
            actors=("user",),
            token_count=5,
            state=EpisodeState.ACTIVE,
        )
    )
    outcome = rebuild_zone6_from_sources(ctx1, tenant_id="t1", force=True)
    assert outcome["reindexed"] == 1
    assert ctx1.shape_a_retrieval_index.catalog_snapshot("t1")[0]["model_id"] == "old-embed-model"

    new_provider = _FakeEmbedding("new-embed-model")
    ctx2 = _ctx(new_provider)
    assert zone6_needs_model_rebuild(ctx2) is True
    app = create_app(ctx2)
    with TestClient(app):
        deadline = time.time() + 5.0
        snapshot: list[dict[str, Any]] = []
        while time.time() < deadline:
            snapshot = ctx2.shape_a_retrieval_index.catalog_snapshot("t1")
            if snapshot and snapshot[0]["model_id"] == "new-embed-model":
                break
            time.sleep(0.01)
    assert snapshot
    assert snapshot[0]["model_id"] == "new-embed-model"
    assert snapshot[0]["text"] == "automatic model change rebuild payload"
    assert new_provider.calls >= 1
