"""Calibrate Zone 2 f_cap from persisted access-count telemetry (HLD OAQ-20).

Usage:
    python scripts/calibrate_f_cap.py --db C:/path/shape_a.db [--tenant ID]

Reads the SQLite Shape A database (episode_access rows written by
`SqliteEpisodicRepository.record_access`) and prints the measured access-count
distribution and the suggested f_cap (max(1, ceil(p95))). The suggestion is
applied by the operator via PUT /zones/2-episodic/config or the
DASHANAN_EPISODIC_F_CAP environment variable; this script never mutates the
database or the API configuration.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dashanan.domain.f_cap_calibration import calibrate_f_cap
from dashanan.infrastructure.sqlite_shape_a import SqliteEpisodicRepository
from dashanan.infrastructure.system_clock import SystemClock


def build_report(db_path: str, tenant: str | None = None) -> dict[str, object]:
    """Return the calibration report for one tenant or all tenants."""
    repository = SqliteEpisodicRepository(db_path, clock=SystemClock())
    tenants = [tenant] if tenant else sorted(repository.tenants())
    report = {
        name: calibrate_f_cap(repository.access_count_sample(name)) for name in tenants
    }
    return {
        "db": db_path,
        "tenants": report,
        "apply_hint": (
            "PUT /zones/2-episodic/config with f_cap=<suggested_f_cap> or set "
            "DASHANAN_EPISODIC_F_CAP=<suggested_f_cap>"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: parse args, print the JSON calibration report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Path to the Shape A SQLite file")
    parser.add_argument("--tenant", default=None, help="Tenant id (default: all tenants)")
    args = parser.parse_args(argv)
    if not os.path.exists(args.db):
        print(f"database not found: {args.db}", file=sys.stderr)
        return 2
    print(json.dumps(build_report(args.db, args.tenant), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
