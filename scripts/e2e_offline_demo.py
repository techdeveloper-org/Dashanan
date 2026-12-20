"""Live offline e2e: real MCP stdio server -> remember -> recall -> intel-arc chat answer.

Run with the intel-arc runner up (default http://127.0.0.1:11434) and the repo's
`src` on PYTHONPATH:
    python scripts/e2e_offline_demo.py

Steps:
1. Spawn `python -m dashanan.mcp` over stdio (real JSON-RPC transport) with a
   temporary Shape A tenant and the in-process MCP server's own context.
2. initialize -> notifications/initialized -> memory_remember -> memory_recall
   for a fact that is not present in the prompt any other way.
3. Send the recalled context to intel-arc /v1/chat/completions and check the
   answer uses the recalled fact.

Exits non-zero if any step fails. Prints only observed steps and durations.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_URL = os.environ.get("ARC_RUNNER_URL", "http://127.0.0.1:11434").rstrip("/")
CHAT_MODEL = os.environ.get("DASHANAN_E2E_MODEL", "qwen-2.5-coder-3b")
FACT = "The launch code is cobalt"
TENANT = f"e2e-{int(time.time())}"


def _chat(prompt: str) -> str:
    """Call intel-arc /v1/chat/completions and return the message text."""
    payload = json.dumps(
        {
            "model": CHAT_MODEL,
            "messages": [
                {"role": "system", "content": "Answer using only the provided context."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.0,
            "max_tokens": 64,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=payload,
        headers={"content-type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


class _StdioClient:
    """Minimal JSON-RPC line client over a spawned `python -m dashanan.mcp`."""

    def __init__(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(ROOT, "src")
        env["DASHANAN_EMBEDDING_URL"] = BASE_URL
        env["DASHANAN_MCP_TENANT"] = TENANT
        self._process = subprocess.Popen(
            [sys.executable, "-m", "dashanan.mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

    def send(self, message: dict) -> dict | None:
        """Write one JSON-RPC message; return the response line for requests."""
        assert self._process.stdin is not None
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()
        if "id" not in message:
            return None
        assert self._process.stdout is not None
        line = self._process.stdout.readline()
        if not line:
            stderr = self._process.stderr.read() if self._process.stderr else ""
            raise RuntimeError(f"MCP stdio server closed early: {stderr[-500:]}")
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(f"JSON-RPC error: {response['error']}")
        return response["result"]

    def close(self) -> int:
        """Close stdin and wait for the server process."""
        if self._process.stdin:
            self._process.stdin.close()
        return self._process.wait(timeout=10)


def main() -> int:
    client = _StdioClient()
    try:
        init = client.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        print(f"initialize: serverInfo={init['serverInfo']}")
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        t0 = time.perf_counter()
        remember = client.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "memory_remember", "arguments": {"text": FACT, "session_id": "demo"}},
            }
        )
        remembered = json.loads(remember["content"][0]["text"])
        print(
            f"remember: item_id={remembered['item_id']} indexed={remembered['indexed']} "
            f"({time.perf_counter() - t0:.2f}s)"
        )
        if not remembered["indexed"]:
            print("ERROR: embedding/indexing did not happen", file=sys.stderr)
            return 1

        recall = client.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "memory_recall",
                    "arguments": {"query": "what is the launch code", "session_id": "demo"},
                },
            }
        )
        recalled = json.loads(recall["content"][0]["text"])
        context_text = "\n".join(item["payload"] for item in recalled["items"])
        assert "provenance" in recalled["items"][0], "recall must carry provenance by default"
        print(f"recall: degraded={recalled['degraded']} items={len(recalled['items'])}")
        if "cobalt" not in context_text:
            print("ERROR: recalled context does not contain the fact", file=sys.stderr)
            return 1

        t1 = time.perf_counter()
        answer = _chat(
            "Context:\n"
            + context_text
            + "\n\nQuestion: What is the launch code? Answer in one short sentence."
        )
        print(f"answer ({CHAT_MODEL}, {time.perf_counter() - t1:.2f}s): {answer.strip()!r}")
        if "cobalt" not in answer.lower():
            print("ERROR: model answer did not use the recalled fact", file=sys.stderr)
            return 1
        print("E2E_OK")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
