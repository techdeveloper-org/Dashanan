"""Spec-drift fitness: every scoped operation must declare 401 AND 403.

Found by scripts/api_drift_probe.py: the app answers 403 (scope not granted for this
operation) on every scoped route, but 5 operations declared only 401 and 7 more declared
neither 403 — a client generated from the spec had no way to know 403 was possible.
"""

from __future__ import annotations

from pathlib import Path

import yaml

_SPEC = Path(__file__).resolve().parents[1] / "docs" / "phase-1.5-api" / "openapi.yaml"
_OPEN_PATHS = {"/healthz", "/readyz"}
_METHODS = {"get", "post", "put", "patch", "delete"}


def _operations() -> list[tuple[str, str, dict[str, object]]]:
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    out: list[tuple[str, str, dict[str, object]]] = []
    for template, item in spec["paths"].items():
        for method, operation in item.items():
            if method in _METHODS and isinstance(operation, dict) and "responses" in operation:
                out.append((method.upper(), template, operation))
    return out


def test_every_scoped_operation_declares_401_and_403() -> None:
    """A route guarded by `security` must document both auth failure (401) and scope failure (403)."""
    offenders = []
    for method, template, operation in _operations():
        if template in _OPEN_PATHS or "security" not in operation:
            continue
        codes = {str(code) for code in operation["responses"]}
        missing = {"401", "403"} - codes
        if missing:
            offenders.append(f"{method} {template} missing {sorted(missing)}")
    assert offenders == [], offenders


def test_forbidden_response_component_exists() -> None:
    """The shared Forbidden response component must exist and carry the INSUFFICIENT_SCOPE code."""
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    responses = spec["components"]["responses"]
    assert "Forbidden" in responses
    body = yaml.safe_dump(responses["Forbidden"]).lower()
    assert "scope" in body  # the description names the insufficient-scope case
    assert "ErrorResponse" in yaml.safe_dump(responses["Forbidden"])
