# Elite prompt audit v13 (2026-12-21, v0.4.17 -> v0.4.18)

Thirteenth pass over `docs/elite/elite-completion-prompt.md`. One security fail-closed gap
was found and fixed; one durability test requirement was made explicit.

## Findings fixed in v0.4.18

| Prompt rule / phase | Finding (v0.4.17) | Fix |
|:--|:--|:--|
| Rule 4 (security by default, fail-closed) + Rule 6 (Streamable HTTP shared/multi-tenant) | `python -m dashanan.mcp` HTTP mode could bind a non-loopback host (`DASHANAN_MCP_HOST=0.0.0.0`) or enable multiple tenants (`DASHANAN_MCP_TENANTS`) without bearer authentication because `DASHANAN_MCP_REQUIRE_AUTH` was opt-in | Startup now fails closed: non-loopback HTTP host requires `DASHANAN_MCP_REQUIRE_AUTH=1`, and setting `DASHANAN_MCP_TENANTS` also requires auth; tests verify both refusals plus allowed loopback-local and authorized non-loopback multi-tenant paths |
| Phase 1 test requirement: restart WAL replay | Existing restart tests closed connections cleanly (WAL checkpointed); no test proved replay from a copied live WAL file | Added `test_sqlite_wal_replays_when_restarting_from_uncheckpointed_copies`: writes an episode with a live non-empty WAL, copies DB + WAL before checkpoint, reopens the copy and verifies the row survives WAL replay |

## Verified unchanged

- MCP protocol audit coverage, auto Zone 6 model-change rebuild, admin zone counts/health,
  real `forceZoneSweep`, HNSW AC-023 tie-break, `.mcp.json` stdio handshake, readyz real probes,
  structured JSON logging, layering AST, security controls, retrieval/storage Shape A/B
  adapters, benchmarks and AC evidence.

## Verification

- Full suite with Docker Desktop (Postgres compose stack, live Qdrant/OpenSearch/MinIO/Redis 7)
  and in-process mTLS tests: **2182 passed, 0 skipped, 0 failed** in 455.14 s (1 warning:
  pytest assertion-rewrite notice for `tests.integration.conftest_sprint2`).
- Also fixed a flaky substring assertion in `test_memory_forget_removes_remembered_item_and_is_
  idempotent` (random UUID provenance payload could contain digits `42`; now checks the full
  forgotten phrase).
- Ruff clean; mypy strict clean across **131 source files**.
