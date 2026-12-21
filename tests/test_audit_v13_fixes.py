"""Audit v13 fixes: fail-closed non-loopback MCP auth, WAL replay evidence."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import Any

import pytest

import dashanan.mcp.server as mcp_server
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.infrastructure.sqlite_shape_a import SqliteEpisodicRepository

_JWT_KEY_HEX = (bytes(range(32))).hex()
_TENANT_KEY_HEX = (bytes(range(32, 64))).hex()
_NOW = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC)


class _Clock:
    def now(self) -> dt.datetime:
        return _NOW


def _set_mcp_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHANAN_JWT_SIGNING_KEY", _JWT_KEY_HEX)
    monkeypatch.setenv("DASHANAN_TENANT_CREDENTIAL_SIGNING_KEY", _TENANT_KEY_HEX)
    monkeypatch.setenv("DASHANAN_MCP_TRANSPORT", "http")
    monkeypatch.setenv("DASHANAN_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("DASHANAN_MCP_PORT", "9876")
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    monkeypatch.delenv("DASHANAN_MCP_REQUIRE_AUTH", raising=False)
    monkeypatch.delenv("DASHANAN_MCP_TENANTS", raising=False)
    monkeypatch.delenv("DASHANAN_EMBEDDING_URL", raising=False)
    monkeypatch.delenv("DASHANAN_CHAT_URL", raising=False)


def test_mcp_main_refuses_non_loopback_http_without_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_mcp_env(monkeypatch)
    calls: list[Any] = []
    monkeypatch.setattr(
        "dashanan.mcp.http_transport.serve_http",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    with pytest.raises(RuntimeError, match="non-loopback"):
        mcp_server.main()
    assert calls == []


def test_mcp_main_refuses_multi_tenant_http_without_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_mcp_env(monkeypatch)
    monkeypatch.setenv("DASHANAN_MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHANAN_MCP_TENANTS", "tenant-b")
    monkeypatch.setattr(
        "dashanan.mcp.http_transport.serve_http",
        lambda *args, **kwargs: None,
    )
    with pytest.raises(RuntimeError, match="DASHANAN_MCP_TENANTS"):
        mcp_server.main()


def test_mcp_main_allows_loopback_without_auth_and_non_loopback_with_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_mcp_env(monkeypatch)
    monkeypatch.setenv("DASHANAN_MCP_HOST", "127.0.0.1")
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "dashanan.mcp.http_transport.serve_http",
        lambda *args, **kwargs: calls.append(kwargs),
    )
    mcp_server.main()
    assert len(calls) == 1 and calls[0]["token_validator"] is None

    calls.clear()
    monkeypatch.setenv("DASHANAN_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("DASHANAN_MCP_REQUIRE_AUTH", "1")
    monkeypatch.setenv("DASHANAN_MCP_TENANTS", "tenant-b")
    mcp_server.main()
    assert len(calls) == 1
    assert callable(calls[0]["token_validator"])
    assert calls[0]["tenant_ids"] == ["mcp-default", "tenant-b"]


def test_sqlite_wal_replays_when_restarting_from_uncheckpointed_copies(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "shape_a.sqlite3"
    repo = SqliteEpisodicRepository(str(db_path), clock=_Clock())
    episode = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id="ep-wal",
        seq=0,
        occurred_at=_NOW,
        written_at=_NOW,
        payload="uncheckpointed wal row",
        actors=("user",),
        token_count=4,
        state=EpisodeState.ACTIVE,
    )
    repo.append(episode)
    # Copy the database together with its live WAL file before a clean close
    # checkpoints it, then reopen the copy to prove WAL replay works.
    wal_path = Path(str(db_path) + "-wal")
    assert wal_path.exists() and wal_path.stat().st_size > 0
    replay_dir = tmp_path / "replay"
    replay_dir.mkdir()
    replay_db = replay_dir / "shape_a.sqlite3"
    shutil.copyfile(db_path, replay_db)
    shutil.copyfile(wal_path, Path(str(replay_db) + "-wal"))
    # Dispose the writer connection without relying on a public close method.
    del repo
    reopened = SqliteEpisodicRepository(str(replay_db), clock=_Clock())
    loaded = reopened.get_episode("t1", "ep-wal")
    assert loaded is not None
    assert loaded.payload == "uncheckpointed wal row"
