"""Tests for ArcEmbeddingProvider (ADR-015 local adapter over intel-arc).

Uses a tiny in-process HTTP server to pin the wire contract, transport failure
handling and response-shape validation without any real network access.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dashanan.domain.embedding_provider import EmbeddingProviderError
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider


class _Handler(BaseHTTPRequestHandler):
    """Fake embeddings endpoint: mode controls the response."""

    mode = "ok"

    def log_message(self, format: str, *args: object) -> None:
        """Silence request logs during tests."""
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if self.mode == "ok":
            payload = {"object": "list", "data": [{"embedding": [0.5, -0.25, 0.125]}]}
            data = json.dumps(payload).encode("utf-8")
            self.send_response(200)
        elif self.mode == "http_error":
            data = b"boom"
            self.send_response(500)
        elif self.mode == "garbage":
            data = b"not json"
            self.send_response(200)
        else:
            data = json.dumps({"object": "list", "data": []}).encode("utf-8")
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def fake_server() -> tuple[str, type[_Handler]]:
    """Start the fake endpoint and yield (base_url, handler_class)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", _Handler
    finally:
        server.shutdown()
        server.server_close()


def test_embed_text_returns_float_tuple(fake_server: tuple[str, type[_Handler]]) -> None:
    """Happy path: OpenAI-shaped response becomes a tuple of floats."""
    base_url, handler = fake_server
    handler.mode = "ok"
    provider = ArcEmbeddingProvider(base_url=base_url, model="all-minilm-l6-v2")

    vector = provider.embed_text("hello world")

    assert vector == (0.5, -0.25, 0.125)
    assert provider.model_id == "all-minilm-l6-v2"


def test_embed_text_raises_provider_error_on_http_failure(fake_server: tuple[str, type[_Handler]]) -> None:
    """A non-200 answer becomes EmbeddingProviderError, not a bare exception."""
    base_url, handler = fake_server
    handler.mode = "http_error"
    provider = ArcEmbeddingProvider(base_url=base_url)
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")


def test_embed_text_raises_provider_error_on_malformed_body(fake_server: tuple[str, type[_Handler]]) -> None:
    """A non-JSON body becomes EmbeddingProviderError."""
    base_url, handler = fake_server
    handler.mode = "garbage"
    provider = ArcEmbeddingProvider(base_url=base_url)
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")


def test_embed_text_raises_provider_error_on_empty_data(fake_server: tuple[str, type[_Handler]]) -> None:
    """An empty data array becomes EmbeddingProviderError."""
    base_url, handler = fake_server
    handler.mode = "empty"
    provider = ArcEmbeddingProvider(base_url=base_url)
    with pytest.raises(EmbeddingProviderError):
        provider.embed_text("hello")


def test_embed_text_rejects_blank_text() -> None:
    """A blank input is rejected before any HTTP call."""
    provider = ArcEmbeddingProvider()
    with pytest.raises(ValueError):
        provider.embed_text("   ")


def test_is_local_reports_loopback_hosts() -> None:
    """Loopback base URLs satisfy the local residency gate; remote ones do not."""
    assert ArcEmbeddingProvider(base_url="http://127.0.0.1:11434").is_local is True
    assert ArcEmbeddingProvider(base_url="http://localhost:11434").is_local is True
    assert ArcEmbeddingProvider(base_url="https://api.example.com").is_local is False
