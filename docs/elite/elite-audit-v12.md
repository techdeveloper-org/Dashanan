# Elite prompt audit v12 (2026-12-21, v0.4.16 -> v0.4.17)

Twelfth pass over `docs/elite/elite-completion-prompt.md`. Two gaps were found and fixed.

## Findings fixed in v0.4.17

| Prompt rule / phase | Finding (v0.4.16) | Fix |
|:--|:--|:--|
| Rule 4 (audit log: timestamp, tool/route, actor, outcome) + Rule 6 lifecycle | MCP audit logger only wrote lines for `tools/call`; `initialize`, `tools/list`, `resources/list`, `resources/read`, notifications, pre-initialize rejections, unknown methods and tools/call protocol errors left no audit entry | MCP `handle()` now records hashed-actor audit entries for every request path: `mcp.invalid_request`, `mcp.method.initialize`, `mcp.method.ping`, `mcp.method.tools.list`, `mcp.method.resources.list`, `mcp.method.resources.read`, `mcp.notifications.initialized`, `mcp.method.<name>` for not-initialized/unknown/internal errors, and `mcp.tools.call.<tool>` for both business and protocol outcomes; raw tenant ids/text never appear |
| Rule 7 / Phase 2 "embedding model change = full Zone 6 rebuild" | Rebuild happened only via explicit `reindexZone` or the lifecycle worker (disabled unless configured); a restart with a changed provider model left stale-model vectors until manual intervention | `zone6_needs_model_rebuild()` detects any indexed entry whose `model_id` differs from the configured provider (residency-gated), and `create_app` queues an automatic incremental full Zone 6 rebuild from owning zones through `BackgroundJobRunner` at startup; test proves old-model Zone 6 SQLite cache is re-embedded to the new model after app creation |

## Verified unchanged

- MCP lifecycle/annotations/idempotency/auth/TLS; security controls; layering fitness;
  retrieval/RRF/calibrated cosine/HNSW AC-023/BM25; Shape A SQLite + Zone 6 cache/rebuild; Shape B
  Postgres/Qdrant/OpenSearch/Redis/S3 adapters; structured JSON logging; readyz real probes;
  `/zones` real counts/health, `/zones/{zone}` and real `forceZoneSweep`; `.mcp.json` stdio handshake.

## Verification

- Full suite with Docker Desktop (Postgres compose stack, live Qdrant/OpenSearch/MinIO/Redis 7)
  and in-process mTLS tests: **2178 passed, 0 skipped, 0 failed** in 502.60 s (1 warning:
  pytest assertion-rewrite notice for `tests.integration.conftest_sprint2`).
- Targeted audit-v12 + MCP elite + audit-v11 tests: 14 passed.
- Ruff clean; mypy strict clean across **131 source files**.
