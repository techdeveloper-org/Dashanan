"""AST layering fitness test: domain/ must not import infrastructure/ or api/."""

from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src" / "dashanan"
_FORBIDDEN_FOR_DOMAIN = ("dashanan.infrastructure", "dashanan.api", "dashanan.mcp")


def _imported_modules(path: Path) -> set[str]:
    """Return every module name imported by one Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = "." * node.level + module
            modules.add(module)
            for alias in node.names:
                modules.add(f"{module}.{alias.name}")
    return modules


def test_domain_files_never_import_infrastructure_api_or_mcp() -> None:
    """Layering rule: domain depends on nothing above it."""
    violations: list[str] = []
    domain_dir = _SRC / "domain"
    files = sorted(domain_dir.glob("*.py"))
    assert files, "domain package must contain modules"
    for path in files:
        for module in _imported_modules(path):
            if any(module == f or module.startswith(f + ".") for f in _FORBIDDEN_FOR_DOMAIN):
                violations.append(f"{path.name} imports {module}")
    assert violations == [], violations


def test_domain_files_never_import_application_or_other_layers() -> None:
    """No module under src/dashanan can live outside the declared four layers."""
    allowed = {"dashanan.domain", "dashanan.application", "dashanan.infrastructure", "dashanan.api", "dashanan.mcp"}
    top_level = {p.name for p in _SRC.iterdir() if p.is_dir() and not p.name.startswith("__")}
    unexpected = sorted(t for t in top_level if f"dashanan.{t}" not in allowed)
    assert unexpected == [], unexpected


def test_layer_dependency_direction_is_enforced_for_every_layer() -> None:
    """Inner layers never import outer layers (domain/application/infrastructure/api/mcp)."""
    rules = {
        "domain": ("application", "infrastructure", "api", "mcp"),
        "application": ("api", "mcp"),
        "infrastructure": ("api", "mcp"),
        "api": ("mcp",),
    }
    violations: list[str] = []
    for layer, banned in rules.items():
        for path in sorted((_SRC / layer).glob("*.py")):
            for module in _imported_modules(path):
                for outer in banned:
                    if module == f"dashanan.{outer}" or module.startswith(f"dashanan.{outer}."):
                        violations.append(f"{layer}/{path.name} imports {module}")
    assert violations == [], violations
