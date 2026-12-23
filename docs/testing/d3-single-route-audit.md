# Single-route end-to-end audit — `POST /memory/write`

**Scope:** one route traced end to end (bounded audit, chosen because it is the write path every
other contract depends on). **Route:** `POST /memory/write` (`operationId: writeMemory`).

| # | Layer | Where | What actually happens | Evidence |
|---|-------|-------|----------------------|----------|
| 1 | Wire contract | `docs/phase-1.5-api/openapi.yaml` → `/memory/write` `post` | Declares 202, 207, 400, 401, 403, 409, 413, 422, 429, 503. `Idempotency-Key` header required. | `tests/test_openapi_spec_drift.py`, `tests/test_openapi_forbidden_scope_declared.py`, `tests/test_api_payload_limit_all_operations.py` |
| 2 | Middleware | `src/dashanan/api/middleware.py` body cap | Body over `DASHANAN_MAX_BODY_BYTES` (default 1 MiB) → **413 PAYLOAD_TOO_LARGE** before auth | `tests/test_api_body_size_limit.py`, `tests/test_api_payload_limit_all_operations.py` |
| 3 | Auth / scope | `Depends(memory_write)` in `api/app.py` | Missing token → 401, token without `memory:write` → 403 | `tests/test_api_contract_negative_paths.py` (401/403 sweeps), `tests/test_f3_active_security_probes.py` |
| 4 | Idempotency | `IdempotencyStore.check()` (`api/state.py`) | Same key + same canonical body → replay stored status/body; same key + different body → **409 IDEMPOTENCY_CONFLICT**; 24 h TTL | `tests/test_idempotency_conflict.py` (5 tests) |
| 5 | Rate limit | `write_rate_limiter.check(tenant)` | Token bucket per tenant → **429 RATE_LIMITED + Retry-After** | `tests/test_api_contract_negative_paths.py`, perf soak pre-fix evidence |
| 6 | Write gate | `_do_write()` in `api/app.py` | Unresolvable `provenance.source_type` → **422 INVALID_SOURCE_TYPE** (FR-010) before any zone write | `tests/test_regression_dash006_write_gate_forged_provenance.py` |
| 7 | Zone write | `ctx.working_repository.put(...)` / Zone 3+5 routing branch | Zone 1 durable synchronously (ADR-002); Zone 3/5 branch writes entity attributes and semantic edges, partial failure → **207** | `tests/test_api_contract_negative_paths.py::test_partial_write_returns_207_when_zone3_edges_fail`, `tests/test_conflict_aware_zone_writes.py` |
| 8 | Provenance | `ctx.provenance_outbox_relay.submit(record)` | Zone 7 comes from the outbox; a sink failure keeps the record pending instead of failing the write. Under concurrent load the relay is now serialised (`_drain_lock`, pop-before-append) — **F-13 fixed** | `tests/test_chaos_pool_and_dns.py::test_concurrent_outbox_submits_deliver_each_record_exactly_once` |
| 9 | Registry | `item_registry.put(record)` | Item becomes readable through `GET /items/{id}` and erasable through `DELETE /items/{id}` | `tests/test_api_contract_success_and_boundary.py` |
| 10 | Response | `WriteReceipt` 202 | `write_id`, `status=accepted`, `accepted_at` | `tests/test_api_contract_success_and_boundary.py`, `scripts/perf_stages.py` (202/207 only) |

**Read-back / cross-zone:** every accepted write is visible to `GET /context/assemble` and to
`GET /zones/{zone}/items`; the perf stages confirm the item count grows (assembly latency grows
during the 60 s soak as items accumulate).

**Defects this audit (or the load test that exercised this route) found and closed**

| ID | Defect | Status |
|----|--------|--------|
| F-11 / G-14 | `Idempotency-Key` replay with a different body was silently accepted | fixed: 409 IDEMPOTENCY_CONFLICT |
| F-13 | `ProvenanceOutboxRelay` raced under concurrent writes → duplicate `provenance_id` → 503 WRITE_REJECTED_NOT_DURABLE (1159 failed writes in the Redis-mode soak) | fixed: serialised drain; 0 errors after the fix |
| — | Spec did not declare 403 (scope) or 413 (body cap) for this operation | fixed in `openapi.yaml` |

**Verdict:** the route is real, wired, validated, idempotent, rate-limited and durable; no
unhandled path was found in this pass.
