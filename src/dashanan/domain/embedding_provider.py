"""EmbeddingProvider port (ADR-015): the pluggable embedding boundary.

ADR-015 locks embeddings behind a port with three allowed adapter classes:
a local model, an HTTP API, or a host-supplied embedding on the request. The
port here is deliberately minimal -- one text in, one vector out, plus the
`model_id` every stored `VectorEntry` records (vectors from different models
are not comparable; changing the model is a full Zone 6 rebuild).
"""

from __future__ import annotations

from typing import Optional, Protocol, Sequence, runtime_checkable


class EmbeddingProviderError(Exception):
    """Raised by an EmbeddingProvider adapter when a vector cannot be produced.

    Callers treat this as a degraded-zone signal, never as a request failure:
    an unembeddable write is still stored (Zone 1/2 persistence does not
    depend on Zone 6), and an unembeddable query falls back to lexical
    retrieval.
    """


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Port every embedding adapter implements (ADR-015)."""

    @property
    def model_id(self) -> str:
        """Identifier of the embedding model, recorded with every vector."""
        ...

    def embed_text(self, text: str) -> Sequence[float]:
        """Return one embedding vector for `text`.

        Args:
            text: Non-empty text to embed.

        Returns:
            Sequence[float]: The embedding vector.

        Raises:
            ValueError: If `text` is empty or whitespace only.
            EmbeddingProviderError: If the provider cannot produce a vector.
        """
        ...

    def embed_texts(self, texts: Sequence[str]) -> Optional[Sequence[Sequence[float]]]:
        """Optional batch form; adapters may fall back to `embed_text` per item."""
        ...
