# DASHANAN — ELITE COMPLETION EXECUTION PROMPT (v1, 2026-12-20)

Synthesized from claude-global-library agents + skills:
solution-architect, python-backend-engineer, database-engineer, mcp-server-engineer,
context-engineering-agent, context-faithfulness-engineer, api-security-auditor, iam-security-engineer,
india-cyber-compliance-architect, algorithm-complexity-analyst, performance-testing-engineer,
acceptance-testing-bdd-engineer, integration-testing-engineer, production-readiness-reviewer,
architecture-conformance-auditor, consensus-agent, rust-systems-engineer, c-cpp-systems-engineer,
heterogeneous-systems-engineer.
Skills consulted: mcp-server-engineering-core, context-window-optimization-core,
differential-context-routing-core, multi-agent-context-isolation-core, vector-database-core,
information-retrieval-mastery-core, memory-alignment-vectorization-core, heterogeneous-computing-core,
rust-ownership-formal-core, c-language-foundations-core, cpp-language-foundations-core.

## 0. MISSION
Make Dashanan a complete, elite, secure, fully tested dynamic memory orchestration engine that any AI
(Claude Code, Cursor, agents) can attach to through MCP, with local compute through intel-arc
(/v1/embeddings, /v1/chat/completions on Arc GPU/NPU/CPU).

## 1. STANDING RULES (non-negotiable)
1. Architecture conformance: domain/ MUST NOT import infrastructure/ (AST fitness test already exists).
   Layering: domain -> application -> infrastructure -> api. Run the conformance tests every change.
2. Red-first testing: every fix/feature starts with a failing test; then implement. Tests named
   test_<function>_<scenario>_<expected>. Always cover positive, negative, edge. Use hypothesis for
   invariants (score in [0,1], Promote>Compress>Archive, tenant isolation, no cross-tenant read).
3. Honesty: no invented numbers. Performance claims only from measured benchmarks (before/after).
4. Security by default (fail-closed): tenant isolation structural (per-tenant collections, never a
   filter), JWT scope check per route, OWASP API Top 10 (BOLA/BOPLA), request body size cap (413),
   rate limit (429 + Retry-After), constant-time secret compares, no secrets in logs, audit log with
   PII hashed (CERT-In style: timestamp, tool/route, actor, outcome).
5. DPDP Act 2023: data minimization in output schemas (return only fields the task needs); erasure
   cascade + crypto-shredding; residency check BEFORE any outbound embedding/LLM call; default local.
6. MCP protocol (mcp-server-engineering-core):
   - JSON-RPC 2.0; lifecycle: initialize request -> response -> notifications/initialized; nothing
     else before it. Capabilities advertised must match what is served.
   - Tools: tools/list + tools/call; inputSchema JSON Schema type=object, EVERY property has a
     description; description states what + when to use it. ToolAnnotations: readOnlyHint,
     destructiveHint, idempotentHint, openWorldHint (defaults are unsafe by design - set explicitly).
   - isError:true = business failure inside a valid result (model can reason about it);
     JSON-RPC error object = protocol failure (-32602 etc.). Never swap them.
   - Idempotency keys for create-style tools (remember): key generated once per intent, persisted
     key->outcome, replay returns original result. Never per-attempt keys.
   - Narrow before you bound: filter first, paginate after (never filter-after-paginate).
   - Transport: stdio for local single-client; Streamable HTTP for shared/multi-tenant.
     Claude Code registration: project .mcp.json or user ~/.claude/settings.json mcpServers.
     Config edits: re-read before write, atomic temp+rename, optimistic version/lock.
7. Context/retrieval (context-window-optimization-core, vector-database-core, IR):
   - Budget-fitted assembly stays greedy value-density (O(n log n)); token_budget cap 262144.
   - Provenance travels with retrieval (include_provenance default true).
   - RRF (k=60) ranks during assembly; the persisted TaskRelevance term uses raw normalized cosine,
     never the set-relative RRF score (OAQ-5).
   - Cosine normalization is adapter-calibrated min-max per model_id (HLD 12G, OAQ-19).
   - Record model_id with every vector; embedding model change = full Zone 6 rebuild.
   - Vector: flat exact cosine below n<1e4; HNSW (M=16, efC=200, efS=64) at/above; BM25 (k1=1.5,
     b=0.75) inverted index + RRF fusion, candidate_k=100.
   - Deterministic tie-break AC-023: newest updated_at first, then lowest item_id.
8. Language / performance strategy (rust-systems-engineer, c-cpp-systems-engineer,
   heterogeneous-systems-engineer, memory-alignment-vectorization-core):
   - Python stays the core (domain, api, orchestration) for correctness and test velocity.
   - Before any native rewrite: profile + benchmark. First fast path is numpy (BLAS/SIMD backed)
     for cosine scoring; then, only if measured insufficient, a Rust extension (PyO3 + maturin,
     abi3) or C++ (pybind11). Always keep a pure-Python reference path and test parity between them.
   - Native rules: Rust for new native code (ownership soundness; unsafe isolated + documented +
     Miri where possible; py.allow_threads to release the GIL during search); C/C++ only where the
     toolchain requires it (no UB, RAII, no raw owning pointers).
   - Data layout: 64-byte cacheline awareness, structure-of-arrays for vector floats, avoid false
     sharing on concurrent index updates (pad per-shard counters), alignment for SIMD loads,
     zero-copy buffers across FFI (memoryview/slice), overflow-checked arithmetic.
   - Storage: Shape A = SQLite (WAL mode, explicit indexes, one file per deployment, migrations
     idempotent); Shape B = Postgres with psycopg pool (already ADR-020), circuit breaker.
   - Heterogeneous: embeddings + generation go through intel-arc runner HTTP; Dashanan stays
     device-agnostic. No direct GPU/NPU code inside Dashanan.
9. Observability/ops: structured logs, /metrics, /healthz (liveness) + /readyz (real adapter state),
   SLOs per HLD 12E; measure context-assemble p99, vector search p99, write p99 under load.

## 2. GAP REGISTER (from audit, 2026-12-20)
G1 P0 Shape A (offline embedded) incomplete: only Postgres adapters for Episodic / Semantic /
   Provenance / Consolidation; without Postgres /readyz shows them degraded. HLD Section 2 promises
   embedded SQLite for Zone 2/3/4/5/7 + filesystem Zone 8.
G2 P0 EmbeddingProvider (ADR-015) absent: no adapter class; host must pass query_embedding;
   write path does not embed/index items into Zone 6; assemble(task) cannot embed. intel-arc
   /v1/embeddings (all-minilm-l6-v2) is the local implementation.
G3 P0 No MCP server (dashanan.mcp): the universal delivery surface is missing.
G4 P0 No lifecycle workers in Shape A: NoOpEventBus drops events; rotation/compression/archive/
   capacity+age backstop, provenance outbox relay, index maintenance never run on their own.
G5 P1 Hardening: no request-body size cap; no rate limiting (openapi advertises 429); tenant
   credential verification is a no-op when signing key is None (library default - fail-open);
   outbound provider residency gate only exists on the tenant record.
G6 P1 Performance: InMemoryVectorIndex is a flat Python O(n) cosine loop per query (no numpy fast
   path, no HNSW switch); no cache layer; assemble p99 unmeasured at scale.
G7 P1 Evidence/docs: AC-001..AC-023 need an executable evidence matrix; CHANGELOG/README/HLD
   status tables must reflect implemented state; integration suite needs Docker daemon running.

## 3. DELIVERABLE PHASES (execute in order)
Phase 1 - Shape A offline completeness (G1):
  - In-memory / SQLite adapters for Episodic, Semantic (conflict-aware), Provenance; Zone 8
    manifest/consolidation index. Wire into api/composition (Shape A auto when Postgres missing or
    explicit DASHANAN_SHAPE=A). /readyz all 8 healthy with no network.
  - Tests: port-contract parity vs SQL adapters, persistence across restart (file SQLite),
    tenant isolation, erasure cascade, restart WAL replay.
Phase 2 - Embeddings + Zone 6 auto-index (G2):
  - EmbeddingProvider port (domain); ArcEmbeddingProvider (POST <base>/v1/embeddings, model
    all-minilm-l6-v2 default, timeout, retry, circuit breaker, model_id recorded, residency gate
    before every call). Fake provider for tests.
  - Write path: embed item -> hybrid index upsert (vector + lexical); assemble(task) embeds query
    when query_embedding missing; provider down -> degraded=true, not 500.
  - Tests: fake provider, provider down (degraded), dimension mismatch rejected, model change ->
    rebuild, residency denial, batch write.
Phase 3 - MCP server (G3): dashanan.mcp package.
  - stdio + Streamable HTTP transports; tools: memory_remember (idempotency key, annotations
    readOnly=false destructive=false openWorld=false), memory_recall (readOnly=true; wraps
    context.assemble), memory_forget (destructive=true), memory_stats (readOnly=true); resources:
    dashanan://zones. Prompts optional.
  - JSON-RPC lifecycle exact; schema descriptions; isError vs protocol errors; narrow-before-bound;
    output PII minimization; audit log.
  - Tests: protocol handshake, schema validation, idempotency replay, tool error envelopes,
    stdio smoke, HTTP smoke, Claude Code .mcp.json registration snippet in docs.
Phase 4 - Shape A lifecycle workers (G4):
  - In-process scheduler thread/asyncio task: rotation deadline sweep, fast-track compress+archive
    (payload < 64 tokens, OAQ-12), capacity + max-age backstop (OAQ-4), provenance outbox relay,
    index maintenance; single-writer lock; graceful shutdown; idempotent restarts.
  - Tests: promotion-before-eviction (ADR-016), threshold invariant, backstop triggers, relay
    drains outbox, restart safe.
Phase 5 - Hardening + performance (G5, G6):
  - Body cap (413), rate limiter (429 + Retry-After), tenant credential fail-closed default for the
    API host, residency gate enforcement, BOLA/BOPLA tests, oversized/deep JSON tests.
  - Vector: numpy fast path (float32 SoA) + optional hnswlib switch at n>=1e4; benchmark harness
    (pytest-benchmark) recording p50/p99 before/after; assemble + search budgets from HLD 12E.
Phase 6 - Acceptance evidence + docs (G7):
  - tests/acceptance matrix mapping AC-001..AC-023 to executable tests; e2e: intel-arc local model
    via Dashanan MCP (remember -> recall -> answer uses a fact outside the model window);
    Docker integration suite green when daemon is up; update README/CHANGELOG/HLD status;
    production-readiness checklist; full suite + mypy + ruff.

## 4. DEFINITION OF DONE (elite bar)
- 8/8 zones healthy in Shape A without network; MCP server installable + registered in Claude Code.
- Every AC has an executable test; positive/negative/edge + property + adversarial + concurrency +
  restart suites pass; integration suite passes with Docker.
- Security review pass: BOLA/BOPLA, JWT, body/rate limits, residency, audit logs, no secrets in logs.
- Measured benchmarks committed (assemble p99, search p99, write p99, memory footprint) with the
  before/after for any native/numpy change.
- Docs synchronized (README, HLD status, CHANGELOG), version bumped.
