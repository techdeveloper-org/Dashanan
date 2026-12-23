"""OpenSearch-backed Zone 6 lexical index adapter (Shape B, REST, stdlib only).

Implements ``LexicalIndexPort`` with one physical OpenSearch index per tenant
(ADR-008/ADR-013), configured with the project's BM25 parameters ``k1=1.5``
and ``b=0.75``. A small circuit breaker returns an empty lexical ranking when
the cluster is unavailable so hybrid retrieval can continue with vector-only
results (HLD 8.4).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from typing import Any

from dashanan.domain.lexical_doc import LexicalDoc


class OpenSearchIndexError(RuntimeError):
    """Typed failure from the OpenSearch HTTP adapter."""


logger = logging.getLogger(__name__)


class OpenSearchLexicalIndex:
    """``LexicalIndexPort`` backed by OpenSearch over HTTPS/HTTP."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 9200,
        username: str = "admin",
        password: str = "",
        *,
        scheme: str = "https",
        verify_tls: bool = True,
        timeout_seconds: float = 10.0,
        breaker_threshold: int = 5,
        breaker_reset_seconds: float = 30.0,
    ) -> None:
        """Configure the OpenSearch endpoint, basic auth and breaker."""
        if not host.strip():
            raise ValueError("OpenSearch host must not be blank")
        if port <= 0:
            raise ValueError("OpenSearch port must be positive")
        if not username.strip():
            raise ValueError("OpenSearch username must not be blank")
        if not password:
            raise ValueError("OpenSearch password must not be blank")
        if breaker_threshold <= 0:
            raise ValueError("breaker_threshold must be positive")
        self._base_url = f"{scheme}://{host}:{port}"
        credentials = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        self._auth_header = f"Basic {credentials}"
        self._ssl_context = (
            None if scheme != "https" or not verify_tls else ssl.create_default_context()
        )
        if scheme == "https" and not verify_tls:
            # Deliberate, loudly-logged opt-out for a self-signed local compose endpoint
            # (DASHANAN_OPENSEARCH_VERIFY_TLS=0). Built explicitly rather than through the
            # private `ssl._create_unverified_context()` helper so the posture is visible
            # and reviewable in one place.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            self._ssl_context = context
            logger.warning(
                "OpenSearch TLS certificate verification is DISABLED (verify_tls=False) — "
                "acceptable only for a self-signed local compose endpoint"
            )
        self._timeout = timeout_seconds
        self._breaker_threshold = breaker_threshold
        self._breaker_reset_seconds = breaker_reset_seconds
        self._lock = threading.RLock()
        self._failures = 0
        self._open_until = 0.0
        self._ensured: set[str] = set()

    @classmethod
    def from_settings(
        cls, settings: Any, *, verify_tls: bool = True, **kwargs: Any
    ) -> OpenSearchLexicalIndex:
        """Build from ``OpenSearchSettings``."""
        return cls(
            host=settings.host,
            port=settings.port,
            username=settings.username,
            password=settings.password,
            verify_tls=verify_tls,
            **kwargs,
        )

    @staticmethod
    def index_name(tenant_id: str) -> str:
        """Deterministic per-tenant physical index name."""
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be blank")
        digest = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:32]
        return f"dashanan_{digest}"

    @staticmethod
    def _doc_id(tenant_id: str, item_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"dashanan:{tenant_id}:{item_id}"))

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        allow_status: tuple[int, ...] = (),
    ) -> tuple[int, dict[str, Any] | None]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": self._auth_header,
        }
        request = urllib.request.Request(
            f"{self._base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            if self._ssl_context is not None:
                with urllib.request.urlopen(
                    request, timeout=self._timeout, context=self._ssl_context
                ) as response:
                    raw = response.read().decode("utf-8")
                    status = response.status
            else:
                with urllib.request.urlopen(
                    request, timeout=self._timeout
                ) as response:
                    raw = response.read().decode("utf-8")
                    status = response.status
        except urllib.error.HTTPError as exc:
            raw_error = ""
            try:
                raw_error = exc.read().decode("utf-8")
            except Exception:  # noqa: BLE001
                raw_error = ""
            if exc.code in allow_status:
                return exc.code, None
            if exc.code == 400 and "resource_already_exists_exception" in raw_error:
                return exc.code, None
            self._record_failure()
            raise OpenSearchIndexError(
                f"OpenSearch HTTP {exc.code} for {method} {path}"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            self._record_failure()
            raise OpenSearchIndexError(
                f"OpenSearch request failed for {method} {path}: {exc}"
            ) from exc
        self._record_success()
        return status, (json.loads(raw) if raw else None)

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

    def _ensure_index(self, tenant_id: str) -> str:
        name = self.index_name(tenant_id)
        with self._lock:
            if name in self._ensured:
                return name
        self._request(
            "PUT",
            f"/{name}",
            {
                "settings": {
                    "index": {
                        "similarity": {
                            "dashanan_bm25": {"type": "BM25", "k1": 1.5, "b": 0.75}
                        }
                    }
                },
                "mappings": {
                    "properties": {
                        "item_id": {"type": "keyword"},
                        "text": {"type": "text", "similarity": "dashanan_bm25"},
                        "source_zone": {"type": "keyword"},
                        "updated_at": {"type": "date"},
                    }
                },
            },
            allow_status=(400,),
        )
        with self._lock:
            self._ensured.add(name)
        return name

    def upsert(self, doc: LexicalDoc) -> None:
        """Index one document into the tenant's own OpenSearch index."""
        name = self._ensure_index(doc.tenant_id)
        self._request(
            "PUT",
            f"/{name}/_doc/{self._doc_id(doc.tenant_id, doc.item_id)}?refresh=wait_for",
            {
                "item_id": doc.item_id,
                "text": doc.text,
                "source_zone": doc.source_zone.value,
                "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
            },
        )

    def search(self, tenant_id: str, query_text: str, top_k: int) -> list[str]:
        """BM25 search inside one tenant's index; open breaker returns empty."""
        if not tenant_id.strip():
            raise ValueError("OpenSearchLexicalIndex.search requires a non-blank tenant_id")
        if not query_text.strip():
            raise ValueError("OpenSearchLexicalIndex.search requires non-blank query_text")
        if top_k <= 0:
            raise ValueError(f"OpenSearchLexicalIndex.search requires top_k > 0, got {top_k}")
        if self._breaker_open():
            return []
        name = self.index_name(tenant_id)
        try:
            status, response = self._request(
                "POST",
                f"/{name}/_search",
                {
                    "size": top_k,
                    "query": {"match": {"text": query_text}},
                    "_source": ["item_id", "updated_at"],
                },
                allow_status=(404,),
            )
        except OpenSearchIndexError:
            return []
        if status == 404 or not isinstance(response, dict):
            return []
        hits_wrapper = response.get("hits", {})
        hits = hits_wrapper.get("hits", []) if isinstance(hits_wrapper, dict) else []
        scored: list[tuple[float, float, str]] = []
        for hit in hits if isinstance(hits, list) else []:
            if not isinstance(hit, dict):
                continue
            source = hit.get("_source") or {}
            item_id = source.get("item_id") if isinstance(source, dict) else None
            if not isinstance(item_id, str) or not item_id:
                continue
            timestamp = 0.0
            raw_updated = source.get("updated_at") if isinstance(source, dict) else None
            if isinstance(raw_updated, str):
                try:
                    timestamp = datetime.fromisoformat(raw_updated).timestamp()
                except ValueError:
                    timestamp = 0.0
            try:
                score = float(hit.get("_score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            scored.append((score, timestamp, item_id))
        scored.sort(key=lambda triple: (-triple[0], -triple[1], triple[2]))
        return [item_id for _score, _ts, item_id in scored[:top_k]]

    def delete(self, tenant_id: str, item_id: str) -> None:
        """Delete one document from the tenant's index (idempotent)."""
        if not tenant_id.strip():
            raise ValueError("OpenSearchLexicalIndex.delete requires a non-blank tenant_id")
        name = self.index_name(tenant_id)
        self._request(
            "DELETE",
            f"/{name}/_doc/{self._doc_id(tenant_id, item_id)}?refresh=wait_for",
            allow_status=(404,),
        )

    def is_available(self) -> bool:
        """Probe cluster health; False on any transport/HTTP failure."""
        try:
            status, _body = self._request("GET", "/_cluster/health", allow_status=(404,))
        except OpenSearchIndexError:
            return False
        return status == 200
