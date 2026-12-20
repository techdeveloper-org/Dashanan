"""Shape A embedding wiring: write auto-index into Zone 6 + assemble query embedding."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from typing import Sequence

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import AppContext, build_app_context
from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.domain.ports import ZoneQuery

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT_ID = "tenant-a"


def _token(scope: str) -> str:
    """Sign one HS256 bearer token for the test host."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": _TENANT_ID,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _header(scope: str) -> dict[str, str]:
    """Return the Authorization header for one scope."""
    return {"Authorization": "Bearer " + _token(scope)}


class _FakeProvider:
    """Deterministic local provider double (4-dimensional vectors)."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed 4-d vector; text length steers one coordinate."""
        return (1.0, 0.0, 0.5, float(len(text) % 7))


class _FailingProvider:
    """Provider double that always fails like a downed endpoint."""

    model_id = "fake-embed-v1"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Raise the adapter's typed failure."""
        raise EmbeddingProviderError("endpoint down")


def _context(provider: object) -> AppContext:
    """Build a Shape A host context with the given embedding provider."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def _write(client: TestClient, text: str, zone_hint: str = "2-episodic") -> int:
    """POST one memory write and return its status code."""
    response = client.post(
        "/memory/write",
        json={
            "session_id": "embed-session",
            "content": {"text": text, "zone_hint": zone_hint},
            "provenance": {"source_type": "user_stated", "purpose": "embed-test"},
        },
        headers={**_header("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    return response.status_code


def test_write_indexes_item_into_zone6_when_provider_is_bound() -> None:
    """A successful write embeds the text and indexes it into the retrieval index."""
    ctx = _context(_FakeProvider())
    app = app_module.create_app(ctx)
    with TestClient(app) as client:
        assert _write(client, "The launch code is cobalt") == 202

    items = ctx.shape_a_retrieval_index.fetch(
        ZoneQuery(
            tenant_id=_TENANT_ID,
            task="launch code",
            query_embedding=[1.0, 0.0, 0.5, 1.0],
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert len(items) == 1
    assert "cobalt" in items[0].payload


def test_write_still_accepts_when_provider_is_down() -> None:
    """Provider failure degrades indexing only; the write itself stays accepted."""
    ctx = _context(_FailingProvider())
    app = app_module.create_app(ctx)
    with TestClient(app) as client:
        assert _write(client, "The launch code is cobalt") == 202
        assembled = client.post(
            "/context/assemble",
            json={"session_id": "embed-session", "task": "launch code", "token_budget": 512},
            headers=_header("context:read"),
        )
        assert assembled.status_code == 200
        assert assembled.json()["items"]


def test_no_provider_means_no_index_and_assemble_still_ok() -> None:
    """With no provider bound the write works and Zone 6 stays empty."""
    ctx = _context(None)
    app = app_module.create_app(ctx)
    with TestClient(app) as client:
        assert _write(client, "hello", zone_hint="working") == 202
        assembled = client.post(
            "/context/assemble",
            json={"session_id": "embed-session", "task": "hello", "token_budget": 512},
            headers={"Authorization": "Bearer " + _token("context:read")},
        )
        assert assembled.status_code == 200
    assert ctx.shape_a_retrieval_index.fetch(
        ZoneQuery(
            tenant_id=_TENANT_ID,
            task="hello",
            query_embedding=None,
            max_items=5,
            min_provenance_conf=0.0,
        )
    ) == []
