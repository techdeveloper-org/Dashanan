# Elite prompt audit v11 (2026-12-21, v0.4.15 -> v0.4.16)

Eleventh pass over `docs/elite/elite-completion-prompt.md` against the codebase after v0.4.15.
Three concrete gaps were found and fixed.

## Findings fixed in v0.4.16

| Prompt rule / DoD | Finding (v0.4.15) | Fix |
|:--|:--|:--|
| AC-023 / Rule 7 deterministic tie-break | `HnswVectorIndex.search` returned raw label order; equal-distance vectors were not deterministically ordered by newest `updated_at` then lowest `item_id` | `HnswVectorIndex` now stores `VectorEntry` metadata and sorts candidates by `(distance, -updated_at, item_id)` for both hnswlib and pure-Python backends; tests cover both backends with equal vectors |
| Phase 3/6 admin zone endpoints (no placeholders), DoD 8/8 zones healthy offline | `/zones` and `/zones/{zone}` always returned `item_count=0`, `capacity_utilization=0.0`, and Shape A episodic/semantic/provenance/consolidation reported `degraded`; `forceZoneSweep` returned a fake succeeded job without doing work | `/zones` and `/zones/{zone}` now compute real tenant item counts across all 8 zones using per-request SQL repositories in Shape B or Shape A stores, real capacity utilization (no rounding to zero), and probe real health (`is_available()` plus read probe + object store check for consolidation). `forceZoneSweep` now queues a background job that runs real lifecycle jobs: working eviction + promotion, episodic rotation sweep + fast-track + backstop, index maintenance for Zone 6, provenance outbox relay, and a real read integrity sweep for other zones; failures are reported through `GET /jobs/{id}` |
| DoD "MCP server installable + registered in Claude Code" | Docs had a snippet but the repository had no `.mcp.json` registration file | Added root `.mcp.json` (`dashanan-memory`: `python -m dashanan.mcp`, `PYTHONPATH=src`, local intel-arc embeddings URL); MCP docs updated; test validates the file and spawns the configured stdio command through a real initialize handshake |

## Verified unchanged (still correct)

- Layering AST rules, security controls (JWT scopes, fail-closed HMAC compare, 413/429,
  hashed audit log, residency gates, in-process mTLS), MCP protocol/annotations/idempotency,
  retrieval/RRF/HNSW/BM25/model calibration, Shape A SQLite + Zone 6 rebuild, Shape B
  Postgres/Qdrant/OpenSearch/Redis/S3 adapters, JSON structured logging, readyz adapter health.

## Verification

- Full suite with Docker Desktop (Postgres compose stack, live Qdrant/OpenSearch/MinIO/Redis 7)
  and in-process mTLS tests: **2176 passed, 0 skipped, 0 failed** in 315.07 s (1 warning:
  pytest assertion-rewrite notice for `tests.integration.conftest_sprint2`).
- Targeted audit-v11 tests + HNSW optional + lifecycle + wire layer suites passed (94 tests).
- Ruff clean; mypy strict clean across **131 source files**.
