"""Regenerate ``sbom.json`` (CycloneDX 1.5) from the installed runtime dependency closure.

Why this exists: the committed ``sbom.json`` was a hand-written placeholder created when
``pyproject.toml`` declared zero runtime dependencies (see the long comment block above
``dependencies`` in ``pyproject.toml``). It still said ``components: []`` and version
``0.1.0`` long after the project gained six runtime dependencies, so the SBOM carried
0% of the real dependency inventory.

This script walks the dependency closure of the project's own runtime dependencies
(``importlib.metadata`` only -- no network, stdlib only), and writes a CycloneDX 1.5
document with one component per resolved package and a dependency edge from the
application to each direct dependency. Re-run it whenever ``pyproject.toml`` changes.

Usage:
    python scripts/generate_sbom.py [--output sbom.json]
"""

from __future__ import annotations

import argparse
import json
import uuid
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _runtime_roots() -> list[tuple[str, tuple[str, ...]]]:
    """Read the project's declared runtime dependencies from pyproject.toml.

    Returns ``(distribution-name, extras)`` pairs, e.g. ``("psycopg", ("pool",))``
    for the ``psycopg[pool]>=3.2,<4.0`` requirement -- the extras matter because
    ``importlib.metadata`` only exposes an extra's dependencies when the marker is
    evaluated with that extra selected.
    """
    lines = (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("dependencies = ["))
    roots: list[tuple[str, tuple[str, ...]]] = []
    for raw in lines[start + 1 :]:
        if raw.strip().startswith("]"):
            break
        raw = raw.strip().strip(",").strip().strip('"').strip("'")
        if not raw or raw.startswith("#"):
            continue
        name_part = raw.split(";", 1)[0]
        extras: tuple[str, ...] = ()
        if "[" in name_part and "]" in name_part:
            extras = tuple(
                e.strip() for e in name_part.split("[", 1)[1].split("]", 1)[0].split(",") if e.strip()
            )
            name_part = name_part.split("[", 1)[0]
        name = name_part.split(">", 1)[0].split("<", 1)[0].split("=", 1)[0].strip()
        if name:
            roots.append((name, extras))
    return roots


def _project_version() -> str:
    """Return the project version from VERSION (falling back to pyproject)."""
    v = ROOT / "VERSION"
    if v.exists():
        return v.read_text(encoding="utf-8").strip()
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip().startswith("version ="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return "0.0.0"


def _closure(roots: list[tuple[str, tuple[str, ...]]]) -> dict[str, str]:
    """Return {canonical-name: version} for the transitive closure of ``roots``."""
    from packaging.requirements import Requirement

    seen: dict[str, str] = {}
    stack: list[tuple[str, tuple[str, ...]]] = list(roots)
    while stack:
        name, extras = stack.pop()
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            continue
        key = dist.metadata["Name"].lower().replace("_", "-")
        if key not in seen:
            seen[key] = dist.version
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker is not None:
                wanted = {""} | set(extras)
                if not any(req.marker.evaluate({"extra": e}) for e in wanted):
                    continue
            stack.append((req.name, tuple(sorted(req.extras))))
    return seen


def main() -> None:
    """Write the CycloneDX 1.5 SBOM to ``--output`` (default ``sbom.json``)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "sbom.json"))
    args = parser.parse_args()

    roots = _runtime_roots()
    closure = _closure(roots)
    version = _project_version()
    direct = {r[0].lower().replace("_", "-") for r in roots}

    components: list[dict[str, Any]] = []
    for name, ver in sorted(closure.items()):
        components.append(
            {
                "type": "library",
                "bom-ref": f"pkg:pypi/{name}@{ver}",
                "name": name,
                "version": ver,
                "purl": f"pkg:pypi/{name}@{ver}",
                "scope": "required" if name in direct else "optional",
            }
        )

    depends_on = [
        f"pkg:pypi/{n}@{closure[n]}" for n in sorted(direct) if n in closure
    ]

    doc: dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": [
                {
                    "vendor": "dashanan",
                    "name": "generate_sbom.py",
                    "version": "1.0.0",
                }
            ],
            "component": {
                "type": "library",
                "bom-ref": f"pkg:pypi/dashanan@{version}",
                "name": "dashanan",
                "version": version,
                "description": (
                    "Dashanan - multi-zone memory system for AI hosts. Memory "
                    "Orchestrator core facade and unified context-assembly API."
                ),
                "licenses": [{"license": {"id": "MIT"}}],
                "purl": f"pkg:pypi/dashanan@{version}",
            },
        },
        "components": components,
        "dependencies": [
            {"ref": f"pkg:pypi/dashanan@{version}", "dependsOn": depends_on}
        ],
    }

    out = Path(args.output)
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {out} -- {len(components)} components "
        f"({len(depends_on)} direct) for dashanan {version}"
    )


if __name__ == "__main__":
    main()
