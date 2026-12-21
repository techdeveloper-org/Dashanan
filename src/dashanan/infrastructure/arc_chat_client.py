"""ArcChatClient: Dashanan's optional chat-completions adapter over intel-arc.

Sends OpenAI-shaped `POST <base_url>/v1/chat/completions` requests to the local
intel-arc runner (Arc GPU/NPU/CPU). Dashanan itself stays device-agnostic: no
GPU/NPU code lives here, only HTTP. The same fail-closed residency gate as the
embedding provider runs before every call: a non-local endpoint is refused for
tenants whose policy is not `global`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Any

from dashanan.domain.exceptions import DashananError
from dashanan.domain.residency_gate import embedding_allowed

DEFAULT_ARC_CHAT_MODEL = "qwen-2.5-coder-3b"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


class ArcChatError(DashananError):
    """Typed failure from the intel-arc chat-completions endpoint."""


class ArcChatClient:
    """Minimal chat-completions client for the intel-arc runner HTTP API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = DEFAULT_ARC_CHAT_MODEL,
        timeout_seconds: float = 120.0,
        api_key: str | None = None,
    ) -> None:
        """Bind the client to one runner origin and default model."""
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
        """Default chat model id."""
        return self._model

    @property
    def is_local(self) -> bool:
        """True when the endpoint host is loopback (satisfies in-region residency)."""
        host = urllib.parse.urlparse(self._base_url).hostname or ""
        return host in _LOCAL_HOSTS

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 256,
        embedding_residency: str | None = None,
    ) -> str:
        """Return the assistant message text for ``messages``.

        Raises:
            ArcChatError: On residency denial, transport/status failure or an
                unexpected response shape.
        """
        if not embedding_allowed(provider=self, embedding_residency=embedding_residency):
            raise ArcChatError("residency gate denied outbound chat completion call")
        payload = json.dumps(
            {
                "model": model or self._model,
                "messages": [dict(message) for message in messages],
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        ).encode("utf-8")
        headers = {"content-type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(
            f"{self._base_url}/v1/chat/completions",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8")
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
            raise ArcChatError(f"chat completion request failed: {exc}") from exc
        try:
            data = json.loads(body)
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ArcChatError(f"chat completion response had unexpected shape: {exc}") from exc
        return str(content)
