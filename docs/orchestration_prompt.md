# DASHANAN — REAL END-TO-END TESTING ORCHESTRATION BUNDLE

**Generated:** 2026-12-22 by `prompt-generation-expert` (library v29.119.0, KG built 2026-11-22)
**Project:** Dashanan v0.4.18 — reusable, engine-agnostic dynamic memory orchestration engine for AI/LLM context systems (8 memory zones behind a central Memory Orchestrator)
**User request (verbatim):** *"is project ko samjho and isko full testing karo real end to end taki pata chale ki ye project kaha tak bana and kya kya baaki hai"*
**Repo root:** `C:\Users\techd\Documents\workspace-spring-tool-suite-4-4.27.0-new\Dashanan`
**Library home (absolute, do NOT use `~/.claude/`):** `C:\Users\techd\Documents\workspace-spring-tool-suite-4-4.27.0-new\claude-global-library`

---

## PRE-FLIGHT ANSWERS RECORDED (user replied: "full bhai full testing")

| Node | Question | Answer | Consequence |
|---|---|---|---|
| **D01** | Greenfield or Brownfield? | **Brownfield** (existing 131-file codebase, v0.4.18, HEAD `3fdcbfa`) | branch `D01::B2` |
| **D02** | Reverse-engineer the codebase into requirements? | **YES** — as an **as-built gap assessment**, NOT requirements authoring (`SRS.md` already exists: 13 FRs, 15 NFRs, 23 ACs) | branch `D02::B2`, narrowed to `reverse-engineering-analyst` only (documented deviation below) |
| **D03–D09** | Phases 0, 1, 1.5, 2, 3, 4, 5 | **SKIP** — every artifact already exists in-repo (`docs/phase-0-output/`, `docs/phase-1-architecture/HLD.md`, `docs/phase-1.5-api/openapi.yaml`, `docs/phase-2-validation/`, `docs/phase-6-sprint-planning/`, `docs/phase-7-routing/`, `docs/phase-8-alignment/`) | `D03::B1 … D09::B1` |
| **D10** | Phase 6 Sprint Planning | **SKIP** — not re-run; no new Jira sprint exists for this engagement, so **no `Jira Ticket:` headers are issued anywhere in this bundle** | `D10::B1` |
| **D11 / D12** | Phase 7 routing / Phase 8 alignment | **SKIP** — those artifacts already exist from the sprint they served; this run is a verification engagement, not a new sprint | `D11::B1`, `D12::B1` |
| **D13** | Complexity | **ENTERPRISE** — 28 agents across 8 domains, PII + auth surface (DPDP-regulated) | branch `D13::B3` |
| **D14** | Collaboration pattern | **Pattern 42 — Quality Engineering & Software Testing Pipeline** (lead domain `quality-testing`, lead agent `test_management_agent`, lead math `testing_mathematics_expert`) | branch `D14::B26` → `pattern:42` |
| **D15** | Security depth | **CRITICAL** (auth + PII + DPDP) → **FULL F.1–F.6** | branch `D15::B2` |
| **D16** | Anti-hallucination gate | **ALWAYS** (no skip clause) | branch `D16::B1` |
| **D17** | Context engineering | Enterprise → context-engineering-agent … **but Phase 1 already ran, so its Phase-1.5 handoff payload IS the Context Delivery Plan** → Phase A.5 SKIPPED, `docs/phase-1-architecture/context-delivery-plan.md` injected instead | `D17::B1` emit, then Phase-1 skip rule |
| **D18** | Architecture & validation gate | **Phase 1 already ran** (HLD approved 2026-09-17, consensus APPROVED) → Phase A SKIPPED | branch `D18::B2` |
| **D19** | Squad-lead routing | Enterprise → orchestrator-agent directs the run | branch `D19::B1` |
| **D21** | Harness gate | **ACTIVATE** (Enterprise) → A.6 / A.6.1 / H emitted. **A.6 and A.6.1 already produced** `docs/phase-A6-harness/harness_control_policy.json` + `resource_elastic_policy.json` (2026-09-19) → injected, not re-run; **Phase H runs** | branch `D21::B1` |
| **D22** | Self-correction (SC.1–SC.3) | Always traversed; **fires only on a gate REJECT** — auto-RCA → Correction ADR → repair → re-run, ≤ 3 iterations (ADR-9) then escalate to the human | conditional |
| **D23** | Cross-domain invariant re-validation (IV.1–IV.2) | **PRUNE** — no cross-domain DIRTY semantic-invariant marks exist for this run | prune |
| **D20** | Terminal assembly | **ALWAYS** | branch `D20::B1` |

### Documented deviations from the default gate list (honest, not silent)
1. **`solution-architect` / `consensus-agent` / `context-engineering-agent` / `harness-engineering-architect` are NOT in this bundle.** The template's "MUST be in the bundle" list assumes Phase A/A.5/A.6 still have to run. Here Phase 1 already ran and was APPROVED, the Context Delivery Plan exists (`CDP-20260917-01`), and the harness policy exists — so per the Phase-1 Skip Rule this run injects those artifacts instead of re-producing them. **If any test, security, or reliability finding requires an architectural change, the orchestrator MUST dispatch `solution-architect` + `consensus-agent` (binary gate) before that change is implemented.**
2. **D02 narrowed:** the reverse-engineering sub-pipeline (re-0.0 → re-c.3) is scoped to ONE agent (`reverse-engineering-analyst`) doing an as-built assessment against the existing `SRS.md`. `codebase-archaeology-agent`, `ast-graph-engineer`, `impact-analysis-agent`, `codebase-kg-engineer`, `as-built-doc-generator` are NOT dispatched — SRS already exists, so the goal is gap-assessment, not requirements extraction. Recorded gap.
3. **`infrastructure-security-auditor`, `penetration-tester`, `site-reliability-engineer`, `disaster-recovery-architect`, `chaos`-adjacent SRE agents NOT dispatched.** Rationale: (a) the infra surface is a local Docker Compose stack with no cloud/IAM exposure; (b) there is no production deployment, so Ops.2–Ops.5 are deferred at Tier 0/1; (c) `penetration-tester`'s scope is covered by `api-security-auditor` + `auth-security-specialist` against the local stack. Recorded gaps — if the user later deploys, these MUST be added.
4. **Browser-driven D.3a is substituted.** Dashanan has **no rendered frontend** (FastAPI JSON API + MCP stdio/HTTP server + CLI/lifecycle workers). The platform-equivalent live walkthrough is the real-Compose-stack end-to-end run by `e2e-testing-engineer` (real HTTP + MCP calls, real persistence, each golden flow run twice). Stated explicitly in that agent's block.

---

## DECISION TREE TRAVERSAL PATH

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DECISION TREE TRAVERSAL PATH
  D01 →[D01::B2 brownfield]→ D02
  D02 →[D02::B2 Q-RE=yes, narrowed to as-built gap assessment]→ D03
  D03 →[D03::B1 skip Phase 0]→ D04
  D04 →[D04::B1 skip Phase 1 — HLD.md already APPROVED]→ D05
  D05 →[D05::B1 skip Phase 1.5 — openapi.yaml already exists]→ D06
  D06 →[D06::B1 skip Phase 2]→ D07
  D07 →[D07::B1 skip Phase 3 — no UI]→ D08
  D08 →[D08::B1 skip Phase 4]→ D09
  D09 →[D09::B1 skip Phase 5 — SRS/HLD/UML already exist]→ D10
  D10 →[D10::B1 skip Phase 6 — no new Jira sprint]→ D11
  D11 →[D11::B1 skip Phase 7]→ D12
  D12 →[D12::B1 skip Phase 8]→ D13
  D13 →[D13::B3 Enterprise]→ D14
  D14 →[D14::B26 primary domain quality-testing]→ D15   emits: pattern:42
  D15 →[D15::B2 Critical risk (auth/PII/DPDP)]→ D16   emits: phase:F.1..F.6 + threat_modeling_specialist, sast_engineer, secrets_detection_specialist, dependency_vulnerability_analyst, api_security_auditor, auth_security_specialist, crypto_security_specialist, security_compliance_mapper, security_lead_auditor
  D16 →[D16::B1 ALWAYS]→ D17   emits: phase:C, phase:E, agent:hallucination_detector, agent:context_faithfulness_engineer, agent:reliability_auditor
  D17 →[D17::B1 Enterprise]→ D18   emits: phase:A.5, agent:context_engineering_agent   (Phase-1 skip rule: A.5 satisfied by the existing Context Delivery Plan)
  D18 →[D18::B2 Phase 1 already run]→ D19   (Phase A pruned)
  D19 →[D19::B1 Enterprise]→ D21   emits: agent:orchestrator_agent
  D21 →[D21::B1 Enterprise]→ D22   emits: phase:A.6, phase:A.6.1, phase:H, harness_evaluation_engineer   (A.6/A.6.1 satisfied by the committed policy artifacts; H runs)
  D22 →[D22::B1 conditional — fires only on gate REJECT]→ D23   emits: phase:SC.1, phase:SC.2, phase:SC.3 (conditional)
  D23 →[D23::B1 no DIRTY marks]→ D20   prunes: phase:IV.1, phase:IV.2
  D20 →[D20::B1 assemble terminal]→ phase:execution-plan  emits: phase:B, phase:D, phase:G, phase:Ops.1

EXECUTION PLAN
  Active phases : ASSESSMENT(RE) , phase:A.5 (injected) , phase:B (fix lane) , phase:C , phase:D (D.0-D.4) ,
                  phase:H , phase:F (F.1-F.6) , phase:E , phase:Ops.1 , phase:SC.1-SC.3 (conditional) ,
                  phase:G — DECLARED NOT EXECUTED (no production deployment in this engagement)
  Pruned phases : phase:0, phase:1, phase:1.5, phase:2, phase:3, phase:4, phase:5, phase:6, phase:7, phase:8,
                  phase:A, phase:A.6 (artifact injected), phase:A.6.1 (artifact injected), phase:IV.1, phase:IV.2
  Active pattern: pattern:42 (Quality Engineering & Software Testing Pipeline)
  Harness active: YES (D21::B1 — Enterprise) — policy injected from docs/phase-A6-harness/harness_control_policy.json
  Agent blocks emitted: 28 (bundle parts 01-07)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

---

# (1) ORCHESTRATION PROMPT

## YOUR TASK

Understand the **Dashanan** engine end to end and run a **real, executable, full-depth test programme** over it — then report plainly **(a) how much of the product is actually built and verified, and (b) exactly what is still missing**, with evidence, not adjectives.

Concretely, the orchestrator (`orchestrator-agent`) executes this bundle in this order:

1. **ASSESSMENT** — `reverse-engineering-analyst` reads the whole repo and produces an evidence-backed as-built status table for **FR-001…FR-013** and **AC-001…AC-023** of `SRS.md` (`docs/testing/re-assessment-report.md|json`). No claim without a `path:line`.
2. **D.0 Code Quality Gate** (parallel) — `static-analysis-engineer` (mypy strict + ruff + enforcement-coverage matrix), `code-duplication-analyst`, `architecture-conformance-auditor` (layering invariant 1 = no `dashanan.domain` → `dashanan.infrastructure`; 19-ADR drift; I/A/D).
3. **D.1 Strategy Gate (BLOCKING)** — `test-management-agent` authors the IEEE-829 master test plan + risk matrix over the 8 zones / API wire layer / MCP server / lifecycle workers / DPDP erasure path, and flags every computed-value component that needs D.1.5 independent verification.
4. **D.2 Core Testing** (parallel) — `unit-testing-specialist` (coverage, mutation, ground-truth assertions) and `integration-testing-engineer` (**real** `docker compose up -d` stack: Postgres + Redis + Qdrant + OpenSearch + S3, per-zone roles, cross-zone flows, erasure cascade, WAL replay).
5. **D.3 Layer Testing** (parallel) — `api-testing-engineer` (C_api over the 32 openapi operationIds, `(path, method, status)` triples), `e2e-testing-engineer` (live end-to-end flows across API → zones → workers → MCP, each run twice for determinism), `performance-testing-engineer` (SLA via HDR histograms + Little's Law + Welch/Cohen), `security-testing-engineer` (CI gate mechanics: SAST/SCA/secrets + missing-gate findings), `acceptance-testing-bdd-engineer` (AC-001…AC-023 matrix).
6. **D.4 Resilience** — `chaos-engineering-specialist` (hypothesis-first fault injection on Redis/Postgres/S3/DNS + the circuit-breaker cycle, with computed abort bounds).
7. **Phase C Hallucination Gate** (parallel) — `hallucination-detector` + `context-faithfulness-engineer` over every artifact produced above; NLI ≥ 0.95 AND FactScore ≥ 0.95, else retry loop.
8. **Phase B fix lane** — `python-backend-engineer` receives each returned defect with the failing command and fixes it; the owning gate re-runs.
9. **Phase H Harness Eval & Regression Gate (BINARY)** — `harness-evaluation-engineer` builds/executes the eval harness over the public surface with deterministic replay traces and a McNemar regression verdict.
10. **Phase F Security Audit (FULL F.1 → F.6)** — `threat-modeling-specialist` (F.1 BLOCKING) → `sast-engineer` + `secrets-detection-specialist` + `dependency-vulnerability-analyst` (F.2 parallel) → `api-security-auditor` + `auth-security-specialist` (F.3 parallel) → `crypto-security-specialist` (F.4) → `security-compliance-mapper` (F.5) → `security-lead-auditor` (F.6 BINARY).
11. **Phase E Reliability Gate (BLOCKING)** — `reliability-auditor` computes `RS = (NLI × FactScore × DRE × Coverage)^(1/4)`; **RS ≥ 0.95 required**.
12. **Phase Ops.1 Readiness Review (BLOCKING, Tier 0/1)** — `production-readiness-reviewer` issues GO / NO-GO. **Phase G (deploy) is NOT executed** — nothing is promoted anywhere; this is local verification.
13. **Final consolidated verdict** — the orchestrator assembles `docs/testing/FINAL-E2E-STATUS.md` (template written by `test-management-agent`, co-signed by `reverse-engineering-analyst` and `reliability-auditor`) answering the user's two questions in one page, then reports to the user.

**Definition of done for this engagement:** every one of the 28 agent blocks in the bundle has run (or is explicitly recorded as skipped with a reason), every gate verdict is recorded with its artifact path, and `docs/testing/FINAL-E2E-STATUS.md` exists with an honest per-FR / per-AC verdict plus the gap list.

## CONSTRAINTS

```
Tech Stack:      Python >=3.12; FastAPI + uvicorn (wire host), PyJWT (bearer auth), psycopg[binary] + psycopg[pool]
                 (Shape B), cryptography (AES-256-GCM crypto-shredding), optional hnswlib / redis;
                 tests: pytest + pytest-cov + httpx. Shape B stack via docker-compose.yml
                 (Postgres, Redis, Qdrant, OpenSearch, S3). Docker 29.10.2 is installed on this machine.
Platform:        Local (backend library + HTTP API + MCP server + lifecycle workers). No rendered frontend.
Scale:           Single-repo engine; 131 source files, 117 test files; last recorded full run (docs/elite/elite-audit-v13.md)
                 = 2182 passed, 0 skipped, 0 failed in 455.14 s with the Compose stack up.
Timeline:        One bounded verification run; production-ready bar (no "good enough" relaxation of the gates).
Compliance:      DPDP Act 2023 (§4/§8/§33, Rules 2025 Rule 7 72-hour notification), CERT-In Directions 2022
                 (6-hour reporting, 180-day logs in Indian jurisdiction), IT Act §43A/§72A, ISO 27001:2022 mapping;
                 RBI/SEBI regimes are N/A unless a production claim is made (state N/A explicitly, never PASS).
Special Needs:   multilingual context (MeitY Sutra 2 probe note in reliability-auditor), offline/local-only run,
                 no external network targets, no real PII anywhere (synthetic fixtures only).
Hallucination Risk: HIGH — every reported "PASS"/coverage/API figure becomes the user's answer about their own product;
                 a fabricated pass is worse than a reported failure. MEDIUM per artifact, HIGH in aggregate.
Security Risk:   CRITICAL (JWT auth + PII + DPDP erasure + crypto-shredding) → Phase F FULL (F.1–F.6).
Thinking Budget: AUTO — assigned per agent via STEP 4.5 (table below); 250,000 thinking tokens across 28 agent calls
                 plus orchestrator-agent at MAXIMUM (96,000, fable).
```

## ORCHESTRATION INSTRUCTIONS

You are the **orchestrator-agent**. Master KG counts: **539 agents (deduped), 1062 skills (deduped), 105 domains, 78 math masters, 9465 edges across 14 relationship types** (counts source: `knowledge-graph/_master/README.md`, built 2026-11-22 — the bulk `agents_all.json` / `skills_all.json` / `edges_all.json` were **NOT** read in full). Routing used the decision tree (`knowledge-graph/_orchestration-decision-tree/patterns.json`) + the per-domain KG folders for the domains actually used: **`quality-testing`, `code-quality-static-analysis`, `backend-engineering`, `anti-hallucination`, `cybersecurity`, `harness-engineering`, `sre-production-operations`, `reverse-engineering`**. All agent-skill connections, coordination pairs, math delegations and skill prerequisites for THIS task were resolved from that domain-scoped KG graph — no individual `agent.md` or `SKILL.md` was read to make a routing decision.

```
COMPLEXITY: Enterprise
COLLABORATION PATTERN: Pattern 42: Quality Engineering & Software Testing Pipeline
MASTER KG: [539 agents (deduped), 1062 skills (deduped), 105 domains, 78 math masters | Counts source: knowledge-graph/_master/README.md | Routed via: decision tree + per-domain KG | Built: 2026-11-22 | Library: v29.119.0]
DOMAINS DETECTED:
  quality-testing (Pattern 42 lead)            → test-management-agent (+ 8 specialists)
  code-quality-static-analysis (Phase D.0)     → static-analysis-engineer, code-duplication-analyst, architecture-conformance-auditor
  reverse-engineering (assessment)             → reverse-engineering-analyst
  backend-engineering (fix lane)               → python-backend-engineer
  anti-hallucination (Phase C + E)             → hallucination-detector, context-faithfulness-engineer, reliability-auditor
  cybersecurity (Phase F)                      → threat-modeling-specialist, sast-engineer, secrets-detection-specialist,
                                                 dependency-vulnerability-analyst, api-security-auditor, auth-security-specialist,
                                                 crypto-security-specialist, security-compliance-mapper, security-lead-auditor
  harness-engineering (Phase H)                → harness-evaluation-engineer
  sre-production-operations (Ops.1)            → production-readiness-reviewer
MATH MASTERS (auto-invoked by their specialists — NOT placed in the execution sequence):
  testing-mathematics-expert (opus), code-quality-mathematics-expert (opus), mathematics-engineer (opus),
  cyber-mathematics-expert (opus), reverse-engineering-mathematics-expert (opus), harness-mathematics-expert (opus),
  sre-mathematics-expert (opus), anti-hallucination-mathematician (opus)
SQUAD LEADS: N/A — Pattern 42 routes directly through the quality-testing domain lead (test-management-agent) under the
  orchestrator-agent. No app/aiml/infra squad-lead indirection is used for a verification engagement.
```

### CONTEXT ENGINEERING (Phase A.5 — satisfied by injection)

Differential GSD is active via the **existing Context Delivery Plan `CDP-20260917-01`** (`docs/phase-1-architecture/context-delivery-plan.md`), which already corrected per-agent context budgets (including `python-backend-engineer` 6,000 → **4,500**, because a context budget larger than the agent's own thinking budget is invalid). Every agent block in this bundle carries its `Context Budget` already reconciled against its `budget_tokens`. **No agent receives FULL GSD** — each gets only its named delta chunks. `context-engineering-agent` is not re-run (Phase-1 skip rule); if a budget is genuinely exceeded, the orchestrator flags it and re-routes rather than widening the budget.

### HARNESS POLICY (Phase A.6 / A.6.1 — satisfied by injection)

`docs/phase-A6-harness/harness_control_policy.json` and `resource_elastic_policy.json` already exist and are the policy of record. Every Phase B / fix-lane agent invocation carries:
`Harness Policy: docs/phase-A6-harness/harness_control_policy.json | Stop: gate verdict recorded | Budget: agent Context Budget above | Retry: ≤3 (ADR-9) | Circuit-breaker: open on 3rd consecutive failure → escalate to the human`.

### ARCHITECTURE DECISIONS (existing ADRs this run consumes — no new architecture is authored)

```
ADR-existing-01: Wire host = FastAPI + uvicorn + PyJWT bearer
  Chosen: FastAPI/uvicorn/PyJWT (DASH-STORY-023)
  Why:    hosts the 32 openapi.yaml operationIds; PyJWT is a peer-reviewed primitive rather than a hand-rolled HMAC decoder
  Rejected: hand-rolled auth middleware — forbidden by the project's own application-security guidance
ADR-existing-02: Zone 8 crypto-shredding = AES-256-GCM per-subject envelope encryption
  Chosen: `cryptography` AEAD (DASH-STORY-020)
  Why:    DPDP crypto-shredding requires a peer-reviewed AEAD; OWASP A02 forbids a hand-rolled cipher on hashlib/hmac
  Rejected: hashlib/hmac-based homegrown cipher
ADR-existing-03: Shape B storage = Postgres + psycopg3 pool + Redis L2 + Qdrant/OpenSearch/S3
  Chosen: psycopg[binary] + psycopg[pool] (DASH-STORY-024/028)
  Why:    least-privilege per-zone DB roles applied by the migration runner; pooling sized by Little's Law
  Rejected: single shared DB role; unsized default pool
ADR-existing-04: Test harness = pytest + pytest-cov (+ httpx), Docker Compose for Shape B
  Chosen: pytest (repo-wide) rather than Behave/Cucumber
  Why:    the acceptance matrix already exists as `tests/acceptance/test_acceptance_matrix.py`; adding a BDD framework
          would be churn with no oracle gain
  Rejected: Cucumber-JVM / Behave introduction for this run
```

### THINKING CONFIGURATION (STEP 4.5)

```
THINKING LEVEL ASSIGNMENT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Agent                            | Model  | Role Default        | Override                          | Final      | budget_tokens
---------------------------------|--------|---------------------|-----------------------------------|------------|--------------
orchestrator-agent               | fable  | MAXIMUM             | — (fable is the top tier)         | MAXIMUM    | 96,000
reverse-engineering-analyst      | sonnet | (unlisted) MEDIUM   | Rule 3 cross-domain synthesis     | HIGH       | 10,000
static-analysis-engineer         | sonnet | (unlisted) MEDIUM   | —                                 | MEDIUM     | 5,000
code-duplication-analyst         | sonnet | (unlisted) MEDIUM   | —                                 | MEDIUM     | 5,000
architecture-conformance-auditor | sonnet | (unlisted) MEDIUM   | —                                 | MEDIUM     | 5,000
test-management-agent            | sonnet | HIGH                | —                                 | HIGH       | 10,000
unit-testing-specialist          | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
integration-testing-engineer     | sonnet | MEDIUM              | Rule 3 distributed integration    | HIGH       | 10,000
api-testing-engineer             | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
e2e-testing-engineer             | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
performance-testing-engineer     | sonnet | HIGH                | —                                 | HIGH       | 10,000
security-testing-engineer        | sonnet | HIGH                | —                                 | HIGH       | 10,000
acceptance-testing-bdd-engineer  | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
chaos-engineering-specialist     | sonnet | HIGH                | —                                 | HIGH       | 10,000
python-backend-engineer          | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
hallucination-detector           | sonnet | HIGH                | —                                 | HIGH       | 10,000
context-faithfulness-engineer    | sonnet | HIGH                | —                                 | HIGH       | 10,000
reliability-auditor              | sonnet | EXCELLENCE (opus)   | Rule 1 model cap → XHIGH          | XHIGH      | 20,000
harness-evaluation-engineer      | sonnet | HIGH                | —                                 | HIGH       | 10,000
production-readiness-reviewer    | sonnet | XHIGH               | —                                 | XHIGH      | 20,000
threat-modeling-specialist       | sonnet | HIGH                | —                                 | HIGH       | 10,000
sast-engineer                    | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
secrets-detection-specialist     | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
dependency-vulnerability-analyst | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
api-security-auditor             | sonnet | HIGH                | —                                 | HIGH       | 10,000
auth-security-specialist         | sonnet | HIGH                | —                                 | HIGH       | 10,000
crypto-security-specialist       | sonnet | HIGH                | —                                 | HIGH       | 10,000
security-compliance-mapper       | sonnet | MEDIUM              | —                                 | MEDIUM     | 5,000
security-lead-auditor            | sonnet | XHIGH               | —                                 | XHIGH      | 20,000
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Total thinking budget across 28 agent calls: 250,000 tokens (+ orchestrator-agent 96,000)
Highest level agent: orchestrator-agent @ MAXIMUM | fable | orchestrating the full 28-agent verification programme
Rule 1 caps applied: 1 agent downgraded due to the sonnet model ceiling (reliability-auditor: EXCELLENCE → XHIGH)
EXCELLENCE reserved for opus math masters only (auto-invoked, not in the sequence). MAXIMUM is orchestrator-agent only.
```

### PHASED EXECUTION PLAN (with gates)

```
Group 0   ASSESSMENT        reverse-engineering-analyst                      → re-assessment.md|json      (no gate; feeds everything)
Group 1   Phase D.0         static-analysis-engineer ║ code-duplication-analyst ║ architecture-conformance-auditor   (parallel)
                            GATE: CRITICAL architecture violation (illegal layering edge / new cycle / ADR drift beyond threshold) blocks D.1
Group 1.5 Phase D.1         test-management-agent  → d1-master-test-plan.md + d1-risk-matrix.json
                            GATE (BLOCKING): no D.2/D.3/D.4 dispatch until D.1 is COMPLETE (and its D.1.5 flag list exists)
Group 2   Phase D.2         unit-testing-specialist ║ integration-testing-engineer    (parallel)
                            GATE: D.1.5 PASS for every flagged computed-value component (fresh reviewer instance, isolated context)
Group 3   Phase D.3         api-testing-engineer ║ e2e-testing-engineer ║ performance-testing-engineer
                            ║ security-testing-engineer ║ acceptance-testing-bdd-engineer   (parallel, 5 agents)
                            GATE: coverage ≥ 95% AND DRE ≥ 0.95 AND D.1.5 PASS AND live-stack walkthrough PASS
Group 4   Phase D.4         chaos-engineering-specialist  (after D.3; stack must be restored after each experiment)
Group 4.5 Phase C           hallucination-detector ║ context-faithfulness-engineer   (parallel)
                            GATE: NLI ≥ 0.95 AND FactScore ≥ 0.95 per artifact. On any value below → PHASE C RETRY LOOP (fix → re-run, ≤3 iters,
                                  ADR-9, then escalate to the human). NEVER proceed to Phase D/E with sub-0.95 Phase C scores.
Group 4.7 Phase B fix lane  python-backend-engineer  (invoked on demand by any gate FAIL; serialized per finding set)
Group 5   Phase H           harness-evaluation-engineer  → BINARY gate: zero regressions, pass-rate lower-CI-bound ≥ τ,
                            McNemar p > 0.05, Krippendorff α ≥ 0.80 where an LLM judge is used
Group 6   Phase F.1         threat-modeling-specialist  → BLOCKING: APPROVED only when CRITICAL=HIGH=MEDIUM=LOW=INFO=0
Group 6.2 Phase F.2         sast-engineer ║ secrets-detection-specialist ║ dependency-vulnerability-analyst   (parallel)
Group 6.3 Phase F.3         api-security-auditor ║ auth-security-specialist   (parallel)
Group 6.4 Phase F.4         crypto-security-specialist
Group 6.5 Phase F.5         security-compliance-mapper (BLOCKS if any F.1–F.4 artifact is missing)
Group 6.6 Phase F.6         security-lead-auditor  → BINARY verdict: APPROVED only at Critical=High=Medium=Low=Info=0
                            (only permitted exceptions: an external-library Low and a documented Info, each with a named risk owner);
                            ≤3 retry iterations (ADR-9) then human escalation — never auto-approve
Group 7   Phase E           reliability-auditor  → RS ≥ 0.95 AND coverage ≥ 95% AND DRE ≥ 0.95  (BLOCKING)
                            GATE: RS < 0.95 → PHASE E RETRY LOOP (route back to C / D / F, ≤3 iterations, then escalate to the human)
Group 8   Phase G           NOT EXECUTED — no production deployment in this engagement (declared, not skipped silently)
Group 9   Phase Ops.1       production-readiness-reviewer  → two-tier gate, BINARY GO / NO-GO, Tier 0/1 with N/A items reasoned
Group 10  FINAL             orchestrator-agent assembles docs/testing/FINAL-E2E-STATUS.md and reports to the user
```

**Phase SC.1–SC.3 (D22) — self-correction**: on ANY gate REJECT (D.0 / D.1.5 / D.3 / Phase C / Phase H / F.1 / F.6 / Phase E / Ops.1), auto-RCA via `root-cause-analysis-agent` (harness-engineering domain), emit a Correction ADR, repair, re-run the gate. **≤3 iterations (ADR-9), then escalate to the human with the unresolved item(s) and both positions.** Never loop a 4th time automatically.
**Phase IV.1–IV.2 (D23)**: pruned — no DIRTY semantic-invariant marks this run.

### INTERFACE CONTRACTS (from → to, with context budget)

| FROM | TO | INPUT | CONTEXT BUDGET | OUTPUT | ASSUMES | MUST NOT |
|---|---|---|---|---|---|---|
| reverse-engineering-analyst | test-management-agent + D.0 trio | SRS.md + src + tests | 9,000 | `re-assessment.md|json`, `d0-structural-inventory.json` | repo is at HEAD `3fdcbfa` | score test coverage or invent roadmap items |
| D.0 trio | test-management-agent | 3 D.0 reports | 4,500 each | risk-matrix input | findings deduped across the trio | execute code or refactor |
| test-management-agent | all D.2/D.3/D.4 agents | plan + risk matrix + D.1.5 flag list | 9,000 | `d1-master-test-plan.md`, `d1-risk-matrix.json`, `FINAL-E2E-STATUS.template.md` | no D.2 without D.1 | run tests or approve a release |
| D.2/D.3/D.4 specialists | python-backend-engineer | failing tests + exact command + raw output | 4,500 each | reports under `docs/testing/` | stack is up (`docker compose up -d`) | edit `src/` |
| python-backend-engineer | the gate owner that raised the finding | fix + before/after output | 4,500 | fixed code + proof | fix reproduces and the original command passes | edit an oracle or `SRS.md` |
| every prior agent | hallucination-detector + context-faithfulness-engineer | all artifacts + oracles | 9,000 each | `phase-c-*.json` | every claim is citable | remediate or rewrite an artifact |
| hallucination-detector + context-faithfulness-engineer | reliability-auditor | NLI, FactScore, F | 18,000 | RS inputs | Phase C gate PASS | reuse a prior run's numbers |
| D.2/D.3/D.4 + F | reliability-auditor | DRE, coverage, CVSS | 18,000 | `rs-reliability-report.json` | inputs present or BLOCKED | default a missing input |
| security chain F.1→F.6 | security-lead-auditor | F.1–F.5 artifacts | 18,000 | `f6-security_verdict.json` | all F.1–F.5 artifacts exist | override a sub-audit finding |
| F.6 + E + H | production-readiness-reviewer | verdicts + reports | 18,000 | `ops1-prr-verdict.json` | two-tier gate, AND-gate blocking | re-derive RS or the security verdict |
| all | orchestrator-agent | every artifact | — | `docs/testing/FINAL-E2E-STATUS.md` | every gate verdict recorded | report a gate as PASS without its artifact |

### TEAM ALIGNMENT REPORT

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TEAM ALIGNMENT REPORT   (source: knowledge-graph/_synapses/derived/synapses.json, filtered to in-set pairs;
                         ALIGNMENT BUDGET K=14, N=90, A=3, N_AUTH=90 — not exceeded, 0 demoted)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
api-security-auditor ↔ auth-security-specialist   [peer_align]
  Q [api-security-auditor]: who owns a JWT finding — endpoint authz or IdP config?
  A [Resolution]: api-security-auditor owns token-in-request authz + endpoint authz + JWT findings in
     `api_security_findings.json`; auth-security-specialist owns IdP/OIDC/PKCE + session management +
     key-material strength in `auth_security_findings.json`. No duplicate finding ids.
api-security-auditor ↔ python-backend-engineer    [peer_align]
  Q [python-backend-engineer]: what exactly must a BOLA fix satisfy?
  A [Resolution]: the reproduction in `api_security_findings.json` (requester principal, victim principal,
     object id, method, request/response pair, exposed fields) is the acceptance oracle. A fix is done only when
     that exact repro returns 403/404 AND the D.3 api suite still passes.
code-duplication-analyst ↔ static-analysis-engineer [peer_align]
  Q [static-analysis-engineer]: can I report duplication too?
  A [Resolution]: NO. Duplication findings belong to code-duplication-analyst alone; static-analysis-engineer
     consumes only its density summary to dedupe its own smell list. Dedupe key = rule id.
context-faithfulness-engineer ↔ reliability-auditor [peer_align]
  Q [reliability-auditor]: which number is the `b` input in RS?
  A [Resolution]: `b = F_avg` from `phase-c-faithfulness-scorecard.json` (faithfulness, Neutral counted
     unfaithful). Never an arithmetic average of metrics; the harmonic ensemble `H_n` is the reported ensemble.
crypto-security-specialist ↔ python-backend-engineer [peer_align]
  Q [python-backend-engineer]: is `==` on an HMAC digest really P1?
  A [Resolution]: YES — non-constant-time HMAC comparison is P1 regardless of compensating controls per the
     crypto severity table. The fix is `hmac.compare_digest`, with the existing forgery test re-run as proof.
dependency-vulnerability-analyst ↔ sast-engineer [peer_align]
  Q [sast-engineer]: who reports an A06 dependency CVE?
  A [Resolution]: dependency-vulnerability-analyst only. SAST rules must route A06 findings to F.2 dep output —
     no double counting; both use the canonical `SEC-YYYYMMDD-NNN` id at F.6.
dependency-vulnerability-analyst ↔ secrets-detection-specialist [peer_align]
  Q [secrets-detection-specialist]: a leaked token appears inside a bundled vendored wheel — whose finding?
  A [Resolution]: the secret itself is a secrets-detection finding (path + line + fingerprint only, never the
     value); the supply-chain provenance of the vendored artifact is a dependency-vulnerability finding. Both link
     to one F.6 id.
hallucination-detector ↔ reliability-auditor [peer_align]
  Q [reliability-auditor]: may I accept a sub-0.95 NLI if FactScore is high?
  A [Resolution]: NO. RS is the geometric mean — any component < 0.95 drags RS below 0.95. Phase C retry loop
     runs first; Phase E does not start until both are ≥ 0.95.
harness-evaluation-engineer ↔ reliability-auditor [peer_align]
  Q [reliability-auditor]: does the harness pass-rate substitute for DRE?
  A [Resolution]: NO. The harness pass-rate is a regression signal only; DRE comes from Phase D's defect counts
     (D_in_testing / (D_in_testing + D_in_production)). Different denominators — never merged.
integration-testing-engineer ↔ python-backend-engineer [peer_align]
  Q [python-backend-engineer]: how do I reproduce a Shape-B failure?
  A [Resolution]: with the exact command from d2-integration-report.json, including `docker compose up -d` state
     and the failing test id. If the container state differs, state it — never "works on my machine".
python-backend-engineer ↔ sast-engineer [peer_align]
  Q [python-backend-engineer]: do I fix a CRITICAL SAST finding before or after the Phase F.6 verdict?
  A [Resolution]: before. F.2 CRITICAL ⇒ REJECTED at F.2 and again at F.6 until remediated; the fix must keep
     mypy strict, ruff clean, and `tests/test_layering_fitness.py` green.
python-backend-engineer ↔ test-management-agent [peer_align]
  Q [python-backend-engineer]: can I change the D.1 exit criteria to match what the code achieves?
  A [Resolution]: NO. The D.1 exit criteria are the oracle; a miss is reported as a gap, never negotiated down.
python-backend-engineer ↔ unit-testing-specialist [peer_align]
  Q [python-backend-engineer]: may I adjust a test's expected value to make my fix pass?
  A [Resolution]: NO. A computed-value oracle is not touched by the implementer; a disputed oracle goes to a
     FRESH D.1.5 reviewer instance. You may only fix the implementation.
security-compliance-mapper ↔ security-lead-auditor [peer_align]
  Q [security-lead-auditor]: do I need the exact statute ids or is a framework name enough?
  A [Resolution]: exact identifiers are mandatory (e.g. `CERT-In §70B(6)`, `DPDP §8(3)`, `IT Act §43A`,
     `SEBI CSCRF §3.2.1`) — a framework-name-only mapping fails the F.6 gate.
security-lead-auditor ↔ threat-modeling-specialist [producer_consumer]
  Q [security-lead-auditor]: may I override an F.1 finding's severity?
  A [Resolution]: NO — aggregate only, dedupe across sub-audits keeping the HIGHER severity. F.1 produces
     `threat_list.json` + `threat_model_attestation.md`; F.6 consumes and cannot reclassify.
Additional contract lines carried (not sessions; maker_checker/escalation/rule entries):
  - devops-engineer (not dispatched) ↔ all implementers: any CI change must be reviewed by security-testing-engineer.
  - escalation: any gate REJECT after 3 iterations goes to the human with both positions (ADR-9).
ALIGNMENT BUDGET: 15 sessions of 15 candidates; demoted: none
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

### PROTOCOL RULES THE ORCHESTRATOR MUST APPLY

- **QA PIPELINE RULE:** the full QA chain (D.0 → D.1 → D.2 → D.3 → D.4) runs before Phase E. No gate is skipped.
- **INDEPENDENT VERIFICATION GATE RULE (D.1.5):** default and always-on for domain-computation changes. `test-management-agent` flags the computed-value components; a **FRESH** specialist instance (never the D.2/D.3 session that wrote the tests) receives only the function signature + stated spec, derives the expected value from an authoritative external source, and records that source. A flagged component's D.2 result does not count until D.1.5 = PASS.
- **LIVE VERIFICATION RULE (D.3a equivalent):** for this headless product the live walkthrough is the real-Compose-stack E2E run by `e2e-testing-engineer`, each golden flow twice for determinism. Test CODE alone is not sufficient.
- **HALLUCINATION GATE RULE:** `hallucination-detector` runs over EVERY agent output (all 28 blocks) — no exceptions, no Solo/non-LLM carve-out.
- **PHASE C RETRY LOOP:** if NLI < 0.95 OR FactScore < 0.95 → return ALL flagged issues to the authoring agent → re-run both Phase C agents → repeat, ≤3 iterations (ADR-9) → escalate to the human. Never proceed with sub-0.95 Phase C scores.
- **SECURITY AUDIT RULE (Phase F):** F.1 blocking → F.2 (parallel) → F.3 (parallel) → F.4 → F.5 → F.6. `security-lead-auditor` APPROVED (all counts 0) is required before Phase E/Ops.1 sign-off.
- **PHASE F.1 RETRY LOOP:** CRITICAL=HIGH=MEDIUM=LOW=INFO=0 required at F.1; any count > 0 returns to the fix lane and re-runs F.1. Zero tolerance at F.1.
- **PHASE F SECURITY RETRY LOOP:** any finding count > 0 at F.6 → fix → re-run the source phase → re-run F.6 → ≤3 iterations (ADR-9) → human escalation. There is NO deploy approval with any open finding.
- **RELIABILITY GATE RULE (Phase E):** RS ≥ 0.95 for ALL domains (no relaxation below 0.95); coverage ≥ 95%; DRE ≥ 0.95. Security CVSS findings feed RS.
- **PHASE E RETRY LOOP:** RS < 0.95 → identify the failing component → route back (C for NLI/FactScore, D for DRE/Coverage, F for CVSS) → re-run → ≤3 iterations (ADR-9, `root-cause-analysis-agent` driven) → then STOP and escalate to the human with the RCA findings.
- **PHASE OPS RULE:** Ops.1 runs even at Tier 0 (never fully skipped). NO-GO returns all failed blocking items to their owners and re-runs Ops.1. Advisory findings deferred are logged as readiness debt.
- **THINKING LEVEL RULE:** every invocation carries its `budget_tokens` as API config, not just prompt text. EXCELLENCE is opus-only; MAXIMUM is `orchestrator-agent`-only (fable); haiku caps at MEDIUM.
- **MODEL FALLBACK PROTOCOL:** on rate limit, retry one tier up (haiku→sonnet→opus→fable); an agent already at fable escalates to the user.
- **CONTEXT BUDGET RULE:** every agent receives only its declared delta budget, never FULL GSD; a breach is flagged for re-routing, not silently widened.
- **SECURITY-AUTHORITY RULE:** no agent may print `.env` content or any credential value; secrets findings report path + line + count only.
- **SCOPE RULE:** local repository + local Compose stack only. No external host, no production target, no destructive/DoS payload.

---

# (2) MULTI-AGENT PROMPT BUNDLE

The 28 dispatchable agent blocks are split into 7 part files (each prompt opens with the mandated WORKING DIRECTORY & LIBRARY PATH line, then the `---persona---` block, the KG/context/thinking declarations, the itemized READ list, the KNOWLEDGE DISTILLATION block with a literal `{K}/{N}` coverage count, the CROSS-AGENT AUTONOMY LINE with `nesting_depth`/`dispatch_chain`, the WORKFLOW LINE on every code-writing block, AGREED CONTRACTS, INPUT CONTEXT, TASK, OUTPUT FORMAT, FEW-SHOT (2 of 2), and the CONSTRAINTS recap):

| Part | File | Agents |
|---|---|---|
| 1 | [`docs/orchestration/bundle/01-assessment-and-code-quality.md`](orchestration/bundle/01-assessment-and-code-quality.md) | reverse-engineering-analyst, static-analysis-engineer, code-duplication-analyst, architecture-conformance-auditor |
| 2 | [`docs/orchestration/bundle/02-test-strategy-and-core-tests.md`](orchestration/bundle/02-test-strategy-and-core-tests.md) | test-management-agent, unit-testing-specialist, integration-testing-engineer |
| 3 | [`docs/orchestration/bundle/03-api-e2e-performance.md`](orchestration/bundle/03-api-e2e-performance.md) | api-testing-engineer, e2e-testing-engineer, performance-testing-engineer |
| 4 | [`docs/orchestration/bundle/04-security-testing-acceptance-chaos.md`](orchestration/bundle/04-security-testing-acceptance-chaos.md) | security-testing-engineer, acceptance-testing-bdd-engineer, chaos-engineering-specialist |
| 5 | [`docs/orchestration/bundle/05-fix-truth-reliability.md`](orchestration/bundle/05-fix-truth-reliability.md) | python-backend-engineer, hallucination-detector, context-faithfulness-engineer, reliability-auditor |
| 6 | [`docs/orchestration/bundle/06-security-audit.md`](orchestration/bundle/06-security-audit.md) | threat-modeling-specialist, sast-engineer, secrets-detection-specialist, dependency-vulnerability-analyst, api-security-auditor, auth-security-specialist, crypto-security-specialist, security-compliance-mapper, security-lead-auditor |
| 7 | [`docs/orchestration/bundle/07-eval-and-ops.md`](orchestration/bundle/07-eval-and-ops.md) | harness-evaluation-engineer, production-readiness-reviewer |

**Dispatch discipline (STEP 0.05):** spawn each agent as a `general-purpose` subagent whose prompt is that block's PROMPT text verbatim (persona injected — never by naming the library agent as `subagent_type`). Before every spawn, call `mcp__pre-tool-gate__validate_agent_dispatch(subagent_type, prompt)`; if `allowed` is `false`, fix the prompt per its `blocks`/`detail` and re-check. Report files are written under `docs/testing/` — create that directory before Group 0.

**Jira tracking:** NOT RUN — Phase 6 was not re-run and no ticket exists, so **no `Jira Ticket:` header appears anywhere in this bundle** and no agent makes a Jira call.
**Figma tracking:** NOT RUN — Phase 3 was not run and there is no UI.
**Sprint completion gate:** NOT RUN — no Jira sprint boundary in this engagement.

---

## EXECUTION SUMMARY

```
Portability Mode: IN-REPO — DECIDED: the bundle is dispatched live from a Claude Code session on THIS machine that
  has file access to the absolute global-library path (per the operator's standing GLOBAL LIBRARY PATH MANDATE),
  so every block uses the imperative READ list + a short KNOWLEDGE DISTILLATION supplement
Master KG: 539 agents (deduped), 1062 skills, 105 domains, 78 math masters, 9465 edges (union, all 105 domains)
  | Counts source: knowledge-graph/_master/README.md | Built: 2026-11-22 | Library: v29.119.0
KG Routing: decision tree (patterns.json) + per-domain KG for quality-testing, code-quality-static-analysis,
  backend-engineering, anti-hallucination, cybersecurity, harness-engineering, sre-production-operations,
  reverse-engineering — NOT the bulk agents_all.json/skills_all.json/edges_all.json (never read whole)
KG Graph Queries Used (against domain-scoped relationships.json / agents.json):
  AGENT_USES_SKILL (82 mandatory edges resolved + 10 task-triggered OPTIONAL_SKILL edges = 92 skill edges across
  the 28 agents) | COORDINATES_WITH
  (15 in-set pairs from synapses.json → Team Alignment) | DELEGATES_MATH_TO (28 agents → 8 distinct math masters)
  | SKILL_REQUIRES_SKILL (checked; no missing prerequisite found) | REGULATED_BY (DPDP/CERT-In/IT Act/ISO 27001)
  | shared_agents.json (no in-set agent double-homed across two read domains)
Context Engineering: Differential GSD active via injected CDP-20260917-01 | 28 agents | avg budget ~7.9K tokens
  | Phase A.5 NOT re-run (Phase-1 skip rule — Context Delivery Plan already exists and is authoritative)
Consensus Gate: NOT RE-RUN (Phase 1 already APPROVED). Retained as an escalation path: any finding that requires
  an architectural change must go through solution-architect → consensus-agent (BINARY, APPROVED/REJECTED only)
Hallucination Gates: ALL 28 agent outputs verified by hallucination-detector + context-faithfulness-engineer
  (Phase C), then reliability-auditor (Phase E). No exceptions.
Harness Gate: Phase A.6 / A.6.1 SATISFIED BY INJECTION (docs/phase-A6-harness/harness_control_policy.json +
  resource_elastic_policy.json, committed 2026-09-19) | Phase H.1-H.2 harness-evaluation-engineer:
  BINARY gate — APPROVED requires zero regressions, lower Wilson-CI bound ≥ τ (pass-rate ≥ 0.98 over the configured
  replays), McNemar p > 0.05, Krippendorff α ≥ 0.80 where an LLM judge is used | Status: PENDING (runs in Group 5)
Self-Correction + Invariant Gates: SC.1-SC.3 (D22) armed on ANY gate REJECT (D.0/D.1.5/D.3/C/H/F.1/F.6/E/Ops.1),
  ≤3 iterations (ADR-9) then human escalation | IV.1-IV.2 (D23) PRUNED — no DIRTY marks
Security Audit: Phase F pipeline | Depth: FULL (F.1+F.2+F.3+F.4+F.5+F.6) | 9 agents | Verdict: security-lead-auditor
  APPROVED/REJECTED | F.6 gate: zero findings of ANY severity (CVSS v4.0; only an external-library Low and an
  accepted Info with a named owner may stay open), ≤3 retries then human escalation
Reliability Score Target: RS ≥ 0.95 MANDATORY | Coverage ≥ 95% | DRE ≥ 0.95 | Inputs: QA DRE + Security CVSS
  | Block: release sign-off blocked until RS ≥ 0.95 (or a human-approved documented exception after the bounded
  3-iteration retry, ADR-9, is exhausted)
Production Operations: Phase Ops.1 ONLY (Tier 0/1 — no production deployment exists) | Verdict:
  production-readiness-reviewer GO/NO-GO | Ops.2-Ops.5 NOT RUN (no production service) — recorded, not hidden
Jira Tracking: NOT RUN — Phase 6 skipped, no Jira headers issued, zero Jira calls
Live Browser Verification: SUBSTITUTED — no rendered frontend; the platform-equivalent live walkthrough is the
  real-Compose-stack E2E run by e2e-testing-engineer (each golden flow run twice, observed outputs, no mocks)
Sprint Completion Gate: NOT RUN — no Jira sprint boundary
Figma Tracking: NOT RUN — Phase 3 skipped
Team Alignment: 15 pairs resolved (14 peer_align + 1 producer_consumer) — contracts injected into all affected
  agent prompts under AGREED CONTRACTS:; 0 demoted (budget K=14/N=90 not exceeded)
Prompt-Engineering Compliance (STEP 13.4): PASS — ADR rationale blocks present; primacy+recency constraint
  placement on every block; KNOWLEDGE DISTILLATION counts recounted per agent (92/92 skill edges — 82 mandatory +
  10 triggered optional — every skill has a line, zero silent omissions); FEW-SHOT (2 of 2) on every block with a fixed
  output shape; CoT-phrased TASK chains on the HIGH/XHIGH blocks; CROSS-AGENT AUTONOMY LINE (with
  nesting_depth/dispatch_chain) on all 28; WORKFLOW LINE on all 10 code-writing blocks; external text delimited
  where spliced
FULL-READ MANDATE: DISCLOSED PARTIAL (SCALE HONESTY ESCAPE VALVE invoked — 28 agents / 92 skill edges is above the
  5-agent / 40-edge threshold). Floor cleared: all 28 agent.md files in full + one load-bearing SKILL.md per agent in
  full (read by 8 delegated worker subagents, paginated to EOF); 33 further mandatory skills were targeted-read only
  and are labelled "targeted read" in their own distillation lines. See "SOURCES READ THIS SESSION" for the exact
  full-vs-targeted breakdown.
Thinking Configuration:
  MAXIMUM agents    : 1 — orchestrator-agent (fable only — budget_tokens 96,000)
  EXCELLENCE agents : 0 dispatched (8 opus math masters run at EXCELLENCE when auto-invoked)
  XHIGH agents      : 3 — reliability-auditor, production-readiness-reviewer, security-lead-auditor (20,000 each)
  HIGH agents       : 13 — reverse-engineering-analyst, test-management-agent, integration-testing-engineer,
                      performance-testing-engineer, security-testing-engineer, chaos-engineering-specialist,
                      hallucination-detector, context-faithfulness-engineer, harness-evaluation-engineer,
                      threat-modeling-specialist, api-security-auditor, auth-security-specialist,
                      crypto-security-specialist (10,000 each)
  MEDIUM agents     : 12 — static-analysis-engineer, code-duplication-analyst, architecture-conformance-auditor,
                      unit-testing-specialist, api-testing-engineer, e2e-testing-engineer,
                      acceptance-testing-bdd-engineer, python-backend-engineer, sast-engineer,
                      secrets-detection-specialist, dependency-vulnerability-analyst, security-compliance-mapper
                      (5,000 each)
  LOW agents        : 0
  DISABLED agents   : 0
  Rule 1 caps applied: 1 agent downgraded (reliability-auditor EXCELLENCE → XHIGH, sonnet ceiling)
  Total thinking budget: 250,000 tokens across 28 agent calls (+96,000 orchestrator)
Parallel Groups:
  Group 0:   [reverse-engineering-analyst]                       ← assessment, feeds everything
  Group 1:   [static-analysis-engineer, code-duplication-analyst, architecture-conformance-auditor]   ← D.0
  Group 1.5: [test-management-agent]                             ← D.1 BLOCKING gate
  Group 2:   [unit-testing-specialist, integration-testing-engineer]   ← D.2 (+ D.1.5 fresh reviewer instances)
  Group 3:   [api-testing-engineer, e2e-testing-engineer, performance-testing-engineer,
              security-testing-engineer, acceptance-testing-bdd-engineer]  ← D.3 (5 in parallel)
  Group 4:   [chaos-engineering-specialist]                      ← D.4 (after D.3; stack restored per experiment)
  Group 4.5: [hallucination-detector, context-faithfulness-engineer]   ← Phase C
  Group 4.7: [python-backend-engineer]                           ← Phase B fix lane (on demand)
  Group 5:   [harness-evaluation-engineer]                       ← Phase H BINARY
  Group 6:   [threat-modeling-specialist]                        ← F.1 BLOCKING
  Group 6.2: [sast-engineer, secrets-detection-specialist, dependency-vulnerability-analyst]  ← F.2
  Group 6.3: [api-security-auditor, auth-security-specialist]    ← F.3
  Group 6.4: [crypto-security-specialist]                        ← F.4
  Group 6.5: [security-compliance-mapper]                        ← F.5
  Group 6.6: [security-lead-auditor]                             ← F.6 BINARY verdict gate
  Group 7:   [reliability-auditor]                               ← Phase E BLOCKING
  Group 8:   [production-readiness-reviewer]                     ← Ops.1 GO/NO-GO
Sequential Chain: reverse-engineering-analyst → D.0 trio → test-management-agent → D.2 → D.3 → D.4 → Phase C →
  fix lane → Phase H → F.1 → F.2 → F.3 → F.4 → F.5 → F.6 → Phase E → Ops.1 → FINAL-E2E-STATUS.md
Total Agent Calls: 28 distinct agents (one or more invocations each, driven by the retry loops)
Status: READY FOR EXECUTION
```

---

## SOURCES READ THIS SESSION (FULL-READ MANDATE disclosure — escape valve)

**Read in full, directly by this orchestrator session (the floor, cleared first):**
- `knowledge-graph/_master/README.md`, `domains_all.json`, `_orchestration-decision-tree/{decision_nodes,decision_branches,patterns}.json`, `_synapses/derived/synapses.json` (filtered to the in-set pairs), `orchestration/domain-refs/{quality-testing,reverse-engineering}.md`, `orchestration/pattern-refs/pattern-42.md`, `orchestration/thinking-level-defaults.md`
- per-domain KG: `knowledge-graph/{quality-testing,code-quality-static-analysis,backend-engineering,anti-hallucination,cybersecurity,harness-engineering,sre-production-operations,reverse-engineering,architecture-quality}/{agents,relationships}.json` (rosters, mandatory/optional skill edges, DELEGATES_MATH_TO, COORDINATES_WITH)
- project artifacts: `CLAUDE.md`, `pyproject.toml`, `VERSION`, `.github/workflows/ci.yml` (head), `docs/phase-1-architecture/context-delivery-plan.md` (head), `docs/phase-A6-harness/harness_control_policy.json` (head), `docs/elite/elite-audit-v13.md` (head), `.mcp.json`, `docs/orchestration_prompt.md` (prior index)

**Read in full by 8 delegated worker subagents (one agent.md + one load-bearing SKILL.md per agent, paginated to EOF):**
- all 28 `agents/<name>/agent.md` files (line counts recorded in the worker returns: e.g. reverse-engineering-analyst 191, static-analysis-engineer 210, code-duplication-analyst 186, architecture-conformance-auditor 188, test-management-agent 128, unit-testing-specialist 128, integration-testing-engineer 121, api-testing-engineer 134, e2e-testing-engineer 118, performance-testing-engineer 120, security-testing-engineer 122, acceptance-testing-bdd-engineer 132, chaos-engineering-specialist 120, python-backend-engineer 509, hallucination-detector 131, context-faithfulness-engineer 119, reliability-auditor 146, harness-evaluation-engineer 106, production-readiness-reviewer 188, threat-modeling-specialist 172, sast-engineer 169, secrets-detection-specialist 173, dependency-vulnerability-analyst 276, api-security-auditor 306, auth-security-specialist 156, crypto-security-specialist 159, security-compliance-mapper 181, security-lead-auditor 354)
- the one load-bearing skill per agent, in full: as-built-documentation-synthesis (665), static-code-analysis-engine-core (220), code-duplication-clone-detection-core (245), architecture-fitness-function-core (210), test-management-core (689), unit-testing-core (425), integration-testing-core (358), api-testing-core (1343), e2e-testing-core (426), performance-testing-core (512), security-testing-ci-core (495), bdd-acceptance-testing-core (1697), chaos-engineering-core (658), fastapi-core (960), hallucination-detection-core (760), context-faithfulness-core (580), agent-reliability-core (622), eval-harness-design-core (516), production-readiness-review-core (215), threat-modeling-core (492), application-security-core (917), devsecops-core (1937), vulnerability-management-core (1895), web-application-pentesting-core (774), iam-security-core (1733), cryptography-core (881), india-cyber-regulatory-core (1389), cyber-risk-quantification-core (1600)

**Targeted reads only (NOT full) — every one of these is disclosed in its agent's KNOWLEDGE DISTILLATION line:**
- codebase-archaeology, software-complexity-metrics, business-rule-extraction, api-schema-reconstruction, legacy-system-characterization, linting-style-governance-core, code-quality-math-foundations-core, shift-left-testing-core, mutation-testing-core, contract-testing-core, test-automation-architecture-core, uncertainty-quantification-core, rag-faithfulness-core, self-consistency-core, output-contract-core, deterministic-replay-trace-core, agent-regression-harness-core, cyber-risk-quantification-core, application-security-core, data-security-privacy-core, zero-trust-architecture-core, post-quantum-cryptography-core, security-governance-compliance, slo-error-budget-management-core, observability-engineering-core, capacity-planning-reliability-core, python-core, python-design-patterns-core, rdbms-core, api-design-core, authentication-core, system-design, clean-architecture, error-handling-patterns

**Marked "background only, no task-specific extract" (not re-read beyond their role in the domain graph):** `testing-core`, `logging-patterns`, `redis-core`, `docker`, `code-quality-math-foundations-core` (in two blocks where it contributes only the Goodhart caveat)

**Never read (out of scope for this run):** `agents_all.json`, `skills_all.json`, `edges_all.json`, `super_graph.json`, `math_masters_all.json`, `regulations_all.json` — none was needed; per-domain KGs carried every routing fact.

---

## IMPORTANT NOTES FOR THE ORCHESTRATOR

- `test-management-agent` **MUST** be in the bundle (it is — Part 2) and its D.1 gate **BLOCKS** every D.2/D.3/D.4 dispatch.
- `unit-testing-specialist` + `integration-testing-engineer` **MUST** be in Phase D (they are — Part 2).
- Phase D.1.5 reuses the D.2/D.3 specialist as a **FRESH instance** — it is a separate invocation, never the same session/context.
- `hallucination-detector` **MUST** run after every agent output (all 28) — no exceptions.
- `threat-modeling-specialist`, `sast-engineer`, `secrets-detection-specialist`, `dependency-vulnerability-analyst` are all present (Part 6) — zero exceptions for an Enterprise/Critical-risk project.
- `security-lead-auditor` is the **F.6 BINARY gate**; APPROVED requires all finding counts = 0 (two narrow documented exceptions only).
- `reliability-auditor` (Phase E) computes RS **once** on this run's inputs; RS < 0.95 blocks sign-off.
- `production-readiness-reviewer` runs **Ops.1 even at Tier 0** — GO/NO-GO is mandatory.
- `ai-ml-security-engineer` (F.1a): `aiml`/`llm-security` are **not** among the detected domains for this task (the engine is a memory service for AI hosts, not a model-training or agent-loop system), so F.1a does not fire. Recorded, not skipped silently.
- Every math master (8 of them) is **auto-invoked** by its specialists and is **NOT** in the execution sequence.
- Phase G is **declared not executed** (no production deployment). Do not promote, publish, or push anything to a remote as part of this run.
- Never print `.env`, any credential value, or any secret found by the scanner — path, line, detector, count only.
- **Report honestly to the user at the end**: PASS/FAIL/NO-EVIDENCE per FR and AC, the exact gaps, and which gates are still PENDING — never round a FAIL up to a PASS and never report a gate as passed without its artifact path.
