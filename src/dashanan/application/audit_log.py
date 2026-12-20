"""Structured audit log with hashed actor identifiers (CERT-In style).

Each entry carries timestamp, route/tool, hashed actor and outcome. PII is
never written raw: the actor string (tenant id, bearer token) and any value
passed through `hash_value` become a salted SHA-256 prefix. Entries go to the
`dashanan.audit` logger and, when `DASHANAN_AUDIT_LOG` is set, to a JSON-lines
file appended under a process-wide lock.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger("dashanan.audit")
_WRITE_LOCK = threading.Lock()


class AuditLogger:
    """Append-only audit sink with hashed actor identities."""

    def __init__(self, path: str | None = None, salt: str = "") -> None:
        """Create a logger.

        Args:
            path: Optional JSON-lines file path; None keeps logging only.
            salt: Optional salt mixed into every hash.
        """
        self._path = Path(path) if path else None
        self._salt = salt.encode("utf-8")
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    def hash_value(self, value: str) -> str:
        """Return a 16-char salted SHA-256 hex prefix of one value."""
        digest = hashlib.sha256(self._salt + value.encode("utf-8")).hexdigest()
        return digest[:16]

    def record(self, *, route: str, actor: str, outcome: str, **fields: Any) -> dict[str, Any]:
        """Write one audit entry and return it.

        Args:
            route: Tool name or HTTP route.
            actor: Raw actor identity (tenant id, token) - hashed before write.
            outcome: Short outcome token such as ``ok``, ``error``, ``denied``.
            **fields: Extra JSON-safe metadata; values are never hashed here
                (callers pass non-PII only).

        Returns:
            dict[str, Any]: The entry written.
        """
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "route": route,
            "actor": self.hash_value(actor),
            "outcome": outcome,
        }
        for key, value in fields.items():
            entry[key] = value
        if self._path is not None:
            line = json.dumps(entry, ensure_ascii=True, separators=(",", ":"))
            with _WRITE_LOCK, self._path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
        _LOGGER.info("audit", extra={"audit": entry})
        return entry


def audit_logger_from_env() -> AuditLogger:
    """Build an AuditLogger from ``DASHANAN_AUDIT_LOG`` / ``DASHANAN_AUDIT_SALT``."""
    return AuditLogger(
        path=os.environ.get("DASHANAN_AUDIT_LOG", "").strip() or None,
        salt=os.environ.get("DASHANAN_AUDIT_SALT", "").strip(),
    )
