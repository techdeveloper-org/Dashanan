"""Live offline e2e: Dashanan MCP remember -> recall -> intel-arc chat answer.

Run with the intel-arc runner up (default http://127.0.0.1:11434):
    python scripts/e2e_offline_demo.py

Steps:
1. Build a Shape A context with ArcEmbeddingProvider (local embeddings).
2. Drive DashananMCPServer over JSON-RPC: initialize, memory_remember,
   memory_recall for a fact that is NOT in the prompt any other way.
3. Send the recalled context to intel-arc /v1/chat/completions and check the
   answer uses the recalled fact.

Exits non-zero if any step fails. Prints what was measured (durations only).
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dashanan.api.composition import build_app_context
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider
from dashanan.mcp.server import DashananMCPServer

BASE_URL = os.environ.get("ARC_RUNNER_URL", "http://127.0.0.1:11434").rstrip("/")
CHAT_MODEL = os.environ.get("DASHANAN_E2E_MODEL", "qwen-2.5-coder-3b")
FACT = "The launch code is cobalt"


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


def main() -> int:
    provider = ArcEmbeddingProvider(base_url=BASE_URL)
    ctx = build_app_context(
        tenant_credential_signing_key=secrets.token_bytes(32),
        jwt_signing_key=secrets.token_bytes(32),
        postgres_pool=None,
        embedding_provider=provider,
    )
    server = DashananMCPServer(ctx, tenant_id="e2e-demo")

    def rpc(message: dict, expect_id: bool = True):
        response = server.handle(message)
        if expect_id:
            assert response is not None and "result" in response, response
            return response["result"]
        return response

    rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_id=False)

    t0 = time.perf_counter()
    remember = rpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": FACT, "session_id": "demo"}},
        }
    )
    remembered = json.loads(remember["content"][0]["text"])
    print(f"remember: item_id={remembered['item_id']} indexed={remembered['indexed']} ({time.perf_counter()-t0:.2f}s)")
    if not remembered["indexed"]:
        print("ERROR: embedding/indexing did not happen", file=sys.stderr)
        return 1

    recall = rpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "what is the launch code", "session_id": "demo"}},
        }
    )
    recalled = json.loads(recall["content"][0]["text"])
    context_text = "\n".join(item["payload"] for item in recalled["items"])
    print(f"recall: degraded={recalled['degraded']} items={len(recalled['items'])}")
    if "cobalt" not in context_text:
        print("ERROR: recalled context does not contain the fact", file=sys.stderr)
        return 1

    t1 = time.perf_counter()
    answer = _chat(
        "Context:\n" + context_text + "\n\nQuestion: What is the launch code? Answer in one short sentence."
    )
    print(f"answer ({CHAT_MODEL}, {time.perf_counter()-t1:.2f}s): {answer.strip()!r}")
    if "cobalt" not in answer.lower():
        print("ERROR: model answer did not use the recalled fact", file=sys.stderr)
        return 1
    print("E2E_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
