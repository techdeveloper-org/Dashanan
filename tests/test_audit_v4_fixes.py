"""Audit v4 fix tests: standalone metrics sharing, SQLite subject index + erasure."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from pathlib import Path

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"


class _LocalProvider:
    """Local embedding double."""

    is_local = True
    model_id = "fake-embed-v1"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(scope: str) -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": _TENANT,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _init(server: DashananMCPServer) -> None:
    """Complete the MCP handshake."""
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})


def test_standalone_context_has_metrics_registry_shared_with_mcp() -> None:
    """build_app_context creates the registry; standalone MCP tool calls are counted."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    registry = ctx.metrics_registry
    assert registry is not None
    server = DashananMCPServer(ctx, tenant_id="metrics-standalone")
    _init(server)
    server.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_stats", "arguments": {}}}
    )
    snapshot = registry.snapshot()
    assert snapshot["mcp_calls"][("memory_stats", "ok")] == 1
    app = create_app(ctx)
    assert ctx.metrics_registry is registry
    assert app is not None


def test_sqlite_subject_index_persists_add_and_remove(tmp_path: Path) -> None:
    """SqliteSubjectToItemIndex stores mappings and removes them durably."""
    from dashanan.infrastructure.sqlite_shape_a import SqliteSubjectToItemIndex

    db_path = tmp_path / "subjects.db"
    index = SqliteSubjectToItemIndex(db_path)
    index.add(_TENANT, "subj-1", "item-a")
    index.add(_TENANT, "subj-1", "item-b")
    reopened = SqliteSubjectToItemIndex(db_path)
    assert sorted(reopened.items_for_subject(_TENANT, "subj-1")) == ["item-a", "item-b"]
    assert reopened.remove(_TENANT, "subj-1") is True
    final = SqliteSubjectToItemIndex(db_path)
    assert final.items_for_subject(_TENANT, "subj-1") == ()


def test_sqlite_shape_a_offline_erasure_persists_across_restart(
    tmp_path: Path, monkeypatch
) -> None:
    """Offline eraseSubject works with SQLite Shape A and survives a restart."""
    db_path = tmp_path / "shape_a.db"
    monkeypatch.setenv("DASHANAN_SHAPE_A_DB", str(db_path))
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
        zone8_object_store_dir=tmp_path / "zone8",
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            json={
                "session_id": "s1",
                "content": {"text": "erased sqlite fact", "zone_hint": "2-episodic"},
                "provenance": {
                    "source_type": "user_stated",
                    "purpose": "qa",
                    "subject_id": "subj-sqlite",
                },
            },
            headers={
                "Authorization": f"Bearer {_token('memory:write')}",
                "Idempotency-Key": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 202, response.text
        erased = client.delete(
            f"/tenants/{_TENANT}/subjects/subj-sqlite",
            headers={"Authorization": f"Bearer {_token('admin:tenants')}"},
        )
        assert erased.status_code == 202, erased.text
    reopened = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
    )
    assert reopened.shape_a_episodic.all_episodes(_TENANT) == []
    assert reopened.shape_a_subject_index.items_for_subject(_TENANT, "subj-sqlite") == ()
    assert reopened.working_repository.sessions() == []
