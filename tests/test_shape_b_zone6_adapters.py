"""Shape B Zone 6 adapters: Qdrant vector + OpenSearch lexical (unit + wiring)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

import pytest

from dashanan.domain.lexical_doc import LexicalDoc
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hybrid_retrieval_index_repository import (
    HybridRetrievalIndexRepository,
)
from dashanan.infrastructure.in_memory_lexical_index import InMemoryLexicalIndex
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantVectorIndex

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def read(self) -> bytes:
        return self._data


def _entry(tenant: str, item: str, vector: tuple[float, ...], updated: datetime | None = None) -> VectorEntry:
    return VectorEntry(
        tenant_id=tenant,
        item_id=item,
        source_zone=ZoneId.EPISODIC,
        vector=vector,
        model_id="m1",
        updated_at=updated or datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_qdrant_adapter_uses_per_tenant_collections_and_sorts_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, str | None]] = []

    def fake_urlopen(request: urllib.request.Request, timeout: float | None = None, **kwargs: Any) -> _FakeResponse:
        path = request.full_url.split("6333", 1)[1]
        calls.append((request.method, path, request.get_header("Api-key")))
        if request.method == "GET" and path.startswith("/collections/"):
            raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, io.BytesIO(b""))
        if request.method == "PUT" and "/points" not in path:
            return _FakeResponse({"result": True})
        if request.method == "PUT" and "/points" in path:
            return _FakeResponse({"result": {"status": "completed"}})
        if request.method == "POST" and path.endswith("/points/search"):
            return _FakeResponse(
                {
                    "result": [
                        {"score": 0.9, "payload": {"item_id": "b", "updated_at": "2026-01-01T00:00:00+00:00"}},
                        {"score": 0.9, "payload": {"item_id": "a", "updated_at": "2026-01-02T00:00:00+00:00"}},
                    ]
                }
            )
        if request.method == "POST" and "/points/delete" in path:
            return _FakeResponse({"result": {"status": "completed"}})
        raise AssertionError((request.method, path))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, api_key="k1")
    index.upsert(_entry("tenant-a", "item-1", (1.0, 0.0)))
    index.upsert(_entry("tenant-b", "item-2", (0.0, 1.0)))
    assert any(QdrantVectorIndex.collection_name("tenant-a") in path for _, path, _ in calls)
    assert any(QdrantVectorIndex.collection_name("tenant-b") in path for _, path, _ in calls)
    assert all(api_key == "k1" for _, _, api_key in calls)
    hits = index.search("tenant-a", (1.0, 0.0), 2)
    assert hits == ["a", "b"]
    index.delete("tenant-a", "item-1")
    assert any(path.endswith("/points/delete?wait=true") for _, path, _ in calls)
    assert QdrantVectorIndex.collection_name("tenant-a") != QdrantVectorIndex.collection_name("tenant-b")


def test_qdrant_adapter_breaker_returns_empty_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def fail_urlopen(request: urllib.request.Request, timeout: float | None = None, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, breaker_threshold=2)
    assert index.search("t1", (1.0, 0.0), 3) == []
    assert index.search("t1", (1.0, 0.0), 3) == []
    assert index.search("t1", (1.0, 0.0), 3) == []
    assert attempts == 2


def test_opensearch_adapter_uses_bm25_mapping_and_parses_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_urlopen(request: urllib.request.Request, timeout: float | None = None, **kwargs: Any) -> _FakeResponse:
        path = request.full_url.split("9200", 1)[1]
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        calls.append((request.method, path, body))
        if request.method == "PUT" and "_doc" not in path:
            return _FakeResponse({"acknowledged": True})
        if request.method == "PUT" and "_doc" in path:
            return _FakeResponse({"result": "created"})
        if request.method == "POST" and path.endswith("/_search"):
            return _FakeResponse(
                {
                    "hits": {
                        "hits": [
                            {"_score": 2.0, "_source": {"item_id": "x", "updated_at": "2026-01-01T00:00:00+00:00"}},
                            {"_score": 2.0, "_source": {"item_id": "y", "updated_at": "2026-01-02T00:00:00+00:00"}},
                        ]
                    }
                }
            )
        if request.method == "DELETE":
            return _FakeResponse({"result": "deleted"})
        raise AssertionError((request.method, path))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    index = OpenSearchLexicalIndex(
        host="127.0.0.1", port=9200, username="admin", password="pw", scheme="http"
    )
    doc = LexicalDoc(
        tenant_id="tenant-a",
        item_id="item-1",
        source_zone=ZoneId.EPISODIC,
        text="hello world",
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    index.upsert(doc)
    mapping = calls[0][2]
    assert mapping is not None
    assert mapping["settings"]["index"]["similarity"]["dashanan_bm25"]["k1"] == 1.5
    assert mapping["settings"]["index"]["similarity"]["dashanan_bm25"]["b"] == 0.75
    assert index.search("tenant-a", "hello", 2) == ["y", "x"]
    index.delete("tenant-a", "item-1")
    assert any(method == "DELETE" and "refresh=wait_for" in path for method, path, _ in calls)
    assert OpenSearchLexicalIndex.index_name("tenant-a") != OpenSearchLexicalIndex.index_name("tenant-b")


def test_opensearch_adapter_breaker_returns_empty_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def fail_urlopen(request: urllib.request.Request, timeout: float | None = None, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    index = OpenSearchLexicalIndex(
        host="127.0.0.1", port=9200, username="admin", password="pw", scheme="http", breaker_threshold=2
    )
    assert index.search("t1", "hello", 3) == []
    assert index.search("t1", "hello", 3) == []
    assert index.search("t1", "hello", 3) == []
    assert attempts == 2


def test_hybrid_repository_degrades_to_lexical_when_qdrant_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = False

    def fake_urlopen(request: urllib.request.Request, timeout: float | None = None, **kwargs: Any) -> Any:
        if failing:
            raise urllib.error.URLError("qdrant down")
        path = request.full_url.split("6333", 1)[1]
        if request.method == "GET" and path.startswith("/collections/"):
            raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, io.BytesIO(b""))
        return _FakeResponse({"result": True})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    lexical = InMemoryLexicalIndex()
    repo = HybridRetrievalIndexRepository(
        vector_index=QdrantVectorIndex(host="127.0.0.1", port=6333, breaker_threshold=2),
        lexical_index=lexical,
    )
    repo.index_item(
        tenant_id="t1",
        item_id="lex-1",
        source_zone=ZoneId.EPISODIC,
        text="offline lexical fallback note",
        vector=(1.0, 0.0),
        model_id="m1",
    )
    failing = True
    from dashanan.domain.ports import ZoneQuery

    hits = repo.fetch(
        ZoneQuery(
            tenant_id="t1",
            task="lexical fallback",
            query_embedding=(1.0, 0.0),
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert [item.item_id for item in hits] == ["lex-1"]
