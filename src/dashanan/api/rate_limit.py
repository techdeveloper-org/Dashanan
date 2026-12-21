"""Per-tenant write rate limiter for the API host (429 + Retry-After).

Reuses the domain token-bucket primitives (`TokenBucketConfig`,
`new_full_bucket`, `try_consume`). Each tenant gets one bucket; a request
that cannot spend a token is rejected before any store work.
"""

from __future__ import annotations

import math
import os
import threading
from datetime import UTC, datetime

from dashanan.domain.write_rate_limiter import (
    TokenBucketConfig,
    TokenBucketState,
    new_full_bucket,
    try_consume,
)

ENV_WRITE_RATE_CAPACITY = "DASHANAN_WRITE_RATE_CAPACITY"
ENV_WRITE_RATE_REFILL = "DASHANAN_WRITE_RATE_REFILL_PER_SECOND"
DEFAULT_WRITE_RATE_CAPACITY = 120.0
DEFAULT_WRITE_RATE_REFILL_PER_SECOND = 2.0
ENV_READ_RATE_CAPACITY = "DASHANAN_READ_RATE_CAPACITY"
ENV_READ_RATE_REFILL = "DASHANAN_READ_RATE_REFILL_PER_SECOND"
DEFAULT_READ_RATE_CAPACITY = 600.0
DEFAULT_READ_RATE_REFILL_PER_SECOND = 20.0


def write_rate_config_from_env() -> TokenBucketConfig:
    """Build the write rate-limit config from the environment (validated).

    Raises:
        ValueError: If a set variable is not a positive number.
    """
    capacity = _env_positive(ENV_WRITE_RATE_CAPACITY, DEFAULT_WRITE_RATE_CAPACITY)
    refill = _env_positive(ENV_WRITE_RATE_REFILL, DEFAULT_WRITE_RATE_REFILL_PER_SECOND)
    return TokenBucketConfig(capacity=capacity, refill_per_second=refill)


def _env_positive(name: str, default: float) -> float:
    """Read one positive float environment variable or return the default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive number, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


class WriteRateLimiter:
    """Per-tenant token buckets guarding write endpoints."""

    def __init__(self, config: TokenBucketConfig) -> None:
        """Create a limiter with the given bucket policy."""
        self._config = config
        self._buckets: dict[str, TokenBucketState] = {}
        self._lock = threading.Lock()

    def check(self, tenant_id: str) -> tuple[bool, float]:
        """Attempt to spend one write token for ``tenant_id``.

        Args:
            tenant_id: Tenant whose bucket is charged.

        Returns:
            tuple[bool, float]: ``(allowed, retry_after_seconds)``; retry_after
            is 0.0 when allowed, otherwise ceil of the seconds to earn one token.
        """
        now = datetime.now(UTC)
        with self._lock:
            state = self._buckets.get(tenant_id) or new_full_bucket(self._config, now)
            new_state, allowed = try_consume(state, self._config, now)
            self._buckets[tenant_id] = new_state
        if allowed:
            return True, 0.0
        retry_after = math.ceil(1.0 / self._config.refill_per_second)
        return False, float(max(1, retry_after))


def read_rate_config_from_env() -> TokenBucketConfig:
    """Build the read-path rate-limit config from the environment (validated)."""
    capacity = _env_positive(ENV_READ_RATE_CAPACITY, DEFAULT_READ_RATE_CAPACITY)
    refill = _env_positive(ENV_READ_RATE_REFILL, DEFAULT_READ_RATE_REFILL_PER_SECOND)
    return TokenBucketConfig(capacity=capacity, refill_per_second=refill)
