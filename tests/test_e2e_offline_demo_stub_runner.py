"""Offline MCP e2e demo against a stub chat/embedding runner (R-2 closure).

`scripts/e2e_offline_demo.py` drives the real `python -m dashanan.mcp` stdio server:
initialize -> memory_remember -> memory_recall -> memory_ask (which calls an
OpenAI-shaped `<ARC_RUNNER_URL>/v1/chat/completions`). The real intel-arc runner is not
present in CI, so this test stands up a deterministic local stub for BOTH endpoints
(`/v1/embeddings` and `/v1/chat/completions`) and runs the script end to end.

The stub is honest about what it proves: the MCP server, the embedding wiring, the tool
contracts and the chat client path are exercised for real; only the model's own reasoning
is replaced by "echo a sentence containing the recalled fact".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _embed(text: str) -> list[float]:
    """Deterministic 8-d embedding derived from the text (cosine-friendly)."""
    seed = sum(ord(ch) for ch in text) % 97
    return [float((seed + i) % 17) / 17.0 for i in range(8)]


class _StubHandler(BaseHTTPRequestHandler):
    """Minimal OpenAI-shaped stub: /v1/embeddings and /v1/chat/completions."""

    def log_message(self, *_args: object) -> None:
        return None

    def _send(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if self.path.endswith("/v1/embeddings"):
            self._send({"object": "list", "data": [{"embedding": _embed(str(request.get("input", "")))}]})
            return
        if self.path.endswith("/v1/chat/completions"):
            messages = request.get("messages") or []
            context = " ".join(
                str(m.get("content", "")) for m in messages if isinstance(m, dict)
            )
            answer = "The launch code is cobalt." if "cobalt" in context.lower() else "I do not know."
            self._send(
                {
                    "choices": [{"message": {"role": "assistant", "content": answer}, "index": 0}],
                    "model": request.get("model", "stub"),
                }
            )
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def stub_runner() -> Iterator[str]:
    """Run the stub on an ephemeral localhost port and yield its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_offline_demo_completes_against_the_stub_runner(stub_runner: str) -> None:
    """The full demo script exits 0 and prints E2E_OK with a working chat/embedding endpoint."""
    env = {
        **os.environ,
        "ARC_RUNNER_URL": stub_runner,
        "PYTHONPATH": str(_ROOT / "src"),
        "DASHANAN_E2E_MODEL": "stub-model",
    }
    proc = subprocess.run(
        [sys.executable, "scripts/e2e_offline_demo.py"],
        cwd=str(_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "E2E_OK" in proc.stdout, proc.stdout
    assert "remember:" in proc.stdout and "cobalt" in proc.stdout.lower()
