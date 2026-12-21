"""Install the optional hnswlib C++ backend, preferring a vendored wheel.

Order:
1. already importable -> nothing to do;
2. a vendored wheel compatible with this interpreter/platform in
   ``vendor/wheels/`` (or ``HNSWLIB_WHEEL_DIR``) -> pip install it;
3. ``pip install hnswlib>=0.8.0`` (builds from source; needs MSVC Build Tools
   on Windows, Xcode CLT on macOS, or GCC/Clang and Python headers on Linux);
4. otherwise print the pure-Python HNSW fallback message and exit 0.

``--status`` prints the runtime backend information as JSON and exits 0.
The pure-Python fallback inside ``dashanan.infrastructure.hnsw_vector_index``
keeps ``DASHANAN_VECTOR_BACKEND=hnsw``/``auto`` working when no wheel and no
compiler are available; parity tests cover both paths.
"""

from __future__ import annotations

import importlib.util
import json
import os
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


def _wheel_dir() -> Path:
    """Return the configured wheelhouse directory."""
    configured = os.environ.get("HNSWLIB_WHEEL_DIR", "").strip()
    return Path(configured) if configured else WHEEL_DIR


def _platform_compatible(platform: str) -> bool:
    """Return True when a wheel's platform tag can install on this machine."""
    current = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    if platform == "any" or platform == current:
        return True
    current_arch = current.rsplit("_", 1)[-1]
    if current.startswith("win"):
        return platform.startswith("win") and platform.endswith(current_arch)
    if current.startswith("linux"):
        if platform.startswith("linux") and platform.endswith(current_arch):
            return True
        return (
            (platform.startswith("manylinux") or platform.startswith("musllinux"))
            and platform.endswith(current_arch)
        )
    if current.startswith("macosx"):
        current_version = current.split("_")[1] if "_" in current else ""
        return (
            platform.startswith("macosx")
            and platform.endswith(current_arch)
            and current_version in platform
        )
    return False


def _wheel_compatible(filename: str) -> bool:
    """Check one wheel filename against this interpreter's Python/ABI/platform."""
    if not filename.endswith(".whl"):
        return False
    parts = filename[:-4].split("-")
    if len(parts) != 5:
        return False
    _name, _version, python_tag, abi_tag, platform_tag = parts
    major, minor = sys.version_info.major, sys.version_info.minor
    python_tags = python_tag.split(".")
    abi_tags = abi_tag.split(".")
    platform_tags = platform_tag.split(".")
    python_ok = bool(
        {f"cp{major}{minor}", f"py{major}", f"py{major}{minor}", "py3"}
        & set(python_tags)
    )
    abi_ok = bool(
        {f"cp{major}{minor}", "none", "abi3"} & set(abi_tags)
    )
    platform_ok = any(_platform_compatible(tag) for tag in platform_tags)
    return python_ok and abi_ok and platform_ok


def _matching_wheel() -> Path | None:
    """Return the first vendored wheel compatible with this interpreter."""
    directory = _wheel_dir()
    wheels = sorted(directory.glob("hnswlib-*.whl")) if directory.is_dir() else []
    for wheel in wheels:
        if _wheel_compatible(wheel.name):
            return wheel
    return None


def _print_status() -> int:
    """Print JSON runtime backend info and return 0."""
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from dashanan.infrastructure.hnsw_vector_index import hnsw_backend_info

    print(json.dumps(hnsw_backend_info(), indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Attempt installation and report which path was taken."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(
            "usage: install_hnswlib.py [--status] [--help]\n"
            "  --status  print runtime vector-backend JSON and exit\n"
            "  --help    show this message"
        )
        return 0
    if "--status" in args:
        return _print_status()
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
        "fallback (or flat index) automatically. Build prerequisites: MSVC Build "
        "Tools on Windows, Xcode Command Line Tools on macOS, or GCC/Clang plus "
        f"python-dev on Linux. Python {sys.version_info.major}.{sys.version_info.minor} "
        f"on {sysconfig.get_platform()}; place a compatible wheel in {_wheel_dir()}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
