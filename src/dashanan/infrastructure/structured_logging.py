"""Structured JSON logging configuration for CLI/API entry points."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import sys
from typing import Any, TextIO

_STANDARD_RECORD_FIELDS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "taskName",
    }
)


class JsonLogFormatter(logging.Formatter):
    """Render each log record as one JSON object including structured extras."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize timestamp, level, logger, message and extra fields."""
        payload: dict[str, Any] = {
            "timestamp": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_FIELDS or key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=True)


def configure_structured_logging(
    *,
    level: str | None = None,
    stream: TextIO | None = None,
    log_format: str | None = None,
) -> logging.Handler:
    """Install one structured handler on the root logger and return it."""
    resolved_level = (level or os.environ.get("DASHANAN_LOG_LEVEL", "INFO")).strip().upper()
    resolved_format = (
        log_format or os.environ.get("DASHANAN_LOG_FORMAT", "json")
    ).strip().lower()
    handler = logging.StreamHandler(stream or sys.stderr)
    if resolved_format == "json":
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, resolved_level, logging.INFO))
    return handler
