"""Install the optional hnswlib C++ backend, preferring the vendored wheel.

Order:
1. already importable -> nothing to do;
2. vendored wheel matching this Python/platform in ``vendor/wheels/`` -> pip install it;
3. ``pip install hnswlib>=0.8.0`` (needs a compiler such as MSVC Build Tools);
4. otherwise print the pure-Python HNSW fallback message and exit 0.

The pure-Python fallback inside ``dashanan.infrastructure.hnsw_vector_index``
keeps ``DASHANAN_VECTOR_BACKEND=hnsw``/``auto`` working when no wheel and no
compiler are available.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEEL_DIR = ROOT / "vendor" / "wheels"


def _already_installed() -> bool:
    """True when the hnswlib module imports."""
    try:
        return importlib.util.find_spec("hnswlib") is not None
    except Exception:  # noqa: BLE001
        return False


def _matching_wheel() -> Path | None:
    """Return the vendored wheel matching the interpreter's implementation tag."""
    tag = (
        f"cp{sys.version_info.major}{sys.version_info.minor}-"
        f"{sys.implementation.name}{sys.version_info.major}{sys.version_info.minor}-"
        f"{sysconfig.get_platform()}"
    )
    for wheel in sorted(WHEEL_DIR.glob("hnswlib-*.whl")) if WHEEL_DIR.is_dir() else []:
        if tag in wheel.name:
            return wheel
    return None


def main() -> int:
    """Attempt installation and report which path was taken."""
    if _already_installed():
        print("hnswlib is already installed")
        return 0
    wheel = _matching_wheel()
    if wheel is not None:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", str(wheel)],
            check=False,
        )
        if result.returncode == 0:
            print(f"installed vendored wheel {wheel.name}")
            return 0
        print("vendored wheel install failed; trying pip from source")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "hnswlib>=0.8.0"],
        check=False,
    )
    if result.returncode == 0:
        print("installed hnswlib from source")
        return 0
    print(
        "hnswlib could not be installed here; Dashanan uses its pure-Python HNSW "
        "fallback (or flat index) automatically. On Windows/Python 3.13 build with "
        "MSVC Build Tools or install vendor/wheels/hnswlib-0.8.0-cp313-cp313-win_amd64.whl"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
