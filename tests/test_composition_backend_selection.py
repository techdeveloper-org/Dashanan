"""Composition-root backend selection branches (env-driven Shape-B wiring).

`build_app_context` picks the vector/lexical/cache backends from the environment. These
tests drive each documented selection branch with a dummy environment (no network calls
happen at construction time) plus the "Postgres settings missing" and "cache build fails"
fallbacks.
"""

from __future__ import annotations

import pytest

from dashanan.api import composition
from dashanan.api.composition import build_app_context
from dashanan.infrastructure.redis_assembled_context_cache import RedisAssembledContextCache

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _build(**kwargs: object):  # type: ignore[no-untyped-def]
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        **kwargs,  # type: ignore[arg-type]
    )


def test_environment_selects_the_qdrant_vector_and_opensearch_lexical_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DASHANAN_VECTOR_BACKEND=qdrant + DASHANAN_LEXICAL_BACKEND=opensearch build those adapters."""
    monkeypatch.setenv("DASHANAN_VECTOR_BACKEND", "qdrant")
    monkeypatch.setenv("DASHANAN_LEXICAL_BACKEND", "opensearch")
    monkeypatch.setenv("DASHANAN_QDRANT_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHANAN_QDRANT_PORT", "6333")
    monkeypatch.setenv("DASHANAN_OPENSEARCH_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHANAN_OPENSEARCH_PORT", "9200")
    monkeypatch.setenv("DASHANAN_OPENSEARCH_USERNAME", "u")
    monkeypatch.setenv("DASHANAN_OPENSEARCH_PASSWORD", "p")
    monkeypatch.setenv("DASHANAN_OPENSEARCH_VERIFY_TLS", "0")

    ctx = _build()  # constructs the Qdrant + OpenSearch adapters from the env settings
    assert ctx.shape_a_retrieval_index is not None
    assert ctx.postgres_available is False


def test_redis_url_env_builds_the_redis_l2_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """DASHANAN_REDIS_URL wires a RedisAssembledContextCache into the context."""
    monkeypatch.setenv("DASHANAN_REDIS_URL", "redis://127.0.0.1:1/0")
    ctx = _build()
    assert isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)


def test_no_redis_url_falls_back_to_the_in_process_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no Redis URL and auto-detection off, the in-process L1 cache is used."""
    monkeypatch.delenv("DASHANAN_REDIS_URL", raising=False)
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    ctx = _build()
    assert not isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)


def test_missing_postgres_settings_degrades_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A SettingsConfigurationError while building the pool is logged and the context still builds."""
    from dashanan.infrastructure.settings import SettingsConfigurationError

    def _raise(*_args: object, **_kwargs: object) -> object:
        raise SettingsConfigurationError("postgres env not configured")

    monkeypatch.setattr(composition.composition_root, "build_postgres_connection_pool", _raise)
    ctx = _build()
    assert ctx.postgres_available is False


def test_a_failing_redis_cache_construction_falls_back_to_the_in_process_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If constructing the Redis cache raises, the context falls back to the in-process cache."""
    monkeypatch.setenv("DASHANAN_REDIS_URL", "redis://127.0.0.1:1/0")

    def _raise(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("redis client exploded")

    monkeypatch.setattr(
        "dashanan.infrastructure.redis_assembled_context_cache.RedisAssembledContextCache", _raise
    )
    ctx = _build()
    assert not isinstance(ctx.assembled_context_cache, RedisAssembledContextCache)
