"""L1 tenant-prefixed embedding cache tests (HLD 12E)."""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

import pytest

from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider

_BODY = json.dumps({"object": "list", "data": [{"embedding": [0.5, 1.0, 1.5]}]}).encode()


class _FakeResponse:
    """Context-manager response double for urllib."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        """Return the scripted body."""
        return self._body

    def __enter__(self) -> _FakeResponse:
        """Enter the context manager."""
        return self

    def __exit__(self, *_exc: object) -> bool:
        """Exit the context manager."""
        return False


def _counting_provider(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> tuple[ArcEmbeddingProvider, dict[str, int]]:
    """Build a local provider whose urlopen calls are counted."""
    calls = {"count": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        calls["count"] += 1
        return _FakeResponse(_BODY)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs.setdefault("retry_backoff_seconds", 0.0)
    return ArcEmbeddingProvider(base_url="http://127.0.0.1:11434", **kwargs), calls


def test_second_call_same_tenant_normalized_text_hits_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whitespace/case-normalized repeat query returns from cache without a call."""
    provider, calls = _counting_provider(monkeypatch)
    first = provider.embed_text("What is the   Launch Code", tenant_id="t1")
    second = provider.embed_text("what is the launch code", tenant_id="t1")
    assert first == second == (0.5, 1.0, 1.5)
    assert calls["count"] == 1


def test_cache_is_tenant_prefix_prefixed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same text under another tenant is a cache miss (no cross-tenant reuse)."""
    provider, calls = _counting_provider(monkeypatch)
    provider.embed_text("shared query", tenant_id="t1")
    provider.embed_text("shared query", tenant_id="t2")
    assert calls["count"] == 2


def test_no_tenant_id_bypasses_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a tenant id the cache is not used or written."""
    provider, calls = _counting_provider(monkeypatch)
    provider.embed_text("no tenant query")
    provider.embed_text("no tenant query")
    assert calls["count"] == 2


def test_cache_entry_expires_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry older than cache_ttl_seconds causes a fresh provider call."""
    provider, calls = _counting_provider(monkeypatch, cache_ttl_seconds=0.01)
    provider.embed_text("ttl query", tenant_id="t1")
    time.sleep(0.02)
    provider.embed_text("ttl query", tenant_id="t1")
    assert calls["count"] == 2


def test_cache_evicts_least_recently_used_over_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Capacity overflow evicts the oldest entry, keeping the cache bounded."""
    provider, calls = _counting_provider(monkeypatch, cache_max_entries=2)
    provider.embed_text("first", tenant_id="t1")
    provider.embed_text("second", tenant_id="t1")
    provider.embed_text("third", tenant_id="t1")
    assert calls["count"] == 3
    provider.embed_text("second", tenant_id="t1")
    provider.embed_text("third", tenant_id="t1")
    assert calls["count"] == 3
    provider.embed_text("first", tenant_id="t1")
    assert calls["count"] == 4


def test_invalid_cache_configuration_rejected() -> None:
    """Negative TTL or non-positive capacity raise at construction."""
    with pytest.raises(ValueError):
        ArcEmbeddingProvider(cache_ttl_seconds=-1)
    with pytest.raises(ValueError):
        ArcEmbeddingProvider(cache_max_entries=0)
