"""Targeted branch coverage for the remaining adapter / utility edges (2026-12-22 run).

Each test hits a branch the main suites leave untouched: environment-driven configuration,
already-present/absent object-store branches, and repository update paths.
"""

from __future__ import annotations

import datetime as dt
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

from dashanan.api.security import (
    JWT_SIGNING_KEY_ENV_VAR,
    ApiSecurityConfigurationError,
    AuthenticatedCaller,
    load_jwt_signing_key_from_env,
)
from dashanan.application.zone8_consolidation_store import (
    Zone8ObjectStoreUnavailableError,
    Zone8StorePortError,
)
from dashanan.domain.consolidated_blob import ByteRange
from dashanan.domain.identifier_tokenizer import (
    enabled_kinds,
    tokenize_regulated_identifiers,
    verhoeff_valid,
)
from dashanan.domain.procedure import Procedure
from dashanan.infrastructure.in_memory_procedural_memory_repository import (
    InMemoryProceduralMemoryRepository,
)
from dashanan.infrastructure.local_object_store import LocalObjectStore
from dashanan.infrastructure.working_memory_lru_repository import WorkingMemoryLRURepository

# ---------------------------------------------------------------------------
# identifier tokenizer — environment + validation branches
# ---------------------------------------------------------------------------


def test_enabled_kinds_env_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset -> defaults; 'none' -> empty; unknown kinds are filtered out."""
    monkeypatch.delenv("DASHANAN_REGULATED_IDENTIFIERS", raising=False)
    assert enabled_kinds() == ("aadhaar", "pan", "card")

    monkeypatch.setenv("DASHANAN_REGULATED_IDENTIFIERS", "none")
    assert enabled_kinds() == ()

    monkeypatch.setenv("DASHANAN_REGULATED_IDENTIFIERS", "card, bogus-kind ,pan")
    assert enabled_kinds() == ("card", "pan")


def test_tokenisation_is_a_noop_when_nothing_is_enabled() -> None:
    """enabled=() and empty text both short-circuit without touching the payload."""
    text = "card 4111111111111111"
    assert tokenize_regulated_identifiers(text, enabled=()) == (text, 0)
    assert tokenize_regulated_identifiers("", enabled=("card",)) == ("", 0)


def test_verhoeff_rejects_non_digits_and_empty() -> None:
    """A non-numeric or empty string is not a valid Aadhaar-style checksum input."""
    assert verhoeff_valid("") is False
    assert verhoeff_valid("12a45") is False


def test_pan_shaped_identifier_is_tokenised_only_when_pan_is_enabled() -> None:
    """A PAN-shaped token is replaced under the pan kind and left alone otherwise."""
    text = "pan ABCDE1234F on file"
    with_pan, count = tokenize_regulated_identifiers(text, enabled=("pan",))
    assert count >= 1 and "ABCDE1234F" not in with_pan
    without_pan, count2 = tokenize_regulated_identifiers(text, enabled=("card",))
    assert count2 == 0 and without_pan == text


# ---------------------------------------------------------------------------
# local object store — already-present / absent / unavailable branches
# ---------------------------------------------------------------------------


def test_local_object_store_put_if_absent_is_idempotent(tmp_path: Path) -> None:
    """A second put_if_absent of the same blob is a no-op; the bytes stay unchanged."""
    store = LocalObjectStore(tmp_path)
    store.put_if_absent("blob-1", b"first")
    store.put_if_absent("blob-1", b"second")  # ignored: already present
    assert store.get_range("blob-1", ByteRange(start=0, end=5)) == b"first"


def test_local_object_store_delete_and_missing_blob(tmp_path: Path) -> None:
    """delete returns True once then False; a missing blob on get_range is a typed error."""
    store = LocalObjectStore(tmp_path)
    store.put_if_absent("blob-1", b"payload")
    assert store.delete("blob-1") is True
    assert store.delete("blob-1") is False
    with pytest.raises(Zone8StorePortError, match="has no blob"):
        store.get_range("blob-1", ByteRange(start=0, end=3))
    with pytest.raises(ValueError, match="invalid blob_id"):
        store.delete("../escape")


def test_local_object_store_reports_unavailable_when_the_root_is_a_file(tmp_path: Path) -> None:
    """A root_dir that is a regular file cannot back the store: unavailable, not a crash."""
    file_path = tmp_path / "not-a-dir"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(Zone8ObjectStoreUnavailableError):
        LocalObjectStore(file_path)


def test_local_object_store_write_failure_maps_to_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write error other than already-exists becomes Zone8ObjectStoreUnavailableError."""
    store = LocalObjectStore(tmp_path)

    def _boom(_fd: int) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(
        "dashanan.infrastructure.local_object_store._fdopen_write_binary", _boom
    )
    with pytest.raises(Zone8ObjectStoreUnavailableError):
        store.put_if_absent("blob-9", b"payload")


# ---------------------------------------------------------------------------
# repositories — update_score_terms + empty-session branches
# ---------------------------------------------------------------------------


class _Clock:
    def now(self) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class _Bus:
    def publish(self, event_type: str, payload: dict[str, object]) -> None:
        return None


def test_working_memory_repository_session_and_score_term_paths() -> None:
    """Unknown session -> []; update_score_terms merges on hit and returns False on miss."""
    repo = WorkingMemoryLRURepository(_Clock())
    assert repo.items_for_session("tenant-a", "no-such-session") == []

    item = repo.put("tenant-a", "s1", "item-1", "hello world", 2)
    item_id = item.item_id
    assert repo.update_score_terms("tenant-a", item_id, {"recency": 0.5}) is True
    assert repo.update_score_terms("tenant-a", "missing-item", {"recency": 0.5}) is False
    assert ("tenant-a", "s1") in repo.sessions()


def test_procedural_repository_update_score_terms_hit_and_miss() -> None:
    """update_score_terms returns True for a stored procedure and False otherwise."""
    repo = InMemoryProceduralMemoryRepository(_Bus(), _Clock())
    procedure = Procedure(
        tenant_id="tenant-a",
        task_signature_hash="hash-1",
        steps=("a", "b"),
        success_count=1,
        failure_count=0,
        last_used_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )
    repo.commit(procedure)
    assert repo.update_score_terms("tenant-a", "hash-1", {"frequency": 0.25}) is True
    assert repo.update_score_terms("tenant-a", "hash-missing", {"frequency": 0.25}) is False


# ---------------------------------------------------------------------------
# api.security — key loading branches
# ---------------------------------------------------------------------------


def test_jwt_signing_key_loader_rejects_unset_bad_hex_and_short_keys() -> None:
    """Missing, non-hex, and too-short keys all fail closed with a named error."""
    with pytest.raises(ApiSecurityConfigurationError, match="is not set"):
        load_jwt_signing_key_from_env({})
    with pytest.raises(ApiSecurityConfigurationError, match="is not set"):
        load_jwt_signing_key_from_env({JWT_SIGNING_KEY_ENV_VAR: "   "})
    with pytest.raises(ApiSecurityConfigurationError, match="hex-encoded"):
        load_jwt_signing_key_from_env({JWT_SIGNING_KEY_ENV_VAR: "zzzz"})
    with pytest.raises(ApiSecurityConfigurationError, match="below"):
        load_jwt_signing_key_from_env({JWT_SIGNING_KEY_ENV_VAR: "00" * 8})
    assert len(load_jwt_signing_key_from_env({JWT_SIGNING_KEY_ENV_VAR: "ab" * 32})) == 32


def test_authenticated_caller_has_scope() -> None:
    """has_scope reports membership in the verified scope set."""
    caller = AuthenticatedCaller(
        tenant_id="tenant-a",
        scopes=frozenset({"context:read"}),
        tenant_credential=b"x" * 32,
        is_platform_operator=False,
    )
    assert caller.has_scope("context:read") is True
    assert caller.has_scope("memory:write") is False


# ---------------------------------------------------------------------------
# entry points — api.main and mcp.__main__
# ---------------------------------------------------------------------------


def test_api_main_invokes_uvicorn_with_the_configured_host_and_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() configures logging and starts uvicorn on DASHANAN_API_HOST/PORT."""
    from dashanan.api import main as module

    calls: dict[str, Any] = {}

    def _fake_run(app: Any, **kwargs: Any) -> None:
        calls["app"] = app
        calls.update(kwargs)

    monkeypatch.setenv("DASHANAN_API_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHANAN_API_PORT", "8123")
    monkeypatch.setattr(module.uvicorn, "run", _fake_run)
    monkeypatch.setattr(module, "create_app", lambda: "APP")
    module.main()
    assert calls["app"] == "APP"
    assert calls["host"] == "127.0.0.1"
    assert calls["port"] == 8123


def test_mcp_dunder_main_delegates_to_server_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m dashanan.mcp` calls dashanan.mcp.server.main exactly once."""
    called: list[int] = []
    import dashanan.mcp.server as server_module

    monkeypatch.setattr(server_module, "main", lambda: called.append(1))
    runpy.run_module("dashanan.mcp", run_name="__main__")
    assert called == [1]
    assert sys.modules["dashanan.mcp.server"] is server_module
