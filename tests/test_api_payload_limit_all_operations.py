"""Every body-accepting operation must honour the 413 body-size cap (spec contract).

Drift found by `scripts/api_drift_probe.py --full`: the app answered 413 on
POST /memory/write, but the OpenAPI document declared no 413 anywhere — and no test
exercised the cap on the other 9 body-accepting operations. The cap is a whole-app
middleware, so it applies to all of them equally.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context

_SPEC = Path(__file__).resolve().parents[1] / "docs" / "phase-1.5-api" / "openapi.yaml"
_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_METHODS = {"get", "post", "put", "patch", "delete"}


def _body_operations() -> list[tuple[str, str]]:
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    out: list[tuple[str, str]] = []
    for template, item in spec["paths"].items():
        for method, operation in item.items():
            if method in _METHODS and isinstance(operation, dict) and "requestBody" in operation:
                out.append((method.upper(), template))
    return out


def _concrete(path: str) -> str:
    return path.replace("{item_id}", "item-1").replace("{tenant_id}", "tenant-a").replace(
        "{zone}", "SEMANTIC"
    )


@pytest.mark.parametrize(("method", "template"), _body_operations())
def test_oversized_body_is_413_on_every_body_accepting_operation(
    monkeypatch: pytest.MonkeyPatch, method: str, template: str
) -> None:
    """An oversized body is rejected with 413 PAYLOAD_TOO_LARGE before auth/validation."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "64")
    app = create_app(
        build_app_context(
            tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
            jwt_signing_key=_JWT_KEY,
            postgres_pool=None,
        )
    )
    with TestClient(app) as client:
        response = client.request(
            method,
            _concrete(template),
            content=b"x" * 200,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_every_body_accepting_operation_declares_413() -> None:
    """The spec must document the 413 the middleware can always produce."""
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    missing: list[str] = []
    for template, item in spec["paths"].items():
        for method, operation in item.items():
            if method in _METHODS and isinstance(operation, dict) and "requestBody" in operation:
                codes = {str(code) for code in operation["responses"]}
                if "413" not in codes:
                    missing.append(f"{method.upper()} {template}")
    assert missing == [], missing


def test_payload_too_large_component_exists() -> None:
    spec: dict[str, Any] = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    responses = spec["components"]["responses"]
    assert "PayloadTooLarge" in responses, json.dumps(sorted(responses))


def test_schema_docs_are_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Security hardening: /docs, /redoc and /openapi.json are unauthenticated — off by default."""
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DASHANAN_API_DOCS", raising=False)
    app = create_app(
        build_app_context(
            tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
            jwt_signing_key=_JWT_KEY,
            postgres_pool=None,
        )
    )
    with TestClient(app) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path


def test_schema_docs_can_be_enabled_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    """DASHANAN_API_DOCS=1 opts in (local/dev only)."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DASHANAN_API_DOCS", "1")
    app = create_app(
        build_app_context(
            tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
            jwt_signing_key=_JWT_KEY,
            postgres_pool=None,
        )
    )
    with TestClient(app) as client:
        assert client.get("/openapi.json").status_code == 200
