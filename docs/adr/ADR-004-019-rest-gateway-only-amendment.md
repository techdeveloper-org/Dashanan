# ADR amendment — ADR-004 / ADR-019: the shipped wire surface is the REST gateway

```
ADR-004-AMENDMENT
  Status:     ACCEPTED (amend: ADR-004 wire protocol, ADR-019 assemble RPC transport)
  Date:       2026-12-22
  Amends:     HLD ADR-004 (gRPC primary, REST gateway secondary)
              HLD ADR-019 (context.assemble remains a unary gRPC RPC)
  Chosen:     Ship the REST/JSON gateway (FastAPI, `dashanan-api`) as the sole wire
              surface for this release line. Defer the gRPC/protobuf transport. When it
              is built, `context.assemble` stays a unary RPC per ADR-019 (no streaming).
  Why:
    1. Every requirement is already satisfied over REST: all 32 openapi.yaml operationIds
       are implemented and the contract suites cover 114/114 declared (method, path,
       status) triples (tests/test_api_contract_*.py, tests/test_openapi_spec_drift.py),
       and all 23 ACs pass.
    2. No consumer needs protobuf yet: Shape A hosts call the Python facade directly, and
       no non-Python host integration exists in this release. ADR-004's own rationale for
       gRPC (protobuf payload size, generated clients) only bites at that point.
    3. Dependency budget: the project's runtime closure is 6 declared packages (22
       resolved, 0 advisories). grpcio + protobuf codegen would add a large binary
       dependency and a buf/proto toolchain to CI for a surface nobody calls yet.
    4. The wire behaviour is already proven end to end (API e2e on real Postgres, MCP
       stdio + HTTP, 1200-request loopback load run) so a transport swap is a contained
       change when it is scheduled.
  Rejected:
    implement gRPC now — no consumer today, real dependency and CI-toolchain cost, and it
      would duplicate a fully tested REST surface.
    delete ADR-004 / ADR-019 — they record the intended target and the transport-shape
      decision (unary, cursor-paged, never streaming for assemble); keeping them with an
      explicit deferral is more honest than removing them.
  Consequences:
    Accepted: the protobuf field-number discipline (buf lint / buf breaking) that ADR-004
      requires does not apply until a `.proto` exists; the payload-size advantage is not
      realised (acceptable at the current ~8 KB median assemble response).
    Revisit trigger (any one): a host integration in a non-Python language; a measured
      bandwidth/serialization bottleneck at p95 on the assemble hot path; a deployment
      that must answer >2,000 QPS of assembled context.
    Tracking: recorded in docs/operations/production-readiness.md as residual R-1.
  India Layer: N/A
```
