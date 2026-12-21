# Elite prompt audit v6 (2026-12-21, v0.4.10 -> v0.4.11)

Follow-up round closing every residual partial documented in
`docs/elite/elite-audit-v5.md`. No new spec gaps were found; each item below was a
documented limitation in v0.4.10 and is now implemented and tested.

## Residual partials closed

| Residual (v0.4.10) | Fix in v0.4.11 |
|:--|:--|
| `ArcChatClient` only a library, not wired into orchestrator/MCP | `AppContext.chat_provider` is built by composition from `DASHANAN_CHAT_URL` (falling back to `DASHANAN_EMBEDDING_URL`, model `DASHANAN_CHAT_MODEL`, timeout `DASHANAN_CHAT_TIMEOUT_SECONDS`, key `DASHANAN_CHAT_API_KEY`). New MCP tool `memory_ask` recalls budget-fitted memory, frames memory content as untrusted data in the prompt, calls `provider.chat(...)`, and returns `answer`, `model`, `degraded`, `zones_unavailable` and the items used. Missing provider and provider failures return `isError` business results; schema violations stay JSON-RPC `-32602`. Tool annotations: readOnlyHint true, destructiveHint false, idempotentHint false, openWorldHint true |
| Offset-based search cursor could shift on concurrent writes and was capped at 5000 | New `SearchSnapshotStore` (in-process TTL 120s, max 64 snapshots, both env-configurable): page 1 assembles up to `DASHANAN_SEARCH_MAX_ITEMS` (default 10000) and stores an immutable snapshot; cursor is `snap:<token>:<offset>`; later pages slice the snapshot, so concurrent writes cannot duplicate or skip items. Expired/unknown cursors return 400 `cursor expired or unknown`, malformed cursors 400. Snapshot `retrieval_mode` is reused across pages |
| `reindexZone` did synchronous rebuild inside the request | `BackgroundJobRunner` daemon worker executes reindex jobs (queued -> running -> succeeded/failed); endpoint validates zone/provider/residency and returns 202 immediately. `GET /jobs/{id}` reports status and, on failure, an error envelope (`JOB_FAILED` + message); lifespan drains the runner. Zone 6 rebuild now drops only archived/missing episodic entries and keeps other-zone projections, and records `dashanan_reindex_items` |
| Shape B integration skips unless Docker is up | Docker Desktop + Redis 7 live run used for final verification: full suite executed with `tests/integration` compose stack and live Redis L2 tests, 0 skipped (see Verification below) |
| Vendored wheel was cp313-win_amd64 only; installer matched platform tags literally (so hyphenated `win-amd64` never matched `win_amd64`) | `scripts/install_hnswlib.py` normalizes `sysconfig.get_platform()` separators, understands cpXY/pyX/py3 + cpXY/abi3/none + win_amd64 / manylinux / musllinux / linux / macosx / any tags, supports `HNSWLIB_WHEEL_DIR`, and adds `--status` JSON. `docs/elite/hnswlib-install.md` documents the platform matrix, wheel build command and pure-Python fallback (parity tested) |

## Tests added

- `tests/test_residual_fixes_v6.py` (9 tests): `memory_ask` descriptor and described properties;
  driven answer with fake chat provider verifying recalled payload reaches the prompt; missing
  provider and provider failure business errors; composition chat provider env wiring; snapshot
  store TTL/LRU/tenant isolation; stable search pagination across a concurrent write; expired
  cursor 400; asynchronous reindex queued/running/succeeded and failed job error reporting.
- `tests/test_hnsw_optional.py` (+3 tests): wheel compatibility tags for current Python/ABI/
  platform, installer wheelhouse -> source -> fallback precedence, `--status` JSON output.
- Existing MCP tests updated for the 5-tool list (`memory_ask`); audit-v5 reindex test polls
  `/jobs/{id}` instead of assuming synchronous completion.

## Verification

- Full suite with Docker Desktop + Redis 7 live (`tests/integration` compose stack + live Redis L2
  tests): **2136 passed, 0 skipped, 0 failed** in 334.97 s (1 warning: pytest assertion-rewrite
  notice for `tests.integration.conftest_sprint2`).
- Integration suite alone: **171 passed, 0 skipped** in 254.29 s.
- Targeted: `tests/test_residual_fixes_v6.py`, `tests/test_audit_v5_fixes.py`, MCP stdio/HTTP
  suites -> 46 passed; `tests/test_hnsw_optional.py` -> 12 passed.
- Ruff clean; mypy strict clean across 124 source files.
