"""Resilience tests for ArcEmbeddingProvider: retry, circuit breaker, residency gate."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider

_OK_BODY = json.dumps({"object": "list", "data": [{"embedding": [0.1, 0.2, 0.3]}]}).encode()


class _FakeResponse:
    """Context-manager response double for urllib."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        """Return the scripted body."""
        return self._body

    def __enter__(self) -> "_FakeResponse":
        """Enter the context manager."""
        return self

    def __exit__(self, *_exc: object) -> bool:
        """Exit the context manager."""
        return False


def _local_provider(**kwargs: Any) -> ArcEmbeddingProvider:
    """Build a loopback provider with zero backoff by default."""
    kwargs.setdefault("retry_backoff_seconds", 0.0)
    return ArcEmbeddingProvider(base_url="http://127.0.0.1:11434", **kwargs)


def test_embed_text_retries_transport_failure_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two transport failures followed by success return the vector (3 attempts)."""
    attempts = {"count": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise urllib.error.URLError("runner down")
        return _FakeResponse(_OK_BODY)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = _local_provider(max_retries=2)
    assert provider.embed_text("hello") == (0.1, 0.2, 0.3)
    assert attempts["count"] == 3


def test_embed_text_raises_after_retries_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    """All attempts failing raises EmbeddingProviderError after max_retries + 1 tries."""
    attempts = {"count": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        attempts["count"] += 1
        raise urllib.error.URLError("still down")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = _local_provider(max_retries=1)
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")
    assert attempts["count"] == 2


def test_circuit_opens_after_threshold_and_short_circuits(monkeypatch: pytest.MonkeyPatch) -> None:
    """After enough failed calls the breaker rejects without touching the transport."""
    attempts = {"count": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        attempts["count"] += 1
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = _local_provider(
        max_retries=0, circuit_breaker_failure_threshold=2, circuit_breaker_reset_seconds=60
    )
    for _ in range(2):
        with pytest.raises(EmbeddingProviderError):
            provider.embed_text("hello")
    assert attempts["count"] == 2
    with pytest.raises(EmbeddingProviderError) as excinfo:
        provider.embed_text("hello")
    assert "circuit breaker" in str(excinfo.value)
    assert attempts["count"] == 2


def test_circuit_breaker_closes_again_after_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the reset window passes, a successful call closes the breaker."""
    state = {"fail": True, "attempts": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        state["attempts"] += 1
        if state["fail"]:
            raise urllib.error.URLError("down")
        return _FakeResponse(_OK_BODY)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = _local_provider(
        max_retries=0, circuit_breaker_failure_threshold=1, circuit_breaker_reset_seconds=0.01
    )
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")
    state["fail"] = False
    time.sleep(0.02)
    assert provider.embed_text("hello") == (0.1, 0.2, 0.3)


def test_residency_gate_denies_remote_provider_without_global_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-local endpoint is denied before any network call unless residency is global."""
    attempts = {"count": 0}

    def fake_urlopen(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        attempts["count"] += 1
        return _FakeResponse(_OK_BODY)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = ArcEmbeddingProvider(base_url="https://api.example.com", retry_backoff_seconds=0.0)
    for residency in (None, "in-region", "IN-REGION", "unknown"):
        with pytest.raises(EmbeddingProviderError) as excinfo:
            provider.embed_text("hello", embedding_residency=residency)
        assert "residency gate" in str(excinfo.value)
    assert attempts["count"] == 0
    assert provider.embed_text("hello", embedding_residency="global") == (0.1, 0.2, 0.3)
    assert attempts["count"] == 1


def test_local_provider_is_allowed_without_residency(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loopback provider needs no residency argument."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _FakeResponse(_OK_BODY))
    assert _local_provider().embed_text("hello") == (0.1, 0.2, 0.3)


def test_embed_text_rejects_blank_text() -> None:
    """Blank text fails with ValueError before any network call."""
    provider = _local_provider()
    with pytest.raises(ValueError):
        provider.embed_text("   ")
