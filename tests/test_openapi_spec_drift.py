"""Spec-drift guard: the live FastAPI host and docs/phase-1.5-api/openapi.yaml must agree (G-10 closure).

Two directions are checked:
  1. every path+method declared in openapi.yaml is registered on the app, and
  2. every API route the app registers is declared in openapi.yaml.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_SPEC = yaml.safe_load(Path("docs/phase-1.5-api/openapi.yaml").read_text(encoding="utf-8"))
_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def _spec_operations() -> set[tuple[str, str]]:
    ops: set[tuple[str, str]] = set()
    for path, item in _SPEC["paths"].items():
        for method in item:
            if method in _HTTP_METHODS:
                ops.add((method.upper(), path))
    return ops


@pytest.fixture
def client() -> Iterator[TestClient]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client


def _app_operations(client: TestClient) -> set[tuple[str, str]]:
    ops: set[tuple[str, str]] = set()
    for route in client.app.routes:
        methods = getattr(route, "methods", None) or set()
        path = getattr(route, "path", "")
        if not getattr(route, "operation_id", None):
            continue  # FastAPI's own docs/openapi routes carry no operation_id
        for method in methods:
            if method.lower() in _HTTP_METHODS:
                ops.add((method.upper(), path))
    return ops


def test_every_spec_operation_exists_on_the_app(client: TestClient) -> None:
    """openapi.yaml must not advertise an operation the host does not implement."""
    missing = _spec_operations() - _app_operations(client)
    assert not missing, f"declared in openapi.yaml but not implemented: {sorted(missing)}"


def test_every_app_operation_is_declared_in_the_spec(client: TestClient) -> None:
    """The host must not expose an operation that openapi.yaml does not describe."""
    undeclared = _app_operations(client) - _spec_operations()
    assert not undeclared, f"implemented but undeclared in openapi.yaml: {sorted(undeclared)}"


def test_operation_ids_in_the_spec_are_unique_and_match_the_app(client: TestClient) -> None:
    """Every operationId in the spec appears exactly once on the app (no duplicate handlers)."""
    spec_ids = [
        op["operationId"]
        for item in _SPEC["paths"].values()
        for method, op in item.items()
        if method in _HTTP_METHODS
    ]
    assert len(spec_ids) == len(set(spec_ids)), "duplicate operationId in openapi.yaml"
    app_ids = {
        getattr(route, "operation_id", None)
        for route in client.app.routes
        if getattr(route, "operation_id", None)
    }
    assert set(spec_ids) == app_ids, sorted(set(spec_ids) ^ app_ids)


def test_spec_declares_a_response_for_every_operation() -> None:
    """Every operation declares at least one response code (no empty response maps)."""
    for path, item in _SPEC["paths"].items():
        for method, op in item.items():
            if method in _HTTP_METHODS:
                assert op.get("responses"), f"{method.upper()} {path} declares no responses"
