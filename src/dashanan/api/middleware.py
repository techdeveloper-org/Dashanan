"""ASGI middlewares for the Dashanan API (Phase 5 hardening).

`BodySizeLimitMiddleware` enforces a request-body cap before FastAPI parses
anything: a request whose declared `Content-Length` exceeds the limit is
rejected immediately, and a chunked request is counted as it streams in.
Oversized requests receive `413 PAYLOAD_TOO_LARGE` in the same ErrorResponse
envelope every other error uses (`api.app._error`).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

DEFAULT_MAX_BODY_BYTES = 1_048_576
ENV_MAX_BODY_BYTES = "DASHANAN_MAX_BODY_BYTES"


def max_body_bytes_from_env() -> int:
    """Return the configured body cap (default 1 MiB).

    Raises:
        ValueError: If the variable is set but not a positive integer.
    """
    raw = os.environ.get(ENV_MAX_BODY_BYTES, "").strip()
    if not raw:
        return DEFAULT_MAX_BODY_BYTES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"{ENV_MAX_BODY_BYTES} must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise ValueError(f"{ENV_MAX_BODY_BYTES} must be positive, got {value}")
    return value


def _payload_too_large_body(limit: int) -> bytes:
    """Serialize the 413 ErrorResponse envelope bytes."""
    envelope: dict[str, Any] = {
        "error": {
            "code": "PAYLOAD_TOO_LARGE",
            "message": f"request body exceeds the {limit}-byte limit",
            "trace_id": str(uuid.uuid4()),
        },
        "timestamp": datetime.now(UTC).isoformat(),
    }
    return json.dumps(envelope).encode("utf-8")


class BodySizeLimitMiddleware:
    """Pure-ASGI request-body cap enforcing 413 on oversized payloads."""

    def __init__(self, app: Callable[..., Awaitable[None]], max_body_bytes: int) -> None:
        if max_body_bytes <= 0:
            raise ValueError(f"max_body_bytes must be positive, got {max_body_bytes}")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Guard one ASGI request."""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        declared = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    declared = int(value.decode("ascii"))
                except (ValueError, UnicodeDecodeError):
                    declared = None
                break
        if declared is not None and declared > self.max_body_bytes:
            await self._send_413(send)
            return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                break
            chunk = message.get("body", b"") or b""
            total += len(chunk)
            if total > self.max_body_bytes:
                await self._send_413(send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        delivered = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        started = False
        original_send = send

        async def tracking_send(message: dict[str, Any]) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await original_send(message)

        try:
            await self.app(scope, replay_receive, tracking_send)
        except RecursionError:
            if not started:
                await self._send_error(
                    original_send,
                    400,
                    "INVALID_JSON",
                    "request JSON nesting exceeds the maximum supported depth",
                )

    async def _send_413(self, send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        """Emit the 413 JSON response without touching the wrapped app."""
        await self._send_error(
            send,
            413,
            "PAYLOAD_TOO_LARGE",
            f"request body exceeds the {self.max_body_bytes}-byte limit",
        )

    async def _send_error(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status: int,
        code: str,
        message: str,
    ) -> None:
        """Emit a JSON error envelope on the raw ASGI send callable."""
        envelope = {
            "error": {"code": code, "message": message, "trace_id": str(uuid.uuid4())},
            "timestamp": datetime.now(UTC).isoformat(),
        }
        body = json.dumps(envelope).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class AuditMiddleware:
    """CERT-In style audit log for HTTP routes: timestamp, route, hashed actor, outcome."""

    def __init__(self, app: Any, audit_logger: Any) -> None:
        self.app = app
        self.audit_logger = audit_logger

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        status = {"code": 500}
        actor = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"authorization":
                actor = value.decode("latin-1")
                break

        async def capturing_send(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status["code"] = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, capturing_send)
        finally:
            self.audit_logger.record(
                route=f"{scope.get('method', '?')} {scope.get('path', '/')}",
                actor=actor or "anonymous",
                outcome=str(status["code"]),
            )


class MetricsMiddleware:
    """Record HTTP request counts and latency histograms in MetricsRegistry."""

    def __init__(self, app: Any, registry: Any) -> None:
        self.app = app
        self.registry = registry

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {"code": 500}

        async def capturing_send(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status["code"] = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, capturing_send)
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            route = getattr(scope.get("route"), "path", None) or scope.get("path", "/")
            self.registry.observe_request(
                str(scope.get("method", "GET")), str(route), status["code"], duration_ms
            )


_SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
)


class SecurityHeadersMiddleware:
    """Attach baseline security headers to every HTTP response."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def adding_send(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {key.lower() for key, _ in headers}
                for key, value in _SECURITY_HEADERS:
                    if key not in existing:
                        headers.append((key, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, adding_send)
