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

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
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
        self, text: str, *, embedding_residency: str | None = None
    ) -> tuple[float, ...]:
        """Return one embedding vector for `text` via ``POST /v1/embeddings``.

        The residency gate runs before every call (fail-closed): a non-local
        provider is allowed only when ``embedding_residency == "global"``.
        Transport and shape failures retry ``max_retries`` times with bounded
        exponential backoff, and consecutive failures open a circuit breaker.

        Args:
            text: Non-empty text to embed.
            embedding_residency: The tenant's recorded residency policy.

        Returns:
            tuple[float, ...]: The embedding vector.

        Raises:
            ValueError: If `text` is blank.
            EmbeddingProviderError: On gate denial, open breaker, transport,
                status or response-shape failure.
        """
        if not text or not text.strip():
            raise ValueError("embed_text requires non-empty text")
        if not embedding_allowed(provider=self, embedding_residency=embedding_residency):
            raise EmbeddingProviderError("residency gate denied outbound embedding call")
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
            with self._breaker_lock:
                self._breaker_failures = 0
                self._breaker_open_until = 0.0
            return vector
        raise last_error or EmbeddingProviderError("embedding request failed")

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
