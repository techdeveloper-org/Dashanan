# Dashanan

**Dashanan** (दशानन — "the ten-headed one") is a reusable, engine-agnostic **dynamic memory orchestration engine** for AI / LLM context systems.

Named after the mythological figure with ten heads, Dashanan gives any AI system that plugs it in a form of **unlimited, structured memory**: instead of stuffing everything into one flat context window, it distributes and rotates context across **8 specialized, dynamically managed memory zones**, orchestrating what moves between them, what gets compressed, what gets promoted, and what gets retrieved — at a depth a single context window cannot sustain on its own.

> **"Wait, Dashanan means TEN heads — why only 8 zones?"** Good catch, this is intentional, not a mistake. The project keeps the mythological **10-headed** name, but during architecture review two pairs of the original 10-zone technical design were deliberately consolidated into one zone each — the *name* stayed at 10, the *engineering* went to 8:
> - **Temporal** merged into **Episodic** (time-anchoring became a per-entry attribute, not its own zone)
> - **Summary/Compressed** merged into **Consolidation** (compression is a *mechanism* Consolidation applies to aged data, not a separate storage zone competing with it)
>
> Full rationale: [`docs/orchestration/01-vision-and-prd.md`](docs/orchestration/01-vision-and-prd.md).

> ⚠️ **Status (updated 2026-12-21, v0.4.18 — see [`CHANGELOG.md`](CHANGELOG.md) for the full version
> history):** Three sprints are implemented and merged. **Sprint 1** (Working/Episodic/
> Retrieval-Index/Provenance zones, Memory Score, rotation state machine, WAL/outbox gate) landed
> 2026-09-19. **Sprint 2** (Semantic/Procedural/Entity/Consolidation zones — Zones 3/4/5/8) landed
> 2026-09-20. **Sprint 3** landed 2026-09-21: a real FastAPI wire/API host
> (`src/dashanan/api/`, 32 endpoints, JWT bearer auth, closes the security-wiring gap this README
> used to flag as open — see `DSHN-60`/[GitHub #20](https://github.com/techdeveloper-org/Dashanan/issues/20),
> now closed), Shape B deployment infrastructure (`docker-compose.yml` — Postgres/Redis/Qdrant/
> OpenSearch/S3, a real migration runner with per-zone least-privilege DB roles), the FR-013
> conflict-detection sweep wired into the application-layer write path, and the first real
> end-to-end integration suite wiring the live API host to a real, live Postgres connection.
>
> **Update (2026-09-22) — FR-013 API-layer reachability (GitHub [#23](https://github.com/techdeveloper-org/Dashanan/issues/23)):**
> The `predicate`/`subject_scope`/`retrieval_context_hash` wire schema
> (`docs/phase-1.5-api/fr013-predicate-schema-design.md`, v7, 9.8/10, 7 independent review rounds)
> is now wired into `POST /memory/write` — `_do_write` normalizes `zone_hint` via
> `_WIRE_TO_DOMAIN_ZONE` and routes Zone 3/5 writes into the conflict-detection sweep. The same day
> also fixed `SqlProvenanceRepository`/`SqlSemanticRepository` crash-and-never-commit bugs against
> real Postgres.
>
> **Known, disclosed gaps** (see [`CHANGELOG.md`](CHANGELOG.md)'s `[UNRELEASED]` section for the
> current, authoritative list — do not treat this README bullet as more current than that file):
> `AR1-S3-G3` — the API host shares one `psycopg.Connection` across zones, not safe for concurrent
> writes without real pooling (FR-015 follow-up, not started).

> **v0.4.18 status update:** audit v13 fix: MCP HTTP ab fail-closed hai — non-loopback host
> ya multi-tenant (`DASHANAN_MCP_TENANTS`) bina `DASHANAN_MCP_REQUIRE_AUTH=1` start nahi hota;
> live WAL replay test bhi add hua. See `docs/elite/elite-audit-v13.md`.
>
> **v0.4.17 status update:** audit v12 fixes: MCP protocol methods/errors ab audit log me
> (hashed actor), aur startup par embedding model change detect hote hi Zone 6 automatic
> incremental full rebuild hota hai (source zones se). See `docs/elite/elite-audit-v12.md`.
>
> **v0.4.16 status update:** audit v11 fixes: `/zones` + `/zones/{zone}` real per-zone item
> counts/capacity/utilization and real Shape A/B health; `forceZoneSweep` executes real
> lifecycle jobs asynchronously; HNSW AC-023 tie-break (newest updated_at, lowest item_id)
> for both backends; root `.mcp.json` registration file validated by a real stdio test.
> See `docs/elite/elite-audit-v11.md`.
>
> **v0.4.15 status update:** audit v10 fixes: `/readyz` ab real external adapter health probes
> (Qdrant/OpenSearch/Redis/S3/local object store), S3 `put_if_absent` no-overwrite + conditional
> create, token_budget 262144 domain cap, JSON structured logging entry points, extended AST
> layer fitness rules, HLD status synced. See `docs/elite/elite-audit-v10.md`.
>
> **v0.4.14 status update:** ab koi assumed platform/scope fact nahi: in-process TLS/mTLS
> (MCP HTTP + API TLS kwargs), Redis Zone 1 working repository, S3 SigV4 Zone 8 object store,
> aur per-request SQL Shape B orchestrator (SQL fetch paths + `Depends(get_memory_orchestrator)`)
> sab implemented aur live-tested hain. See `docs/elite/elite-audit-v9.md`.
>
> **v0.4.13 status update:** v7 ke residuals bhi closed: live intel-arc e2e `memory_ask`
> proved (`E2E_OK`), Shape B Qdrant/OpenSearch Zone 6 adapters implemented + live Docker
> tested, MCP HTTP bearer-JWT auth (401/403, token-derived tenant), arbitrary Zone 6 source
> item ids via reversible encoding, per-tenant sharded index locks, cross-platform hnswlib
> tag tests. See `docs/elite/elite-audit-v8.md`.
>
> **v0.4.12 status update:** audit v7 closed the last prompt-level gaps: Zone 6 now rebuilds
> from owning zones (reindex + lifecycle maintenance) and keeps a SQLite derived cache that
> reloads after restart; Streamable HTTP has per-client sessions with multi-tenant allowlist
> routing (`DASHANAN_MCP_TENANTS`, `X-Dashanan-Tenant`); MCP idempotency persistence merges
> concurrent instances under a lock file; e2e demo answers through MCP `memory_ask`; project
> declares `dashanan-mcp`/`dashanan-api` console scripts. See `docs/elite/elite-audit-v7.md`.
>
> **v0.4.11 status update:** v5 ke saare documented partials closed: MCP `memory_ask`
> (assembled memory + configured chat provider, residency-gated), snapshot-based stable
> `searchMemory` cursors (concurrent writes safe, TTL + bounded store), asynchronous
> `reindexZone` via background job runner with `/jobs/{id}` polling, cross-platform
> `install_hnswlib.py` (wheel tag matching fixed + `--status` + platform docs), and full
> suite verified with Docker + Redis up (0 skipped). See `docs/elite/elite-audit-v6.md`.
>
> **v0.4.10 status update:** audit v5 closed the remaining code-level gaps (assemble provenance
> + stored score terms, degraded flags when the embedding provider is down, SQLite persistence
> for Zone 4/5, AC-012 compressed pass-through in fast-track/backstop, real `listZoneItems` /
> `reindexZone` / search cursor pagination, lock-guarded vector and hybrid indexes, optional
> `ArcChatClient` with residency gate). See `docs/elite/elite-audit-v5.md`.
>
> **v0.4.9 status update:** Shape A is fully offline and complete (8-zone `/readyz` probes,
> SQLite persistence for Working/Episodic/Semantic/Provenance/manifest incl. subject erasure,
> local intel-arc embeddings with calibration + L1 cache + optional Redis L2, lifecycle workers
> with RotationEngine timer wheel, MCP server over stdio and compliant Streamable HTTP with
> forget/resources/provenance/audit, real `/metrics`, 413/429/deep-JSON hardening, offline DPDP
> erasure cascade, 23 SRS ACs with executable tests, 2071+ tests green). See `CHANGELOG.md`,
> `docs/elite/elite-audit-v4.md` and `docs/elite/production-readiness.md`.

## Quick start — offline local AI (Shape A)

Shape A runs entirely on your machine: no Postgres, no Docker, no cloud. It gives
Claude Code (or any MCP client) memory backed by a local intel-arc model runner
(LLM + `all-minilm-l6-v2` embeddings).

### 1. Start the local model runner (intel-arc)

```bash
setx ARC_RUNNER_MODELS_DIR C:\ai-models\arc-runner          # hot models on fast disk
arc-runner serve --host 127.0.0.1 --port 11434 --default-model qwen-2.5-coder-3b
```

`POST http://127.0.0.1:11434/v1/embeddings` with model `all-minilm-l6-v2` is what
Dashanan uses for local embeddings (384-d).

### 2. Run Dashanan as an MCP server (stdio)

```bash
cd Dashanan
export PYTHONPATH=src
export DASHANAN_EMBEDDING_URL=http://127.0.0.1:11434   # omit for lexical-only retrieval
python -m dashanan.mcp
```

Tools exposed: `memory_remember`, `memory_recall`, `memory_stats` — details in
[`docs/mcp-server.md`](docs/mcp-server.md).

### 3. Attach it to Claude Code

`.mcp.json` in your project directory:

```json
{
  "mcpServers": {
    "dashanan-memory": {
      "command": "python",
      "args": ["-m", "dashanan.mcp"],
      "env": {
        "PYTHONPATH": "C:/path/to/Dashanan/src",
        "DASHANAN_EMBEDDING_URL": "http://127.0.0.1:11434"
      }
    }
  }
}
```

Or from the CLI: `claude mcp add dashanan-memory python -m dashanan.mcp`.

### 4. Optional: HTTP API and lifecycle workers

```bash
export DASHANAN_TENANT_CREDENTIAL_SIGNING_KEY=<hex, at least 32 bytes>
export DASHANAN_JWT_SIGNING_KEY=<hex, at least 32 bytes>
export DASHANAN_API_HOST=127.0.0.1 DASHANAN_API_PORT=8000
export DASHANAN_LIFECYCLE_INTERVAL=30        # in-process TTL sweep + rotation + backstop
python -m dashanan.api.main
```

Other Shape A knobs: `DASHANAN_MAX_BODY_BYTES` (HTTP body cap, default 1048576 → 413),
`DASHANAN_DISABLE_NUMPY=1` (force the pure-Python cosine path),
`DASHANAN_LIFECYCLE_EPISODIC_CAPACITY` / `DASHANAN_LIFECYCLE_EPISODIC_MAX_AGE`
(see [`docs/lifecycle-workers.md`](docs/lifecycle-workers.md)). Optional: `python scripts/install_hnswlib.py` installs the vendored hnswlib wheel;
`DASHANAN_REDIS_URL`
uses the Redis L2 assembled-context cache (`pip install ".[redis]"`), and
`scripts/calibrate_f_cap.py --db <sqlite>` derives an evidence-based f_cap suggestion from
persisted access-count telemetry.

### Current evidence at a glance

- Full test suite with Docker running: **1939 passed, 0 skipped** (`python -m pytest tests -q`).
- Live MCP stdio + intel-arc `all-minilm-l6-v2`: remember → indexed, recall → `degraded=false`.
- Vector index with numpy fast path: p50 2.240 ms vs 382.324 ms reference at n=10,000
  (`scripts/bench_vector_index.py`).
- HTTP API over loopback: `/readyz` p50 1.046 ms, `/memory/write` p50 9.963 ms with embeddings
  (`scripts/bench_api.py`).
- Acceptance-criteria evidence matrix: [`docs/elite/ac-evidence-matrix.md`](docs/elite/ac-evidence-matrix.md).

## What problem does this solve?

Every AI/LLM application eventually hits the same wall: the model's context window is finite, but real conversations, agents, and long-running tasks generate context that keeps growing — conversation history, retrieved documents, tool outputs, intermediate reasoning, user preferences, long-term facts. Naive approaches either:
- truncate/forget older context (losing important information), or
- stuff everything into the window (wasting tokens, degrading attention, hitting hard limits).

Dashanan instead treats memory as a **living, orchestrated system** with multiple specialized zones, each with its own retention, compression, promotion/demotion, and retrieval policy — so an AI system using it can hold a much larger *effective* context, without needing a larger context window.

## The Eight Heads — memory zones (working model, subject to the architecture phase)

1. **Working** — the active, in-flight context for the current task
2. **Episodic** — recent turn-by-turn interaction history, time-anchored (absorbs the former separate "Temporal" zone as a per-entry attribute)
3. **Semantic** — durable facts and knowledge extracted from interactions
4. **Procedural** — learned task/workflow patterns and how-to knowledge
5. **Entity** — structured knowledge about people, objects, and concepts referenced over time
6. **Retrieval-Index** — the searchable index layer used to pull relevant memory back in
7. **Provenance / Audit** — where each piece of memory came from and how it was derived
8. **Consolidation** — long-term, cross-session consolidated store (absorbs the former separate "Summary/Compressed" zone: compression is a mechanism Consolidation applies, not its own zone)

A central **Memory Score** formula (`MemoryScore = w1·Recency + w2·Frequency + w3·Importance + w4·UserAffinity + w5·TaskRelevance + w6·ProvenanceConfidence`) drives rotation between these zones — promoted, compressed, or archived — under an orchestration policy, rather than context living statically in one place. See `docs/orchestration/01-vision-and-prd.md` for the full formula and rotation-policy definition.

## Goals

- **Engine-agnostic**: usable as an embeddable library/SDK by any AI system or agent framework, not tied to one model provider.
- **Deep, not flat**: structured, multi-zone memory instead of one undifferentiated context blob.
- **Scales to long-running context**: designed to support much longer effective sessions/tasks than a single context window allows.
- **Reusable as a product**: a general-purpose memory engine other AI products can adopt.

## Getting started

Sprints 1-3 are implemented (see the Status callout above and Local development below) — this is
a real, installable, tested Python library with a real FastAPI wire host and Shape B deployment
infrastructure, not a pre-implementation planning repo. FR-013's remaining API-layer wiring
(GitHub #23) is designed and implementation-ready, not yet implemented.

Recommended reading order for someone new to the project:
1. **This README** — problem statement, the 8-zone model, goals.
2. [`SRS.md`](SRS.md) — the canonical requirements specification (13 FRs, 15 NFRs, 23 ACs): what the system is required to do.
3. [`docs/phase-1-architecture/HLD.md`](docs/phase-1-architecture/HLD.md) — the High-Level Design: how it's built, with 19 ADRs covering every major technology and mechanism choice.
4. [`docs/phase-1.5-api/openapi.yaml`](docs/phase-1.5-api/openapi.yaml) — the concrete API contract.
5. The remaining `docs/phase-*` directories (see Repository layout below) for validation, sprint planning, and pre-implementation routing, in phase order.

## Local development

**Sprint 1** (2026-09-19): 11 stories under `src/dashanan/`, Shape A (embedded library, in-process,
no network) per HLD Section 2 — Memory Orchestrator facade, Zones 1/2/6/7, MemoryScore engine,
rotation state machine, WAL/outbox write-path gate. DASH-STORY-004/005/006/007 initially failed a
real adversarial P1 security review (a live-reproduced cross-tenant data leak, a forgeable
write-path attestation, an unenforced append-only DB guarantee, a non-functional DPDP erasure
claim) and were remediated and re-verified before merging — `docs/phase-A6-harness/` for the
harness policy, Jira `DSHN-55`..`DSHN-58` for the trail.

**Sprint 2** (2026-09-20): Zones 3/4/5/8 (Semantic/Procedural/Entity/Consolidation) with
`EntityOwnershipSpecification` ownership/classification gates, object-store archival, and DPDP
erasure-cascade extension.

**Sprint 3** (2026-09-21): a real FastAPI wire host (`src/dashanan/api/` — JWT bearer auth,
tenant-scope enforcement, 32 endpoints), Shape B deployment infra (`docker-compose.yml`, a real
migration runner binding per-zone least-privilege DB roles to real env-sourced LOGIN credentials),
the FR-013 conflict-detection sweep wired into the application-layer write path, and the repo's
first real end-to-end suite (`tests/integration/test_api_real_postgres_e2e_dash3.py`) wiring the
live API host to a real, live Postgres connection via `docker compose`.

```bash
# Requires Python 3.12+ (NFR-001)
pip install -e ".[dev]"
python -m pytest -v

# Real Postgres/Redis/Qdrant/OpenSearch/S3 stack (Shape B) for the full integration suite,
# including tests/integration/test_api_real_postgres_e2e_dash3.py:
docker compose up -d
```

1744 tests pass as of 2026-09-22, including an AST-based architecture-fitness test
enforcing HLD 3.0 invariant 1 (no `dashanan/domain/**` module may import
`dashanan/infrastructure/**`) and real Docker-Postgres regression tests for the DB-role-wiring
fixes (GitHub #22/#24). Run `python -m pytest -v` yourself to reconfirm the current count — this
number is updated manually and can drift; do not treat it as more authoritative than a fresh test
run.

## Repository layout

```
Dashanan/
├── README.md                    <- this file
├── SRS.md                       <- Software Requirements Specification (13 FRs, 15 NFRs, 23 ACs)
├── VERSION                      <- single-line semver, source of truth for the current release
├── CHANGELOG.md                 <- Keep a Changelog format, full version history
├── docker-compose.yml            <- Shape B stack: Postgres/Redis/Qdrant/OpenSearch/S3
├── docs/
│   ├── orchestration_prompt.md  <- index into the 3-file orchestration bundle
│   ├── orchestration/           <- 01-vision-and-prd.md, 02-architecture-workflow.md, 03-agent-registry.md
│   ├── phase-1-architecture/    <- HLD.md, context-delivery-plan.md
│   ├── phase-1.5-api/           <- openapi.yaml, FR-013 predicate schema design, + test/review artifacts
│   ├── phase-2-validation/      <- joint BA/PM/SA blueprint validation
│   ├── phase-6-sprint-planning/ <- backlog_draft.json, sprint_plan.json, jira_setup_report.json
│   ├── phase-7-routing/         <- AR.0-AR.5 agent-task routing (Sprints 1-4) + implementation prompts
│   └── phase-8-alignment/       <- pre-implementation self-review + consensus gate records
├── uml/                          <- Mermaid diagrams (context, component, deployment, class, state, data-flow, sequence)
├── drawio/                       <- same diagrams as editable .drawio XML
├── src/dashanan/
│   ├── api/                      <- Sprint 3: real FastAPI wire host (JWT auth, 32 endpoints)
│   ├── domain/, application/, infrastructure/  <- Sprints 1-3: all 8 zones, orchestrator, DB layer
├── tests/                        <- 1744 tests, including tests/integration/ (real Postgres e2e, cross-zone, adversarial suites)
└── pyproject.toml                <- pip install -e ".[dev]" — see Local development below
```

## Contributing

This repo follows an issue-first workflow: open a GitHub issue describing the defect or change
before making it, land the fix/feature referencing that issue number in the commit message, and
close the issue from the commit (see the recent commit history and `CHANGELOG.md` for examples —
GitHub #20, #22-#25). Every SRS requirement change is recorded append-only in `SRS.md`'s Change
Log (§6), and every notable code change is recorded in `CHANGELOG.md`'s `[UNRELEASED]` section
before being rolled into a versioned release.

## License

Licensed under the [MIT License](LICENSE).
