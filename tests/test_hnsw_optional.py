"""HNSW adapter tests: both backends, parity, switching threshold, isolation."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest

from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hnsw_vector_index import (
    HnswVectorIndex,
    SwitchingVectorIndex,
    build_vector_index,
    hnsw_available,
    hnsw_backend,
    hnsw_backend_info,
)
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


def _entry(tenant: str, item_id: str, vector: tuple[float, ...]) -> VectorEntry:
    """Build one VectorEntry."""
    return VectorEntry(
        tenant_id=tenant,
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        model_id="m",
        vector=vector,
    )


def test_build_vector_index_defaults_to_flat() -> None:
    """No backend argument keeps the exact flat index."""
    assert isinstance(build_vector_index(None), InMemoryVectorIndex)
    assert isinstance(build_vector_index("flat"), InMemoryVectorIndex)


def test_build_vector_index_rejects_unknown_backend() -> None:
    """An unknown backend name fails closed with ValueError."""
    with pytest.raises(ValueError):
        build_vector_index("qdrant-ish")


def test_build_vector_index_hnsw_and_auto_construct_without_wheel() -> None:
    """hnsw backend works via pure-Python fallback; auto wires the threshold switch."""
    assert isinstance(build_vector_index("hnsw"), HnswVectorIndex)
    assert isinstance(build_vector_index("auto"), SwitchingVectorIndex)
    assert hnsw_backend() in {"hnswlib", "pure-python"}


def test_hnsw_search_isolates_tenants_and_is_accurate() -> None:
    """HNSW search returns the nearest item per tenant only."""
    index = HnswVectorIndex()
    index.upsert(_entry("t1", "t1-near", (1.0, 0.0)))
    index.upsert(_entry("t1", "t1-far", (0.0, 1.0)))
    index.upsert(_entry("t2", "t2-near", (1.0, 0.0)))
    assert index.search("t1", (1.0, 0.0), top_k=1) == ["t1-near"]
    assert index.search("t2", (1.0, 0.0), top_k=1) == ["t2-near"]


def test_hnsw_delete_removes_item_from_results() -> None:
    """Deleting an HNSW item stops it surfacing in searches."""
    index = HnswVectorIndex()
    index.upsert(_entry("t1", "a", (1.0, 0.0)))
    index.upsert(_entry("t1", "b", (0.0, 1.0)))
    index.delete("t1", "a")
    assert index.search("t1", (1.0, 0.0), top_k=1) == ["b"]


def test_hnsw_recall_matches_exact_flat_search_on_clustered_data() -> None:
    """On 200 clustered vectors, HNSW top-5 matches brute-force flat top-5."""
    rng = random.Random(42)
    dim = 4
    centers = [(1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (-1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)]
    flat = InMemoryVectorIndex()
    hnsw = HnswVectorIndex()
    for i in range(200):
        center = centers[i % len(centers)]
        vector = tuple(center[d] + rng.uniform(-0.3, 0.3) for d in range(dim))
        entry = _entry("t1", f"v{i}", vector)
        flat.upsert(entry)
        hnsw.upsert(entry)
    hits = 0
    queries = [
        tuple(center[d] + rng.uniform(-0.5, 0.5) for d in range(dim))
        for center in (rng.choice(centers) for _ in range(10))
    ]
    for query in queries:
        exact = set(flat.search("t1", query, top_k=5))
        approx = set(hnsw.search("t1", query, top_k=5))
        hits += len(exact & approx)
    assert hits / (10 * 5) >= 0.9


def test_switching_index_uses_hnsw_at_threshold_and_flat_below() -> None:
    """SwitchingVectorIndex switches per tenant and stays accurate across it."""
    flat = InMemoryVectorIndex()
    hnsw = HnswVectorIndex()
    switching = SwitchingVectorIndex(flat=flat, hnsw=hnsw, threshold=3)
    assert switching.search("t1", (1.0, 0.0), top_k=1) == []
    switching.upsert(_entry("t1", "a", (1.0, 0.0)))
    switching.upsert(_entry("t1", "b", (0.0, 1.0)))
    assert switching.search("t1", (1.0, 0.0), top_k=1) == ["a"]
    assert "t1" not in switching._hnsw_ready
    switching.upsert(_entry("t1", "c", (0.9, 0.1)))
    assert "t1" in switching._hnsw_ready
    assert switching.search("t1", (1.0, 0.0), top_k=1)[0] in {"a", "c"}
    switching.delete("t1", "a")
    assert "t1" not in switching._hnsw_ready
    assert "a" not in switching.search("t1", (1.0, 0.0), top_k=3)


def test_hnsw_backend_info_reports_compiled_provider_or_fallback() -> None:
    """When hnswlib is importable, report its distribution/version and compiled file."""
    info = hnsw_backend_info()
    if not hnsw_available():
        assert info["backend"] == "pure-python"
        return
    assert info["backend"] == "hnswlib"
    assert info["is_compiled_extension"] is True
    assert info["required_api_present"] is True
    assert info["provider"] in {"chroma-hnswlib", "hnswlib"}
    assert info["provider_version"]


def test_vendored_hnswlib_wheel_is_present_for_cp313_windows() -> None:
    """The upstream hnswlib 0.8.0 cp313-win_amd64 wheel is vendored for offline install."""
    from pathlib import Path

    wheel_dir = Path(__file__).resolve().parents[1] / "vendor" / "wheels"
    wheels = sorted(wheel_dir.glob("hnswlib-0.8.0-*.whl"))
    assert wheels, "vendor/wheels/hnswlib-0.8.0-*.whl is missing"
    assert any("win_amd64" in wheel.name for wheel in wheels)


def _install_script_module() -> object:
    """Load scripts/install_hnswlib.py as a module for direct testing."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "install_hnswlib.py"
    spec = importlib.util.spec_from_file_location("install_hnswlib", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_install_script_wheel_compatibility_checks_python_and_platform() -> None:
    """Only wheels for this Python/ABI/platform are accepted."""
    module = _install_script_module()
    import sysconfig

    major, minor = __import__("sys").version_info[:2]
    platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    good = f"hnswlib-0.8.0-cp{major}{minor}-cp{major}{minor}-{platform}.whl"
    assert module._wheel_compatible(good) is True  # type: ignore[attr-defined]
    assert module._wheel_compatible("hnswlib-0.8.0-cp39-cp39-linux_x86_64.whl") is False  # type: ignore[attr-defined]
    assert module._wheel_compatible("not-a-wheel.whl") is False  # type: ignore[attr-defined]


def test_install_script_prefers_vendored_wheel_then_source_then_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Installer tries wheelhouse first, then source, then reports fallback."""
    module = _install_script_module()
    monkeypatch.setattr(module, "_already_installed", lambda: False)  # type: ignore[attr-defined]
    monkeypatch.setenv("HNSWLIB_WHEEL_DIR", str(tmp_path))
    calls: list[list[str]] = []

    def fake_run(command: list[str], check: bool = False) -> Any:
        calls.append(command)
        return type("Result", (), {"returncode": 1})()

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.main([]) == 0  # type: ignore[attr-defined]
    assert len(calls) == 1 and "hnswlib>=0.8.0" in calls[0]
    assert "pure-Python HNSW fallback" in capsys.readouterr().out

    calls.clear()
    current_platform = (
        __import__("sysconfig").get_platform().replace("-", "_").replace(".", "_")
    )
    wheel = tmp_path / f"hnswlib-0.8.0-cp313-cp313-{current_platform}.whl"
    wheel.write_bytes(b"wheel")
    def fake_run_wheel(command: list[str], check: bool = False) -> Any:
        calls.append(command)
        return type("Result", (), {"returncode": 0})()
    monkeypatch.setattr(module.subprocess, "run", fake_run_wheel)
    assert module.main([]) == 0  # type: ignore[attr-defined]
    assert len(calls) == 1 and str(wheel) in calls[0][-1]


def test_install_script_status_reports_backend_json(capsys: pytest.CaptureFixture[str]) -> None:
    """--status prints the runtime backend info as JSON."""
    import json

    module = _install_script_module()
    assert module.main(["--status"]) == 0  # type: ignore[attr-defined]
    payload = json.loads(capsys.readouterr().out)
    assert payload["backend"] in {"hnswlib", "pure-python"}


def test_install_script_simulates_linux_and_macos_platform_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wheel compatibility logic recognizes manylinux/musllinux and macOS tags."""
    module = _install_script_module()
    fake_version = type("Version", (), {"major": 3, "minor": 11})()
    monkeypatch.setattr(module.sys, "version_info", fake_version)  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        module.sysconfig, "get_platform", lambda: "linux-x86_64"
    )
    linux_wheel = "hnswlib-0.8.0-cp311-cp311-manylinux_2_17_x86_64.whl"
    assert module._wheel_compatible(linux_wheel) is True  # type: ignore[attr-defined]
    assert module._wheel_compatible(  # type: ignore[attr-defined]
        "hnswlib-0.8.0-cp311-cp311-win_amd64.whl"
    ) is False
    monkeypatch.setattr(  # type: ignore[attr-defined]
        module.sysconfig, "get_platform", lambda: "macosx-11.0-arm64"
    )
    mac_wheel = "hnswlib-0.8.0-cp311-cp311-macosx_11_0_arm64.whl"
    assert module._wheel_compatible(mac_wheel) is True  # type: ignore[attr-defined]
