# Elite prompt audit v7 (2026-12-21, v0.4.11 -> v0.4.12)

Seventh line-by-line comparison of `docs/elite/elite-completion-prompt.md` against the
codebase after v0.4.11. Five real gaps remained in areas the earlier audits had taken on
trust; all five are closed in this round.

## Findings fixed in v0.4.12

| Area | Finding (v0.4.11) | Fix |
|:--|:--|:--|
| Zone 6 fully rebuildable (HLD 3.7, Rule 7, Phase 2/4) | Zone 6 lived only in process memory; after a restart with `DASHANAN_SHAPE_A_DB` the derived catalog was empty, and both `reindexZone` and lifecycle index maintenance only iterated existing catalog entries, so an empty index could never be refilled from the owning zones | New `application/zone6_projection.py` scans Zones 2/3/4/5/8 (`all_episodes`, semantic `fetch`, procedural/entity `list_items`, consolidation `fetch`) and rebuilds Zone 6 with the current model. `reindexZone` runs this forced rebuild asynchronously; lifecycle `index_maintenance` runs it incrementally (model/text mismatch, archived/missing drops). Added `tenants()` to semantic, procedural, entity, manifest and consolidation repositories. New `SqliteHybridRetrievalIndexRepository` persists the derived Zone 6 cache in the Shape A SQLite file (`vector_index` table, idempotent migration) so restart recovery is immediate while remaining rebuildable from sources |
| MCP Streamable HTTP shared/multi-tenant (Rule 6, Phase 3) | The HTTP transport held one global `session_id` and one tenant-bound handler: concurrent clients shared a session, and multi-tenant sharing was impossible | Transport now keeps a locked session table: every `initialize` allocates a fresh `Mcp-Session-Id` bound to one tenant and one cloned handler; `DELETE /mcp` ends only that session; `DASHANAN_MCP_TENANTS` allowlists extra tenants; optional `X-Dashanan-Tenant` header chooses the tenant on `initialize` (unknown -> 403) and must match the session tenant on later requests (mismatch -> 403). Session ids remain required (400 missing / 404 unknown) and loopback Origin guard/body/Accept checks are preserved |
| MCP config/idempotency file edits (Rule 6: re-read before write, atomic temp+rename, lock) | `_save_idempotency` overwrote the JSON file from one process's in-memory dict using a shared `.tmp` path; two server instances lost each other's keys and the temp file could race | Saving now takes an exclusive lock file (stale lock cleanup after 10s, 2s retry), re-reads the existing file, merges the in-memory outcomes, writes a unique temp file and `os.replace`s atomically. Two instances writing different keys preserve both; replay works after reload |
| Phase 6 e2e through MCP | `scripts/e2e_offline_demo.py` recalled via MCP but then called `/v1/chat/completions` directly instead of the MCP `memory_ask` tool | Script now sets `DASHANAN_CHAT_URL`/`DASHANAN_CHAT_MODEL` for the spawned MCP server and calls `memory_ask` over stdio, checking the tool's answer uses the recalled fact |
| Installable hosts (Definition of Done: "MCP server installable") | `pyproject.toml` had no console-script entry points; only `python -m` invocation worked | Added `dashanan-mcp = dashanan.mcp.server:main` and `dashanan-api = dashanan.api.main:main`; docs mention the console script |

## Verified unchanged (still correct)

- MCP `initialize` capabilities advertise both `tools` and `resources`, matching served
  methods; all 5 tools carry descriptions and explicit annotations; `memory_ask` is
  read-only/non-idempotent/openWorld with prompt-injection framing and residency gate.
- Rule 7 retrieval: greedy budget assembly, cap 262144, provenance default, RRF k=60 with raw
  calibrated cosine persisted separately, per-model calibration, flat exact below 10k + HNSW
  (M=16, efC=200, efS=64) above, BM25 k1=1.5/b=0.75, candidate_k=100, AC-023 tie-break.
- Rule 8 storage: Shape A SQLite WAL + idempotent migrations one file per DB, Zone 8 filesystem;
  Shape B Postgres pool + circuit breaker; heterogeneous calls only through intel-arc HTTP.
- Rule 9 observability: structured extra-field logs, `/metrics`, `/healthz`, 8-adapter `/readyz`,
  measured p50/p99 benchmarks and load-test SLOs in `production-readiness.md`.
- Security: AST layering, tenant isolation, scopes, 413/429/deep JSON, hashed-actor audit log,
  OWASP Top 10 tests, residency gates, no secret logging test.

## Tests added

`tests/test_audit_v7_fixes.py` (6 tests): Zone 6 SQLite cache reload after restart; source rebuild
restores episodic/semantic/procedural/entity projections and drops archived episodes; `reindexZone`
after restart with an emptied Zone 6 table restores from SQLite source zones asynchronously;
HTTP multi-tenant sessions isolate tenant-a/tenant-b memory, reject cross-tenant header
mismatch (403), reject unknown tenant (403), and DELETE ends only one session; MCP idempotency
file merges keys from two instances under the lock and replays after reload; pyproject declares
the MCP/API console scripts.

## Verification

- Full suite with Docker Desktop compose integration stack + Redis 7 live:
  **2142 passed, 0 skipped, 0 failed** in 349.66 s (1 warning: pytest assertion-rewrite notice
  for `tests.integration.conftest_sprint2`).
- Targeted audit-v7 tests: **6 passed**; MCP stdio/HTTP suites and lifecycle/audit-v5/v6 tests:
  **28 passed** together with the new tests.
- Ruff clean; mypy strict clean across 125 source files.

## Residual honest notes (all closed in v0.4.13, see elite-audit-v8.md)

1. **Live intel-arc e2e re-run**: the updated `scripts/e2e_offline_demo.py` compiles and its MCP
   `memory_ask` path is covered by automated in-process tests, but the live script was not
   re-run in this session because the local runner at `127.0.0.1:11434` timed out on
   `/v1/models`. It remains the manual live check when the runner is up.
2. **HTTP multi-tenant auth boundary**: multi-tenant selection uses an allowlist + header and
   keeps the loopback-only Origin guard; it is a local/shared-machine transport, not an
   internet-facing authenticated gateway (a reverse proxy with mTLS/JWT is still the network
   boundary, matching HLD Section 10).
3. **Zone 6 item-id charset**: source items whose id contains characters outside
   `^[A-Za-z0-9_.-]+$` (for example a hand-constructed `tenant:session:seq` episode id) are
   skipped by Zone 6 projection with a logged error; API/MCP writes use UUID item ids, which
   satisfy the existing `VectorEntry` contract.
4. **hnswlib platform wheel**: vendored wheel is cp313-win_amd64; other platforms build from
   source via `scripts/install_hnswlib.py` or use the tested pure-Python HNSW fallback.
5. **Shape B retrieval adapters**: Shape B deployment infra (Postgres pool + migrations + Redis)
   and integration tests exist, but Qdrant/OpenSearch containers in `docker-compose.yml` are
   not wired as Zone 6 adapters yet; Shape A uses the in-process hybrid index. Shape A (the
   offline target of the elite prompt) is complete; Shape B vector/lexical adapters remain the
   main post-elite scope.
6. **Index concurrency layout**: structural SoA float32 layout is used; concurrent index
   updates are serialized by one `RLock` per index (no sharded counters, so no false-sharing
   counter padding exists to tune yet). Measured latency/memory budgets are documented in
   `production-readiness.md`.
