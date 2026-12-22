"""Real end-to-end MCP stdio handshake test (G-08 closure, plus mcp/__main__.py coverage).

Spawns the actual `python -m dashanan.mcp` subprocess, drives it over stdio exactly as a
host MCP client would (initialize -> notifications/initialized -> tools/list ->
memory_remember -> memory_recall), and asserts on the real JSON-RPC responses.

This is the leg `scripts/e2e_offline_demo.py` covers with an external chat runner attached;
that script needs the intel-arc runner on 127.0.0.1:11434, so this test proves everything
in the MCP leg EXCEPT the final LLM-answer step, with no external dependency at all.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _send(proc: subprocess.Popen[str], payload: dict[str, Any]) -> dict[str, Any] | None:
    """Write one JSON-RPC line and read the next response line (None for notifications)."""
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    if "id" not in payload:
        return None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout before answering"
    return dict(json.loads(line))


@pytest.fixture
def mcp_process(tmp_path: Path) -> Any:
    """Spawn `python -m dashanan.mcp` over stdio with an isolated Shape A database."""
    env = {
        **os.environ,
        "PYTHONPATH": str(_ROOT / "src"),
        "DASHANAN_MCP_TRANSPORT": "stdio",
        "DASHANAN_MCP_TENANT": "mcp-e2e",
        "DASHANAN_SHAPE_A_DB": str(tmp_path / "shape_a.sqlite"),
        "DASHANAN_MCP_IDEMPOTENCY_FILE": str(tmp_path / "idempotency.json"),
        "DASHANAN_MCP_REQUIRE_AUTH": "0",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "dashanan.mcp"],
        cwd=str(_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        yield proc
    finally:
        proc.stdin and proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            proc.kill()
            proc.wait(timeout=5)


def test_mcp_stdio_initialize_list_remember_recall(mcp_process: subprocess.Popen[str]) -> None:
    """A host client can initialize the server, list tools, remember a fact and recall it."""
    init = _send(
        mcp_process,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "e2e"}},
        },
    )
    assert init is not None
    assert "result" in init, init
    assert init["result"]["serverInfo"]["name"]

    _send(mcp_process, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    tools = _send(mcp_process, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools is not None and "result" in tools, tools
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"memory_remember", "memory_recall"} <= names, sorted(names)

    remembered = _send(
        mcp_process,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "memory_remember",
                "arguments": {
                    "text": "The launch code is cobalt",
                    "session_id": "s1",
                    "idempotency_key": "e2e-remember-1",
                },
            },
        },
    )
    assert remembered is not None and "result" in remembered, remembered

    recalled = _send(
        mcp_process,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "launch code"}},
        },
    )
    assert recalled is not None and "result" in recalled, recalled
    text = json.dumps(recalled["result"])
    assert "cobalt" in text, text[:400]


def test_mcp_stdio_answers_a_parse_error_without_dying(mcp_process: subprocess.Popen[str]) -> None:
    """A malformed line yields a -32700 parse error and the server keeps serving."""
    assert mcp_process.stdin is not None and mcp_process.stdout is not None
    mcp_process.stdin.write("{not json\n")
    mcp_process.stdin.flush()
    line = mcp_process.stdout.readline()
    payload = json.loads(line)
    assert payload["error"]["code"] == -32700

    ping = _send(
        mcp_process,
        {"jsonrpc": "2.0", "id": 9, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
    )
    assert ping is not None and "result" in ping
