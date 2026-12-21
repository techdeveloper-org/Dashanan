"""Qdrant-backed Zone 6 vector index adapter (Shape B, REST API, stdlib only).

Implements ``VectorIndexPort`` with one physical Qdrant collection per tenant
(ADR-007/ADR-013): collection names are deterministic hashes of the tenant id,
so a search can never cross tenant partitions. A small circuit breaker turns
repeated transport failures into an open breaker that returns an empty vector
ranking, letting ``HybridRetrievalIndexRepository`` degrade to lexical-only
recall (HLD 8.4).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from typing import Any

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId


class QdrantIndexError(RuntimeError):
    """Typed failure from the Qdrant HTTP adapter."""


class QdrantVectorIndex:
    """``VectorIndexPort`` backed by a Qdrant server over HTTP."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6333,
        api_key: str | None = None,
        *,
        scheme: str = "http",
        timeout_seconds: float = 5.0,
        breaker_threshold: int = 5,
        breaker_reset_seconds: float = 30.0,
    ) -> None:
        """Configure the Qdrant endpoint, API key and breaker."""
        if not host.strip():
            raise ValueError("Qdrant host must not be blank")
        if port <= 0:
            raise ValueError("Qdrant port must be positive")
        if breaker_threshold <= 0:
            raise ValueError("breaker_threshold must be positive")
        self._base_url = f"{scheme}://{host}:{port}"
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._breaker_threshold = breaker_threshold
        self._breaker_reset_seconds = breaker_reset_seconds
        self._lock = threading.RLock()
        self._failures = 0
        self._open_until = 0.0
        self._known_dimensions: dict[str, int] = {}

    @classmethod
    def from_settings(cls, settings: Any, **kwargs: Any) -> QdrantVectorIndex:
        """Build from ``QdrantSettings``."""
        return cls(
            host=settings.host,
            port=settings.port,
            api_key=settings.api_key,
            **kwargs,
        )

    @staticmethod
    def collection_name(tenant_id: str) -> str:
        """Deterministic per-tenant physical collection name (never a shared index)."""
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be blank")
        digest = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:32]
        return f"dashanan_{digest}"

    @staticmethod
    def _point_id(tenant_id: str, item_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"dashanan:{tenant_id}:{item_id}"))

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        allow_status: tuple[int, ...] = (),
    ) -> dict[str, Any] | None:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["api-key"] = self._api_key
        request = urllib.request.Request(
            f"{self._base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code in allow_status:
                return None
            self._record_failure()
            raise QdrantIndexError(f"Qdrant HTTP {exc.code} for {method} {path}") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            self._record_failure()
            raise QdrantIndexError(f"Qdrant request failed for {method} {path}: {exc}") from exc
        self._record_success()
        return json.loads(raw) if raw else {}

    def _record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self._breaker_threshold:
                self._open_until = time.monotonic() + self._breaker_reset_seconds

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def _breaker_open(self) -> bool:
        with self._lock:
            return time.monotonic() < self._open_until

    def _ensure_collection(self, tenant_id: str, dimension: int) -> str:
        name = self.collection_name(tenant_id)
        with self._lock:
            if self._known_dimensions.get(name) == dimension:
                return name
        existing = self._request("GET", f"/collections/{name}", allow_status=(404,))
        if existing is None:
            self._request(
                "PUT",
                f"/collections/{name}",
                {
                    "vectors": {"size": dimension, "distance": "Cosine"},
                },
            )
        else:
            result = existing.get("result", {}) if isinstance(existing, dict) else {}
            params = result.get("config", {}).get("params", {}) if isinstance(result, dict) else {}
            vectors = params.get("vectors") if isinstance(params, dict) else None
            size = vectors.get("size") if isinstance(vectors, dict) else None
            if isinstance(size, int) and size != dimension:
                raise ValueError(
                    f"Qdrant collection dimension mismatch: existing {size}, got {dimension}"
                )
        with self._lock:
            self._known_dimensions[name] = dimension
        return name

    def upsert(self, entry: VectorEntry) -> None:
        """Upsert one point into the tenant's own Qdrant collection."""
        name = self._ensure_collection(entry.tenant_id, len(entry.vector))
        payload: dict[str, Any] = {
            "item_id": entry.item_id,
            "source_zone": entry.source_zone.value,
            "model_id": entry.model_id,
            "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
        }
        self._request(
            "PUT",
            f"/collections/{name}/points?wait=true",
            {
                "points": [
                    {
                        "id": self._point_id(entry.tenant_id, entry.item_id),
                        "vector": list(entry.vector),
                        "payload": payload,
                    }
                ]
            },
        )

    def search(
        self, tenant_id: str, query_vector: tuple[float, ...], top_k: int
    ) -> list[str]:
        """Search only ``tenant_id``'s collection; open breaker degrades to empty."""
        if not tenant_id.strip():
            raise ValueError("QdrantVectorIndex.search requires a non-blank tenant_id")
        if not query_vector:
            raise ValueError("QdrantVectorIndex.search requires a non-empty query_vector")
        if top_k <= 0:
            raise ValueError(f"QdrantVectorIndex.search requires top_k > 0, got {top_k}")
        if self._breaker_open():
            return []
        name = self.collection_name(tenant_id)
        try:
            response = self._request(
                "POST",
                f"/collections/{name}/points/search",
                {
                    "vector": list(query_vector),
                    "limit": top_k,
                    "with_payload": ["item_id", "updated_at"],
                    "with_vector": False,
                },
                allow_status=(404,),
            )
        except QdrantIndexError:
            return []
        if response is None:
            return []
        points = response.get("result", []) if isinstance(response, dict) else []
        scored: list[tuple[float, float, str]] = []
        for point in points if isinstance(points, list) else []:
            if not isinstance(point, dict):
                continue
            payload = point.get("payload") or {}
            item_id = payload.get("item_id")
            if not isinstance(item_id, str) or not item_id:
                continue
            timestamp = 0.0
            raw_updated = payload.get("updated_at")
            if isinstance(raw_updated, str):
                try:
                    timestamp = datetime.fromisoformat(raw_updated).timestamp()
                except ValueError:
                    timestamp = 0.0
            try:
                score = float(point.get("score", 0.0))
            except (TypeError, ValueError):
                score = 0.0
            scored.append((score, timestamp, item_id))
        scored.sort(key=lambda triple: (-triple[0], -triple[1], triple[2]))
        return [item_id for _score, _ts, item_id in scored[:top_k]]

    def delete(self, tenant_id: str, item_id: str) -> None:
        """Delete one point from the tenant's collection (idempotent)."""
        if not tenant_id.strip():
            raise ValueError("QdrantVectorIndex.delete requires a non-blank tenant_id")
        name = self.collection_name(tenant_id)
        self._request(
            "POST",
            f"/collections/{name}/points/delete?wait=true",
            {"points": [self._point_id(tenant_id, item_id)]},
            allow_status=(404,),
        )

    def get_entry(self, tenant_id: str, item_id: str) -> VectorEntry | None:
        """Retrieve one stored entry (payload + vector) when present."""
        if not tenant_id.strip() or not item_id.strip():
            return None
        name = self.collection_name(tenant_id)
        try:
            response = self._request(
                "GET",
                f"/collections/{name}/points/{self._point_id(tenant_id, item_id)}"
                "?with_vector=true&with_payload=true",
                allow_status=(404,),
            )
        except QdrantIndexError:
            return None
        if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
            return None
        point = response["result"]
        payload = point.get("payload") or {}
        vector = point.get("vector")
        if not isinstance(vector, list) or not vector:
            return None
        model_id = str(payload.get("model_id") or "unknown")
        source_zone_raw = str(payload.get("source_zone") or "episodic")
        try:
            source_zone = ZoneId(source_zone_raw)
        except ValueError:
            source_zone = ZoneId.EPISODIC
        updated_at = None
        raw_updated = payload.get("updated_at")
        if isinstance(raw_updated, str):
            try:
                updated_at = datetime.fromisoformat(raw_updated)
            except ValueError:
                updated_at = None
        try:
            return VectorEntry(
                tenant_id=tenant_id,
                item_id=item_id,
                source_zone=source_zone,
                vector=tuple(float(value) for value in vector),
                model_id=model_id,
                updated_at=updated_at,
            )
        except ValueError:
            return None

    def is_available(self) -> bool:
        """Probe the Qdrant server; False on any transport/HTTP failure."""
        try:
            self._request("GET", "/collections")
        except QdrantIndexError:
            return False
        return True
