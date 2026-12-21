# Elite prompt audit v8 (2026-12-21, v0.4.12 -> v0.4.13)

Follow-up round closing the documented residual notes from `elite-audit-v7.md`. All six
items are implemented and verified; the two platform/scope notes that remain are environment
facts, not missing code.

## Residuals closed in v0.4.13

| Residual (v0.4.12) | Fix in v0.4.13 | Verification |
|:--|:--|:--|
| Live intel-arc e2e not re-run | Runner was available; `scripts/e2e_offline_demo.py` now spawns the real MCP stdio server and calls `memory_ask` over intel-arc `/v1/chat/completions` | Live run: initialize 0.4.12 server, remember `indexed=True` 0.13s, recall `degraded=False items=1`, `memory_ask` returned `'The launch code is Cobalt.'` in 5.11s, `E2E_OK` |
| Shape B Qdrant/OpenSearch adapters not wired | New stdlib HTTP adapters: `QdrantVectorIndex` (one physical collection per tenant, deterministic UUID point ids, payload/model/updated_at, breaker returning empty vector ranking so hybrid degrades to lexical, `get_entry`, `is_available`) and `OpenSearchLexicalIndex` (one physical index per tenant, BM25 mapping `k1=1.5/b=0.75`, basic auth, TLS verification option, breaker). Composition selects them with `DASHANAN_VECTOR_BACKEND=qdrant` / `DASHANAN_LEXICAL_BACKEND=opensearch`, registers Zone 6 in the orchestrator zone map, and preserves the in-process/SQLite Shape A path | Unit tests with fake HTTP (paths, per-tenant collection/index naming, API key/auth headers, BM25 mapping, hit ordering, breaker, hybrid lexical degradation, composition wiring): 5 passed. Live Docker test `tests/integration/test_shape_b_zone6_adapters.py`: real `qdrant/qdrant:v1.11.0` + `opensearchproject/opensearch:2.17.0` containers, tenant isolation, update/delete, hybrid fetch, dimension mismatch: **3 passed in 57.58s** |
| MCP HTTP auth boundary | Optional fail-closed bearer auth: `MCPHTTPServer` accepts a token validator; every HTTP request requires `Authorization: Bearer <JWT>` (401 missing/invalid/expired/wrong scope); `initialize` derives the tenant from the verified JWT `tenant_id` claim (token tenant must be allowed; mismatched `X-Dashanan-Tenant` -> 403); sessions are bound to the token tenant (cross-tenant token/session -> 403); DELETE checks token tenant. `DASHANAN_MCP_REQUIRE_AUTH=1` enables it in `python -m dashanan.mcp` / `dashanan-mcp`, `DASHANAN_MCP_REQUIRED_SCOPE` defaults `mcp:access`, JWT key comes from `DASHANAN_JWT_SIGNING_KEY` and startup fails closed when missing | Real PyJWT tests in `tests/test_audit_v7_followup.py`: missing/wrong-scope/expired tokens 401; token-derived multi-tenant sessions isolate memory; cross-tenant session/header/DELETE 403; disallowed tenant 403 |
| Zone 6 arbitrary source item ids | Added reversible storage encoding in `domain/vector_entry.py` (`__z6_` + base64url) and `HybridRetrievalIndexRepository.index_source_item`; direct `index_item` still rejects colon ids (P1 regression gate intact), source rebuild encodes deterministic ids like `tenant:session:seq`, fetch/catalog/`item_vector`/`item_model_id`/delete decode or encode transparently, SQLite cache stores the encoded storage id | Regression tests: P1 charset tests still pass; colon episode id rebuild/fetch/vector/model/delete test passes |
| Index per-tenant locking | `InMemoryVectorIndex` and `InMemoryLexicalIndex` now use per-tenant sharded `RLock`s (`_tenant_lock`) instead of one global lock; per-tenant generation/matrix caches remain isolated; cross-tenant operations no longer block each other and there are no shared per-shard counters to false-share | Existing concurrency + numpy parity tests pass (`test_in_memory_vector_index_numpy.py`, `test_qa_retrieval_index_zone6_p1_catalog_key_regression.py`, hybrid concurrency tests) |
| hnswlib platform coverage | Installer already handles normalized tags and source builds; added simulated cross-platform compatibility tests for manylinux and macOS wheel names | `tests/test_hnsw_optional.py`: 13 passed (including simulated Linux/macOS tags and existing pure-Python HNSW fallback parity tests) |

## Honest remaining environment/scope notes (closed in v0.4.14, see elite-audit-v9.md)

1. **Network boundary**: Bearer auth is now available and test-verified; mTLS termination still
   belongs to a reverse proxy / sidecar (HLD Section 10; identical to the REST API host).
2. **Vendored hnswlib wheel**: the checked-in binary wheel is cp313-win_amd64; other platforms
   install from source via `scripts/install_hnswlib.py` or use the tested pure-Python fallback
   (wheel-tag logic now tested for manylinux/macOS names).
3. **Shape B full host**: Qdrant/OpenSearch Zone 6 adapters and wiring are implemented and
   live-tested; remaining Shape B hosts (Redis working store, S3 object store, per-request
   SQL zone orchestration) are broader deployment work beyond Zone 6, while Shape A is the
   complete offline target of the elite prompt.

## Verification

- Full suite with Docker Desktop (compose integration stack + live Qdrant/OpenSearch
  containers) and Redis 7 live: **2156 passed, 0 skipped, 0 failed** in 367.06 s
  (1 warning: pytest assertion-rewrite notice for `tests.integration.conftest_sprint2`).
- Live Qdrant/OpenSearch integration file alone: **3 passed in 57.58 s**.
- Live intel-arc MCP e2e: **`E2E_OK`** (`memory_ask` answer `'The launch code is Cobalt.'` in
  5.11 s; remember indexed in 0.13 s; recall `degraded=False items=1`).
- Targeted follow-up suites: `tests/test_audit_v7_fixes.py`, `test_audit_v7_followup.py`,
  `test_shape_b_zone6_adapters.py`, MCP stdio/HTTP, lifecycle: **46 passed**.
- Ruff clean; mypy strict clean across **127 source files**.
