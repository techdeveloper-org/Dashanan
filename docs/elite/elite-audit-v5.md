# Elite prompt audit v5 (2026-12-21, v0.4.9 -> v0.4.10)

Fifth full pass over `docs/elite/elite-completion-prompt.md` against the code, focused on the
paths not re-read during v2/v3/v4: API assemble response construction, Zone 4/5 persistence,
lifecycle state invariant through fast-track/backstop, admin zone endpoints, search pagination,
index thread safety, and the optional chat-completions provider. Every finding below was a real
gap in v0.4.9 and was closed in this round.

## Findings fixed in v0.4.10

| Area | Finding (v0.4.9) | Fix |
|:--|:--|:--|
| Assemble provenance / lifecycle / score terms | `_memory_item_to_model` always sent `provenance=null`, hardcoded `lifecycle_state="Active"`, and set all six score terms to the aggregate score | The builder now resolves stored episode/fact/procedure state and score terms, and populates `Provenance` from Zone 7 (`source_type`, `source_refs`, `confidence`, `conflict_status`, `invalidation_flag`, `write_timestamp`) when `include_provenance` is true. `assembleContext` and `searchMemory` pass the context and tenant |
| Provider-down degradation | A failed query embedding was swallowed with a warning while the response still reported `degraded=false` and did not flag Zone 6 | `degraded` is set when the provider fails during assembly, `6-retrieval-index` is appended to `zones_unavailable`, degraded responses are not cached in the L2 cache, and lexical results are still returned |
| Zone 4 / Zone 5 SQLite persistence | `DASHANAN_SHAPE_A_DB` persisted Zones 1/2/3/6/7/8 but left procedural memory and entity memory in-process | `SqliteProceduralRepository` and `SqliteEntityMemoryRepository` persist procedures, execution counts, entity attributes and aliases in the same SQLite DB; composition wires them when the DB path is set; tested across restarts |
| AC-012 lifecycle invariant | Fast-track archival and capacity backstop jumped `Active -> Archived`, violating the locked rotation state machine | Both jobs transition `Active -> Compressed` via `mark_compressed`, then archive with `archive_episode` (which refuses to archive an uncompressed episode and records a compression generation); tests assert archived state plus `compression_generation >= 1` |
| `listZoneItems` placeholder | Always returned an empty list, ignoring storage | Real listing over Zones 1-8 with deterministic item-id ordering, `next_cursor` keyset pagination, 400 on malformed cursor 404 on unknown zone, 503 when zone storage is unavailable |
| `reindexZone` placeholder | Always returned a bare 202 job id without work | Zone 6 reindex rebuilds each remaining entry with the current provider model, drops archived/orphaned entries, enforces the residency gate (403), returns 503 without a provider or on provider failure, and records the job + metric |
| `searchMemory` pagination | `next_cursor` always null and `retrieval_mode` always null | Cursor encodes an offset (base64url), page size honored, `next_cursor` returned only when more items exist, malformed cursor 400, `retrieval_mode` reports `hybrid_rrf` or `lexical_only` |
| Index thread safety | `InMemoryVectorIndex` and `HybridRetrievalIndexRepository` had no lock despite concurrent HTTP/worker access | Both now guard all public operations with an `RLock` (`_*_impl` methods hold the logic); concurrent multi-thread upsert/search/delete tests pass |
| Chat-completions provider | No Dashanan-side adapter for the intel-arc `/v1/chat/completions` endpoint even though the offline e2e demo called it ad hoc | New `infrastructure/arc_chat_client.py` (`ArcChatClient`, `ArcChatError`) with local-endpoint detection, fail-closed residency gate, bearer key support, timeout and typed errors; unit tested (success, residency denial, malformed response) |

## Tests added

`tests/test_audit_v5_fixes.py` (15 tests): assemble provenance + stored terms + Active state;
provider-down degraded response keeps lexical items; Zone 2 listing pagination + invalid cursor +
unknown zone; search cursor pagination without duplicates; Zone 6 reindex (model rebuild,
archived drop, 503 without provider); fast-track and backstop compressed pass-through;
SQLite procedural restart, entity attribute/alias restart and composition wiring; concurrent
vector-index and hybrid-repo operations; `ArcChatClient` local success, residency denial and
malformed response; API log redaction of bearer token and payload secret.

Full suite at v0.4.10: **2118 passed, 6 skipped, 0 failed** in 348.17 s (the 6 skips are live
Redis/Postgres environment tests because Docker was stopped; the v0.4.9 run with Docker + Redis
up was 2109 passed, 0 skipped). Targeted audit-v5 run: 15 passed. Ruff clean, mypy strict clean
across 122 source files.

## Verified unchanged (still correct)

- AST layering fitness (`domain/` never imports `infrastructure/`, `api/`, `mcp/`), 121 source
  files under mypy strict, ruff clean.
- MCP JSON-RPC lifecycle, ToolAnnotations, idempotency, stdio + Streamable HTTP, resources,
  audit hashing, body cap.
- Security: structural tenant isolation, per-route scopes, 413/429/deep-JSON, residency gate,
  DPDP offline erasure cascade, OWASP API Top 10 category tests.
- Retrieval and scoring: RRF k=60, BM25 k1=1.5/b=0.75, candidate_k=100, AC-023 tie-break,
  calibrated cosine metadata, numpy float32 column-major fast path, hnswlib above 10k.
- Persistence and caching: SQLite WAL + idempotent migrations, Redis L2 with builtin RESP
  fallback + auto-detect probe, L2 TTL cache skips degraded results.
- Evidence and docs sync: AC matrix, production readiness checklist, audit trail v2-v5.

## Residual partials (all closed in v0.4.11, see elite-audit-v6.md)

1. **Chat adapter scope**: `ArcChatClient` is a tested client library with a residency gate; it
   is not wired as a generation/tool call inside the memory orchestrator or MCP server (Dashanan
   orchestrates memory; generation stays with the host AI client).
2. **Search cursor semantics**: offset-based pagination over the assembled snapshot; concurrent
   writes between two page requests can shift offsets, and `fetch_limit` is capped at 5000.
3. **`reindexZone` execution model**: synchronous rebuild inside the request, recorded as a
   succeeded job; a background job queue for multi-tenant rebuilds is not implemented.
4. **Shape B integration**: Docker-backed Postgres/Redis/Qdrant integration tests require the
   containers to be running; without Docker they are skipped, not counted as passed.
5. **hnswlib platform wheel**: the vendored wheel is cp313-win_amd64; other platforms build from
   source with `scripts/install_hnswlib.py` (MSVC on Windows, GCC/Clang elsewhere) or use the
   pure-Python fallback.
