"""ArcEmbeddingProvider: ADR-015 local adapter over the intel-arc runner HTTP API.

One UDP-free, purely local HTTP call: ``POST <base_url>/v1/embeddings`` with
``{"model": <model>, "input": "<text>"}`` (OpenAI embeddings shape). The
intel-arc runner answers ``{"object":"list","data":[{"embedding":[...]}]}``;
the default model ``all-minilm-l6-v2`` returns a 384-dimensional vector.

Failure policy: every transport, status and shape problem becomes
``EmbeddingProviderError`` -- callers degrade (write without a Zone 6 vector,
query with lexical retrieval only) rather than failing the request.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Sequence

from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.domain.residency_gate import embedding_allowed

DEFAULT_ARC_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_ARC_EMBEDDING_MODEL = "all-minilm-l6-v2"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


class ArcEmbeddingProvider:
    """`EmbeddingProvider` adapter for the intel-arc-models-runner HTTP API."""

    def __init__(
        self,
        base_url: str = DEFAULT_ARC_BASE_URL,
        model: str = DEFAULT_ARC_EMBEDDING_MODEL,
        timeout_seconds: float = 20.0,
        api_key: str | None = None,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.05,
        circuit_breaker_failure_threshold: int = 5,
        circuit_breaker_reset_seconds: float = 30.0,
        cache_ttl_seconds: float = 300.0,
        cache_max_entries: int = 1024,
        expected_dimension: int | None = None,
        cosine_calibration: tuple[float, float] | None = None,
    ) -> None:
        """Bind the adapter to one runner base URL and embedding model.

        Args:
            base_url: Runner origin (``http://127.0.0.1:11434`` by default).
            model: Embedding model name served by the runner.
            timeout_seconds: Per-request timeout passed to urllib.
            api_key: Optional bearer token when the runner sets ``ARC_API_KEY``.
        """
        if not base_url.strip():
            raise ValueError("base_url must not be blank")
        if not model.strip():
            raise ValueError("model must not be blank")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be non-negative")
        if circuit_breaker_failure_threshold < 1:
            raise ValueError("circuit_breaker_failure_threshold must be at least 1")
        if circuit_breaker_reset_seconds <= 0:
            raise ValueError("circuit_breaker_reset_seconds must be positive")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds
        self._api_key = api_key
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff_seconds
        self._breaker_threshold = circuit_breaker_failure_threshold
        self._breaker_reset = circuit_breaker_reset_seconds
        self._breaker_failures = 0
        self._breaker_open_until = 0.0
        self._breaker_lock = threading.Lock()
        if cache_ttl_seconds < 0:
            raise ValueError("cache_ttl_seconds must be non-negative")
        if cache_max_entries < 1:
            raise ValueError("cache_max_entries must be at least 1")
        self._cache_ttl = cache_ttl_seconds
        self._cache_max = cache_max_entries
        self._cache: OrderedDict[tuple[str, str], tuple[float, tuple[float, ...]]] = OrderedDict()
        self._cache_lock = threading.Lock()
        if expected_dimension is not None and expected_dimension <= 0:
            raise ValueError("expected_dimension must be positive")
        self._expected_dimension = expected_dimension
        self._cosine_calibration = self._resolve_calibration(cosine_calibration)

    @property
    def model_id(self) -> str:
        """Identifier of the embedding model recorded with every vector."""
        return self._model

    @property
    def is_local(self) -> bool:
        """True when the endpoint host is loopback (satisfies in-region residency)."""
        host = urllib.parse.urlparse(self._base_url).hostname or ""
        return host in _LOCAL_HOSTS

    def embed_text(
        self,
        text: str,
        *,
        embedding_residency: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[float, ...]:
        """Return one embedding vector, using the L1 tenant cache when possible.

        The residency gate runs before every call (fail-closed). Cache hits
        (tenant_id + sha256(normalized text), TTL 300 s per HLD 12E) skip the
        transport entirely; misses retry ``max_retries`` times with backoff and
        open a circuit breaker after consecutive failures.
        """
        if not text or not text.strip():
            raise ValueError("embed_text requires non-empty text")
        if not embedding_allowed(provider=self, embedding_residency=embedding_residency):
            raise EmbeddingProviderError("residency gate denied outbound embedding call")
        cache_key = self._cache_key(text, tenant_id)
        if cache_key is not None:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached
        with self._breaker_lock:
            if time.monotonic() < self._breaker_open_until:
                raise EmbeddingProviderError("embedding provider circuit breaker is open")
        last_error: EmbeddingProviderError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                vector = self._request_vector(text)
            except EmbeddingProviderError as exc:
                last_error = exc
                if attempt < self._max_retries:
                    if self._retry_backoff:
                        time.sleep(self._retry_backoff * (2**attempt))
                    continue
                with self._breaker_lock:
                    self._breaker_failures += 1
                    if self._breaker_failures >= self._breaker_threshold:
                        self._breaker_open_until = time.monotonic() + self._breaker_reset
                raise
            if self._expected_dimension is not None and len(vector) != self._expected_dimension:
                raise EmbeddingProviderError(
                    f"embedding dimension mismatch: expected {self._expected_dimension}, "
                    f"got {len(vector)}"
                )
            with self._breaker_lock:
                self._breaker_failures = 0
                self._breaker_open_until = 0.0
            if cache_key is not None:
                self._cache_put(cache_key, vector)
            return vector
        raise last_error or EmbeddingProviderError("embedding request failed")

    def _cache_key(self, text: str, tenant_id: str | None) -> tuple[str, str] | None:
        """Build a tenant-prefixed cache key for one normalized text (HLD 12E)."""
        if tenant_id is None or self._cache_ttl <= 0:
            return None
        normalized = " ".join(text.split()).lower()
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return (tenant_id, digest)

    def _cache_get(self, key: tuple[str, str]) -> tuple[float, ...] | None:
        """Return a live cached vector, evicting an expired entry."""
        now = time.monotonic()
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            stored_at, vector = entry
            if now - stored_at > self._cache_ttl:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return vector

    def _cache_put(self, key: tuple[str, str], vector: tuple[float, ...]) -> None:
        """Store a vector and evict least-recently-used entries over capacity."""
        with self._cache_lock:
            self._cache[key] = (time.monotonic(), vector)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)

    def _resolve_calibration(
        self, explicit: tuple[float, float] | None
    ) -> tuple[float, float] | None:
        """Resolve cosine calibration: argument, then file, then env pair."""
        candidate: tuple[float, float] | None = explicit
        if candidate is None:
            file_path = os.environ.get("DASHANAN_EMBEDDING_CALIBRATION_FILE", "").strip()
            if file_path:
                try:
                    with open(file_path, encoding="utf-8") as handle:
                        data = json.load(handle)
                    entry = data.get(self._model) if isinstance(data, dict) else None
                    if isinstance(entry, dict) and "cos_min" in entry and "cos_max" in entry:
                        candidate = (float(entry["cos_min"]), float(entry["cos_max"]))
                except Exception:  # noqa: BLE001 -- optional calibration file
                    candidate = None
        if candidate is None:
            raw_min = os.environ.get("DASHANAN_EMBEDDING_COS_MIN", "").strip()
            raw_max = os.environ.get("DASHANAN_EMBEDDING_COS_MAX", "").strip()
            if raw_min and raw_max:
                candidate = (float(raw_min), float(raw_max))
        if candidate is None:
            return None
        cos_min, cos_max = candidate
        if not (-1.0 <= cos_min < cos_max <= 1.0):
            raise ValueError(
                f"cosine calibration must satisfy -1 <= cos_min < cos_max <= 1, got {candidate}"
            )
        return (float(cos_min), float(cos_max))

    @property
    def expected_dimension(self) -> int | None:
        """Expected embedding dimension, or None when unchecked."""
        return self._expected_dimension

    @property
    def cosine_calibration(self) -> tuple[float, float] | None:
        """Adapter-calibrated (cos_min, cos_max) for this model_id, or None."""
        return self._cosine_calibration

    @property
    def cos_min(self) -> float:
        """Calibrated 1st-percentile cosine (0.0 when uncalibrated)."""
        return self._cosine_calibration[0] if self._cosine_calibration else 0.0

    @property
    def cos_max(self) -> float:
        """Calibrated 99th-percentile cosine (1.0 when uncalibrated)."""
        return self._cosine_calibration[1] if self._cosine_calibration else 1.0

    @property
    def is_calibrated(self) -> bool:
        """True when explicit/measured cosine calibration is in effect."""
        return self._cosine_calibration is not None

    def _request_vector(self, text: str) -> tuple[float, ...]:
        """Perform one embedding request and parse its vector."""
        url = f"{self._base_url}/v1/embeddings"
        payload = json.dumps({"model": self._model, "input": text}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"content-type": "application/json"},
        )
        if self._api_key:
            request.add_header("Authorization", f"Bearer {self._api_key}")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8")
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
            raise EmbeddingProviderError(f"embedding request failed: {exc}") from exc
        try:
            data = json.loads(body)
            vector = data["data"][0]["embedding"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise EmbeddingProviderError(
                f"embedding response had an unexpected shape: {exc}"
            ) from exc
        if not isinstance(vector, list) or not vector:
            raise EmbeddingProviderError("embedding response carried an empty vector")
        try:
            return tuple(float(value) for value in vector)
        except (TypeError, ValueError) as exc:
            raise EmbeddingProviderError(
                f"embedding vector held a non-numeric element: {exc}"
            ) from exc

    def embed_texts(
        self, texts: Sequence[str], *, embedding_residency: str | None = None
    ) -> Sequence[Sequence[float]] | None:
        """Embed several texts one by one (the runner accepts a batch too; kept simple).

        Args:
            texts: Texts to embed.

        Returns:
            Optional[Sequence[Sequence[float]]]: One vector per input text.
        """
        return [self.embed_text(text, embedding_residency=embedding_residency) for text in texts]
