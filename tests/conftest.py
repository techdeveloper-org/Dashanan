"""Shared pytest fixtures: deterministic Redis auto-detection in tests."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _disable_redis_auto_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt out of Redis auto-detection unless a test explicitly enables it."""
    if "DASHANAN_REDIS_AUTO" not in os.environ:
        monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
