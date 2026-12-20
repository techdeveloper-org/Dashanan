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
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional, Sequence

from dashanan.domain.embedding_provider import EmbeddingProviderError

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
        api_key: Optional[str] = None,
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
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds
        self._api_key = api_key

    @property
    def model_id(self) -> str:
        """Identifier of the embedding model recorded with every vector."""
        return self._model

    @property
    def is_local(self) -> bool:
        """True when the endpoint host is loopback (satisfies in-region residency)."""
        host = urllib.parse.urlparse(self._base_url).hostname or ""
        return host in _LOCAL_HOSTS

    def embed_text(self, text: str) -> tuple[float, ...]:
        """Return one embedding vector for `text` via ``POST /v1/embeddings``.

        Args:
            text: Non-empty text to embed.

        Returns:
            tuple[float, ...]: The embedding vector.

        Raises:
            ValueError: If `text` is blank.
            EmbeddingProviderError: On transport, status or response-shape failure.
        """
        if not text or not text.strip():
            raise ValueError("embed_text requires non-empty text")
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

    def embed_texts(self, texts: Sequence[str]) -> Optional[Sequence[Sequence[float]]]:
        """Embed several texts one by one (the runner accepts a batch too; kept simple).

        Args:
            texts: Texts to embed.

        Returns:
            Optional[Sequence[Sequence[float]]]: One vector per input text.
        """
        return [self.embed_text(text) for text in texts]
