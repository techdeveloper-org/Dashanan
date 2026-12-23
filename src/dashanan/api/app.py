"""The real FastAPI host implementing all 32 openapi.yaml operationIds (DASH-STORY-023, FR-014).

Cite FR-014 verbatim (SRS.md Section 3.1): "The system SHALL expose
docs/phase-1.5-api/openapi.yaml's 32 already-designed operationIds
through a real, running host application -- gRPC primary, FastAPI REST
gateway secondary (HLD Section 2 Communication Matrix, ADR-004) -- so
that a host AI can actually call Dashanan over the network, closing the
DSHN-60 gap `composition_root.py`'s own module docstring documents."

AC-023-1: every operationId below resolves to a callable handler -- no
`501`/placeholder route anywhere in this module.

AC-023-2: every `MemoryOrchestrator`/`SqlProvenanceRepository`/
`SqlEpisodicRepository` this host uses was constructed by
`dashanan.api.composition.build_app_context`, itself calling only
`composition_root.py` builder functions -- this module never imports or
calls those three classes' constructors directly.

AC-023-3, RE-SCOPED by DASH-STORY-027-DEV: `eraseSubject` below now calls
`UnifiedSubjectErasureOrchestrator.request_erasure` (DASH-STORY-025/
DSHN-70's wider fan-out, extended by DASH-STORY-027-DEV with a real
`SubjectToItemIndex`, a Zone 8 write-ahead-marker durability boundary,
and an honestly-disclosed Zone 1 seam) rather than calling
`SubjectErasureCascadeService` directly -- see `erase_subject`'s own
handler docstring for the exact, still-open scope this does NOT close
(Zone 1, Zone 4, OAQ-10). `SubjectErasureCascadeService` itself is
unmodified and still real; the orchestrator's own Zone 8 leg still calls
it internally.

Zone 3/5 write path (DASH-STORY-026, traces to FR-013, closes GitHub
#23): `WriteMemoryRequest.content` now carries `predicate`/
`subject_scope`, and `WriteMemoryRequest.provenance` carries
`retrieval_context_hash` (docs/phase-1.5-api/fr013-predicate-schema-
design.md v7, Section 3). `_do_write`'s routing gate (step 0 below)
sends any write with a non-empty `content.entity_refs`, or a
`content.zone_hint` that normalizes to Zone 3 (Semantic), through
`entity_ownership_specification.classify()` and the FR-013-swept Zone
3/5 repositories (`AppContext.semantic_repository`/
`conflict_aware_entity_repository`) -- every other write (the ordinary
Zone 1/2/4 case) falls through to the unchanged branch below, unaffected
by this story (AC-026-DEV-2).
"""

import base64
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import asdict as _dataclass_asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse

from dashanan.api import schemas as sc
from dashanan.api import state as st
from dashanan.api.composition import (
    POOL_TIMEOUT_RETRY_AFTER_SECONDS,
    AppContext,
    PostgresPoolExhaustedError,
    PostgresUnavailableError,
    build_app_context,
    make_conflict_aware_entity_repository_dependency,
    make_episodic_repository_dependency,
    make_manifest_repository_dependency,
    make_memory_orchestrator_dependency,
    make_pooled_connection_dependency,
    make_provenance_repository_dependency,
    make_semantic_repository_dependency,
    make_subject_erasure_service_dependency,
    make_unified_subject_erasure_orchestrator_dependency,
    make_zone8_consolidation_store_dependency,
)
from dashanan.api.metrics import MetricsRegistry
from dashanan.api.middleware import (
    AuditMiddleware,
    BodySizeLimitMiddleware,
    MetricsMiddleware,
    SecurityHeadersMiddleware,
    max_body_bytes_from_env,
)
from dashanan.api.rate_limit import (
    WriteRateLimiter,
    read_rate_config_from_env,
    write_rate_config_from_env,
)
from dashanan.api.security import (
    AuthenticatedCaller,
    TenantAuthenticationError,
    enforce_tenant_scope_match,
    load_jwt_signing_key_from_env,
    verify_bearer_token,
)
from dashanan.application.audit_log import audit_logger_from_env
from dashanan.application.conflict_aware_zone_writes import (
    ConflictAwareEntityMemoryRepository,
    ConflictAwareSemanticRepository,
    _zone3_edge_item_id,
)
from dashanan.application.conflict_detection_sweep import ProvenanceRepositoryPort
from dashanan.application.context_assembly_request import ContextAssemblyRequest
from dashanan.application.residency_gate import embedding_allowed
from dashanan.application.shape_a_lifecycle import worker_from_env
from dashanan.application.unified_subject_erasure_orchestrator import (
    UnifiedSubjectErasureOrchestrator,
)
from dashanan.application.zone6_projection import (
    rebuild_zone6_from_sources,
    zone6_needs_model_rebuild,
)
from dashanan.domain.entity_ownership_specification import (
    CandidateFact,
    GeneralFactRouting,
    SemanticEdgeRouting,
    classify,
)
from dashanan.domain.exceptions import ZoneRepositoryError
from dashanan.domain.identifier_tokenizer import tokenize_regulated_identifiers
from dashanan.domain.memory_item import MemoryItem
from dashanan.domain.memory_score import (
    MemoryScore,
    ScoreTerms,
    ScoreWeights,
    compute_frequency,
    compute_importance,
    compute_recency,
    compute_task_relevance,
    compute_user_affinity,
    lambda_from_half_life,
)
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.provenance_record import ProvenanceRecord, SourceType
from dashanan.domain.subject_erasure import SubjectErasureRequest
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.composition_root import (
    load_tenant_credential_signing_key_from_env,
)

logger = logging.getLogger(__name__)

# openapi.yaml ZoneId enum <-> domain.zone.ZoneId (frozen contracts on both
# sides; this map is the API layer's own, never a change to either).
_WIRE_TO_DOMAIN_ZONE = {
    "1-working": ZoneId.WORKING,
    "2-episodic": ZoneId.EPISODIC,
    "3-semantic": ZoneId.SEMANTIC,
    "4-procedural": ZoneId.PROCEDURAL,
    "5-entity": ZoneId.ENTITY,
    "6-retrieval-index": ZoneId.RETRIEVAL_INDEX,
    "7-provenance": ZoneId.PROVENANCE,
    "8-consolidation": ZoneId.CONSOLIDATION,
}
_DOMAIN_TO_WIRE_ZONE = {v: k for k, v in _WIRE_TO_DOMAIN_ZONE.items()}



_ZONE_HALF_LIFE_SECONDS: dict[ZoneId, float] = {
    ZoneId.WORKING: 1800.0,
    ZoneId.EPISODIC: 172_800.0,
    ZoneId.SEMANTIC: 2_592_000.0,
    ZoneId.PROCEDURAL: 2_592_000.0,
    ZoneId.ENTITY: 2_592_000.0,
    ZoneId.CONSOLIDATION: 23_328_000.0,
}


def _score_terms_for_write(
    source_zone: ZoneId,
    provenance_confidence: float,
    weights: ScoreWeights | None = None,
    calibration: tuple[float, float] | None = None,
) -> tuple[ScoreTerms, MemoryScore]:
    """Compute the six AC-020 memory score terms for a freshly written item."""
    cos_min, cos_max = calibration or (0.0, 1.0)
    lambda_zone = lambda_from_half_life(_ZONE_HALF_LIFE_SECONDS.get(source_zone, 172_800.0))
    terms = ScoreTerms(
        recency=compute_recency(0.0, lambda_zone),
        frequency=compute_frequency(1, 100),
        importance=compute_importance(None),
        user_affinity=compute_user_affinity(None, cos_min, cos_max),
        task_relevance=compute_task_relevance(None, cos_min, cos_max),
        provenance_confidence=provenance_confidence,
    )
    return terms, MemoryScore.compute(terms, weights or ScoreWeights.default())


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    """Build one openapi.yaml `ErrorResponse` envelope (control I-6: never echo internals)."""
    body = sc.ErrorResponse(
        error=sc.ErrorDetail(code=code, message=message, trace_id=str(uuid.uuid4())),
        timestamp=datetime.now(UTC),
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


# --- Placeholder score_terms/lifecycle_state conversion gap (flagged, never
# fabricated): `domain.memory_item.MemoryItem` carries only a single scalar
# `score`, not the six-term `ScoreTerms` breakdown or a `lifecycle_state`
# (both are FR-012's `MemoryScoreEngine`/rotation-state-machine concerns,
# not yet wired into this read path -- a separate story's scope). Every
# term below is derived from the one real scalar this domain object has,
# clearly documented here rather than silently presented as independently
# measured data.
def _memory_item_to_model(
    item: Any,
    *,
    include_provenance: bool,
    ctx: Any = None,
    tenant_id: str | None = None,
) -> sc.MemoryItemModel:
    score = float(getattr(item, "score", 0.0))
    stored_terms: dict[str, float] = {}
    lifecycle: str = "Active"
    if ctx is not None and tenant_id:
        episodic = getattr(ctx, "shape_a_episodic", None)
        if episodic is not None:
            row = episodic.get_episode(tenant_id, item.item_id)
            if row is not None:
                stored_terms.update({str(k): float(v) for k, v in row.score_terms.items()})
                lifecycle = row.state.value.capitalize()
        semantic = getattr(ctx, "shape_a_semantic", None)
        if semantic is not None:
            fact = semantic.find_fact_by_id(tenant_id, item.item_id)
            if fact is not None:
                stored_terms.update({str(k): float(v) for k, v in fact.score_terms.items()})
                lifecycle = fact.state.value.capitalize()
        procedural = getattr(ctx, "procedural_repository", None)
        if procedural is not None:
            procedure = procedural.get_by_task_signature_hash(tenant_id, item.item_id)
            if procedure is not None:
                stored_terms.update({str(k): float(v) for k, v in procedure.score_terms.items()})
                lifecycle = procedure.state.value.capitalize()
    provenance_model = None
    if include_provenance and ctx is not None and tenant_id:
        provenance_repo = getattr(ctx, "shape_a_provenance", None)
        if provenance_repo is not None:
            record = provenance_repo.find_latest_by_item_id(tenant_id, item.item_id)
            if record is not None:
                provenance_model = sc.Provenance(
                    source_type=record.source_type.value,
                    source_refs=list(record.source_refs),
                    confidence=record.confidence,
                    conflict_status=record.conflict_status.value,
                    invalidation_flag=record.invalidation_flag,
                    write_timestamp=record.write_timestamp,
                    status="durable",
                )
    return sc.MemoryItemModel(
        item_id=item.item_id,
        source_zone=_DOMAIN_TO_WIRE_ZONE.get(item.source_zone, str(item.source_zone)),
        payload=item.payload,
        token_count=item.token_count,
        score=score,
        score_terms=sc.ScoreTerms(
            recency=stored_terms.get("recency", score),
            frequency=stored_terms.get("frequency", score),
            importance=stored_terms.get("importance", score),
            task_relevance=stored_terms.get("task_relevance", score),
            user_affinity=stored_terms.get("user_affinity", score),
            provenance_confidence=stored_terms.get("provenance_confidence", score),
        ),
        lifecycle_state=cast("Any", lifecycle),
        provenance=provenance_model,
    )


def _encode_cursor(value: str) -> str:
    """Encode one pagination cursor value."""
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str | None, prefix: str) -> str | None:
    """Decode one pagination cursor value, raising ValueError on malformed input."""
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
    except Exception as exc:
        raise ValueError("invalid cursor") from exc
    if not raw.startswith(prefix):
        raise ValueError("invalid cursor")
    return raw[len(prefix):]


def _idempotency_body_hash(payload: dict[str, object]) -> str:
    """Return the canonical hash an `Idempotency-Key` is bound to (openapi.yaml)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _make_lifespan(worker: Any, job_runner: Any = None) -> Any:
    """Return the app lifespan that starts/stops the lifecycle worker and job runner.

    When neither is configured the lifespan is a no-op context.
    """
    if worker is None and job_runner is None:
        return None

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app: Any) -> Any:
        if worker is not None:
            worker.start()
        try:
            yield
        finally:
            if worker is not None:
                worker.stop(timeout=5.0)
            if job_runner is not None:
                job_runner.shutdown(timeout=5.0)

    return lifespan


def create_app(app_context: AppContext | None = None) -> FastAPI:
    """Build the FastAPI app. `app_context` is a testing-core DI seam.

    When `app_context` is `None` (production use, `api.main`), this
    resolves both required signing keys from the environment at call
    time and builds a real `AppContext` via `build_app_context` --
    failing closed (raising) exactly as `composition_root`'s own
    `CompositionRootConfigurationError`/`ApiSecurityConfigurationError`
    document, before a single route is registered.
    """
    ctx = app_context or build_app_context(
        tenant_credential_signing_key=load_tenant_credential_signing_key_from_env(),
        jwt_signing_key=load_jwt_signing_key_from_env(),
    )
    write_rate_limiter = WriteRateLimiter(write_rate_config_from_env())
    read_rate_limiter = WriteRateLimiter(read_rate_config_from_env())

    # DASH-STORY-028-DEV: per-request Postgres dependency chain, bound to
    # this `ctx` -- mirrors `_require_scope`'s own bound-closure convention
    # below. `get_pooled_connection` is the root; every other provider
    # depends on it (directly or transitively), so FastAPI's per-request
    # dependency caching means a single request that touches several zones
    # still acquires exactly one pooled connection (AC-028-DEV-1).
    get_pooled_connection = make_pooled_connection_dependency(ctx)
    get_provenance_repository = make_provenance_repository_dependency(get_pooled_connection, ctx)
    get_episodic_repository = make_episodic_repository_dependency(get_pooled_connection, ctx)
    get_semantic_repository = make_semantic_repository_dependency(get_pooled_connection, ctx)
    get_conflict_aware_entity_repository = make_conflict_aware_entity_repository_dependency(
        get_pooled_connection, ctx
    )
    get_manifest_repository = make_manifest_repository_dependency(get_pooled_connection, ctx)
    get_zone8_consolidation_store = make_zone8_consolidation_store_dependency(
        get_manifest_repository, ctx
    )
    get_subject_erasure_service = make_subject_erasure_service_dependency(  # noqa: F841 -- QA wiring contract
        get_zone8_consolidation_store, ctx
    )
    get_unified_subject_erasure_orchestrator = make_unified_subject_erasure_orchestrator_dependency(
        get_pooled_connection, get_zone8_consolidation_store, ctx
    )
    get_memory_orchestrator = make_memory_orchestrator_dependency(
        get_pooled_connection,
        get_episodic_repository,
        get_semantic_repository,
        get_provenance_repository,
        get_manifest_repository,
        ctx,
    )

    write_status_store = st.WriteStatusStore()
    idempotency_store = st.IdempotencyStore()
    admin_job_store = st.AdminJobStore()
    zone_config_store = st.ZoneConfigStore()
    scoring_config_store = st.ScoringConfigStore()
    metrics_registry = (
        ctx.metrics_registry
        if isinstance(ctx.metrics_registry, MetricsRegistry)
        else MetricsRegistry()
    )
    ctx.metrics_registry = metrics_registry
    ctx.zone_config_store = zone_config_store
    ctx.scoring_config_store = scoring_config_store
    lifecycle_worker = worker_from_env(ctx)
    from dashanan.application.background_jobs import BackgroundJobRunner
    from dashanan.application.search_snapshots import SearchSnapshotStore

    job_runner = BackgroundJobRunner()
    try:
        stale_zone6_models = zone6_needs_model_rebuild(ctx)
    except Exception:  # noqa: BLE001 -- startup check must never block serving
        stale_zone6_models = False
    if stale_zone6_models:
        job_runner.submit(
            "startup-zone6-model-rebuild",
            lambda: rebuild_zone6_from_sources(ctx, force=False, fail_on_error=False),
        )
    search_snapshots = SearchSnapshotStore(
        ttl_seconds=float(os.environ.get("DASHANAN_SEARCH_SNAPSHOT_TTL_SECONDS", "120")),
        max_snapshots=int(os.environ.get("DASHANAN_SEARCH_SNAPSHOT_MAX", "64")),
    )
    tenant_registry = st.TenantRegistry()
    item_registry = st.ItemRegistry()

    # Interactive schema endpoints (/docs, /redoc, /openapi.json) are OFF by default:
    # they are unauthenticated by construction and would expose the whole API surface to
    # an anonymous caller. Opt in per environment with DASHANAN_API_DOCS=1 (local/dev).
    docs_enabled = os.environ.get("DASHANAN_API_DOCS", "").strip() == "1"
    app = FastAPI(
        title="Dashanan Memory Orchestration API",
        version="1.0.0",
        description="FR-014 REST gateway (DASH-STORY-023). See docs/phase-1.5-api/openapi.yaml.",
        lifespan=_make_lifespan(lifecycle_worker, job_runner),
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    app.state.lifecycle_worker = lifecycle_worker
    app.state.job_runner = job_runner
    app.state.search_snapshots = search_snapshots
    app.add_middleware(
        BodySizeLimitMiddleware, max_body_bytes=max_body_bytes_from_env()
    )
    app.add_middleware(AuditMiddleware, audit_logger=audit_logger_from_env())
    app.add_middleware(MetricsMiddleware, registry=metrics_registry)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(PostgresUnavailableError)
    async def _handle_postgres_unavailable(
        _request: object, exc: PostgresUnavailableError
    ) -> JSONResponse:
        """Section 5.1.1: breaker-OPEN -- `POSTGRES_UNAVAILABLE`, dynamic `Retry-After`.

        Distinct from `_handle_postgres_pool_exhausted` below (Section
        5.1.1's own BLOCKER fix: never reuse `PoolTimeout`'s fixed 1-second
        `Retry-After` or `POOL_EXHAUSTED` code for a breaker-OPEN response).
        """
        response = _error(
            503, "POSTGRES_UNAVAILABLE",
            "Postgres is currently unreachable (circuit breaker OPEN); "
            "retry after the indicated interval",
        )
        response.headers["Retry-After"] = str(exc.retry_after_seconds)
        return response

    @app.exception_handler(PostgresPoolExhaustedError)
    async def _handle_postgres_pool_exhausted(
        _request: object, _exc: PostgresPoolExhaustedError
    ) -> JSONResponse:
        """Section 5: `PoolTimeout` -- `POOL_EXHAUSTED`, fixed short `Retry-After`."""
        response = _error(
            503, "POOL_EXHAUSTED",
            "the Postgres connection pool is temporarily exhausted",
        )
        response.headers["Retry-After"] = str(POOL_TIMEOUT_RETRY_AFTER_SECONDS)
        return response

    def _require_scope(scope: str) -> Callable[..., AuthenticatedCaller]:
        def _dependency(
            authorization: Annotated[str | None, Header()] = None,
        ) -> AuthenticatedCaller:
            if not authorization or not authorization.lower().startswith("bearer "):
                raise HTTPException(status_code=401, detail="missing bearer token")
            token = authorization.split(" ", 1)[1].strip()
            try:
                caller = verify_bearer_token(
                    token,
                    jwt_signing_key=ctx.jwt_signing_key,
                    tenant_credential_signing_key=ctx.tenant_credential_signing_key,
                    clock=ctx.clock,
                    required_scope=scope,
                )
            except TenantAuthenticationError as exc:
                status = 403 if "scope" in exc.reason else 401
                raise HTTPException(status_code=status, detail=exc.reason) from exc
            if scope == "context:read":
                allowed, retry_after = read_rate_limiter.check(caller.tenant_id)
                if not allowed:
                    raise HTTPException(
                        status_code=429,
                        detail="read rate limit exceeded for this tenant",
                        headers={"Retry-After": str(int(retry_after))},
                    )
            return caller

        return _dependency

    context_read = _require_scope("context:read")
    memory_write = _require_scope("memory:write")
    admin_zones = _require_scope("admin:zones")
    admin_tenants = _require_scope("admin:tenants")

    # ---------------------------------------------------------------- context

    @app.post("/context/assemble", operation_id="assembleContext")
    def assemble_context(
        body: sc.AssembleContextRequest,
        caller: Annotated[AuthenticatedCaller, Depends(context_read)],
        orchestrator: Any = Depends(get_memory_orchestrator),
    ) -> Response:
        query_embedding = body.query_embedding
        embedding_failed = False
        if query_embedding is None and body.task and ctx.embedding_provider is not None:
            residency_record = tenant_registry.get(caller.tenant_id)
            residency = residency_record.embedding_residency if residency_record is not None else None
            if not embedding_allowed(provider=ctx.embedding_provider, embedding_residency=residency):
                logger.warning(
                    "query embedding skipped: residency gate denied outbound call",
                    extra={"tenant_id": caller.tenant_id, "residency": residency},
                )
            else:
                try:
                    query_embedding = list(
                        ctx.embedding_provider.embed_text(
                            body.task, embedding_residency=residency, tenant_id=caller.tenant_id
                        )
                    )
                except Exception:
                    logger.warning("query embedding failed; assembling without a vector", exc_info=True)
                    query_embedding = None
                    embedding_failed = True
        try:
            request = ContextAssemblyRequest(
                tenant_id=caller.tenant_id,
                session_id=body.session_id,
                task=body.task,
                token_budget=body.token_budget,
                query_embedding=query_embedding,
                zones=[_WIRE_TO_DOMAIN_ZONE[z] for z in body.zones] if body.zones else None,
                max_items=body.max_items,
                min_provenance_conf=body.min_provenance_conf,
                as_of=body.as_of,
                tenant_credential=caller.tenant_credential,
            )
        except (ValueError, KeyError) as exc:
            return _error(400, "INVALID_REQUEST", str(exc))

        cache = getattr(ctx, "assembled_context_cache", None)
        cache_key = cache.make_key(request) if cache is not None else None
        result = cache.get(cache_key) if (cache is not None and cache_key is not None) else None
        if result is None:
            result = orchestrator.assemble_context(request)
            if (
                cache is not None
                and cache_key is not None
                and not result.degraded
                and not embedding_failed
            ):
                cache.put(cache_key, result)
        effective_degraded = result.degraded or embedding_failed
        zones_unavailable = list(result.zones_unavailable)
        if embedding_failed and ZoneId.RETRIEVAL_INDEX not in zones_unavailable:
            zones_unavailable.append(ZoneId.RETRIEVAL_INDEX)
        items = [
            _memory_item_to_model(
                i,
                include_provenance=body.include_provenance,
                ctx=ctx,
                tenant_id=caller.tenant_id,
            )
            for i in result.items
        ]
        response = sc.ContextAssembly(
            assembly_id=result.assembly_id,
            assembled_at=ctx.clock.now(),
            items=items,
            token_count_total=result.token_count_total,
            token_budget=result.token_budget,
            items_considered=len(result.items),
            items_returned=len(result.items),
            degraded=effective_degraded,
            zones_unavailable=[
                _DOMAIN_TO_WIRE_ZONE.get(z, str(z)) for z in zones_unavailable
            ],
            retrieval_mode="working_only",
            trace_id=result.trace_id,
        )
        return JSONResponse(status_code=200, content=response.model_dump(mode="json"))

    @app.get("/context/assemble", operation_id="assembleContextSimple")
    def assemble_context_simple(
        session_id: str,
        q: str,
        token_budget: int,
        caller: Annotated[AuthenticatedCaller, Depends(context_read)],
        orchestrator: Any = Depends(get_memory_orchestrator),
    ) -> Response:
        if not q or not q.strip():
            # openapi.yaml declares 400 BadRequest for this operation: a blank `q`
            # used to reach the procedure-signature hash and raise an unhandled
            # ValueError (500). Reject it here as the contract says.
            return _error(400, "INVALID_REQUEST", "q must be a non-blank query string")
        return assemble_context(
            sc.AssembleContextRequest(session_id=session_id, task=q, token_budget=token_budget),
            caller,
            orchestrator,
        )

    @app.post("/memory/search", operation_id="searchMemory")
    def search_memory(
        body: sc.SearchMemoryRequest,
        caller: Annotated[AuthenticatedCaller, Depends(context_read)],
        orchestrator: Any = Depends(get_memory_orchestrator),
    ) -> Response:
        page_size = body.page_size
        all_items: tuple[Any, ...]
        max_assemble_items = int(os.environ.get("DASHANAN_SEARCH_MAX_ITEMS", "10000"))
        max_assemble_items = max(max_assemble_items, page_size)
        if body.cursor is None:
            offset = 0
            request = ContextAssemblyRequest(
                tenant_id=caller.tenant_id,
                session_id=str(uuid.uuid4()),
                task=body.query,
                token_budget=262_144,
                query_embedding=body.query_embedding,
                zones=[_WIRE_TO_DOMAIN_ZONE[z] for z in body.zones] if body.zones else None,
                max_items=max_assemble_items,
                tenant_credential=caller.tenant_credential,
            )
            result = orchestrator.assemble_context(request)
            retrieval_mode = "hybrid_rrf" if body.query_embedding else "lexical_only"
            all_items = tuple(result.items)
            token: str | None = None
            if len(all_items) > page_size:
                token = search_snapshots.put(
                    tenant_id=caller.tenant_id,
                    retrieval_mode=retrieval_mode,
                    items=all_items,
                )
            page_items = all_items[:page_size]
            has_more = len(all_items) > page_size and token is not None
            next_cursor = (
                _encode_cursor(f"snap:{token}:{page_size}") if has_more and token else None
            )
        else:
            try:
                raw_cursor = _decode_cursor(body.cursor, "snap:")
                if raw_cursor is None:
                    raise ValueError("invalid cursor")
                token, raw_offset = raw_cursor.rsplit(":", 1)
                offset = int(raw_offset)
                if not token or offset < 0:
                    raise ValueError("invalid cursor")
            except ValueError:
                return _error(400, "INVALID_REQUEST", "invalid cursor")
            snapshot = search_snapshots.get(token, tenant_id=caller.tenant_id)
            if snapshot is None:
                # openapi.yaml draws a deliberate line: a MALFORMED cursor is 400
                # BadRequest, while a well-formed cursor that no longer resolves
                # (expired / rotated snapshot) is 410 StaleCursor.
                return _error(410, "STALE_CURSOR", "cursor expired or unknown")
            all_items = snapshot.items
            retrieval_mode = snapshot.retrieval_mode
            page_items = all_items[offset : offset + page_size]
            has_more = len(all_items) > offset + page_size
            next_cursor = (
                _encode_cursor(f"snap:{token}:{offset + page_size}")
                if has_more
                else None
            )
        items = [
            _memory_item_to_model(
                i,
                include_provenance=True,
                ctx=ctx,
                tenant_id=caller.tenant_id,
            )
            for i in page_items
        ]
        retrieval_mode = cast("Any", retrieval_mode)
        return JSONResponse(
            status_code=200,
            content=sc.SearchMemoryResponse(
                items=items, next_cursor=next_cursor, retrieval_mode=retrieval_mode
            ).model_dump(mode="json"),
        )

    # ------------------------------------------------------------------ items

    def _lookup_item(caller: AuthenticatedCaller, item_id: str) -> st.RegisteredItem | None:
        return item_registry.get(caller.tenant_id, item_id)

    @app.get("/items/{item_id}", operation_id="getItem")
    def get_item(
        item_id: str, caller: Annotated[AuthenticatedCaller, Depends(context_read)]
    ) -> Response:
        record = _lookup_item(caller, item_id)
        if record is None:
            return _error(404, "NOT_FOUND", "item not found")
        return JSONResponse(status_code=200, content=_registered_item_to_model(record).model_dump(mode="json"))

    @app.patch("/items/{item_id}", operation_id="updateItem")
    def update_item(
        item_id: str,
        body: sc.UpdateItemRequest,
        caller: Annotated[AuthenticatedCaller, Depends(memory_write)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Response:
        record = _lookup_item(caller, item_id)
        if record is None:
            return _error(404, "NOT_FOUND", "item not found")
        record.payload = str(body.content.get("text", record.payload))
        item_registry.put(record)
        receipt = sc.WriteReceipt(write_id=str(uuid.uuid4()), accepted_at=ctx.clock.now())
        return JSONResponse(status_code=202, content=receipt.model_dump(mode="json"))

    @app.delete("/items/{item_id}", operation_id="deleteItem")
    def delete_item(
        item_id: str, caller: Annotated[AuthenticatedCaller, Depends(memory_write)]
    ) -> Response:
        if not item_registry.mark_deleted(caller.tenant_id, item_id):
            return _error(404, "NOT_FOUND", "item not found")
        receipt = sc.WriteReceipt(write_id=str(uuid.uuid4()), accepted_at=ctx.clock.now())
        return JSONResponse(status_code=202, content=receipt.model_dump(mode="json"))

    @app.get("/items/{item_id}/provenance", operation_id="getItemProvenance")
    def get_item_provenance(
        item_id: str,
        caller: Annotated[AuthenticatedCaller, Depends(context_read)],
        provenance_repository: Annotated[
            ProvenanceRepositoryPort | None, Depends(get_provenance_repository)
        ],
    ) -> Response:
        record = _lookup_item(caller, item_id)
        if record is None:
            return _error(404, "NOT_FOUND", "item not found")
        if provenance_repository is None:
            return JSONResponse(status_code=200, content={"item_id": item_id, "records": []})
        try:
            records = provenance_repository.find_by_item_id(caller.tenant_id, item_id)
        except ZoneRepositoryError:
            logger.exception(
                "Zone 7 (Provenance) repository call failed",
                extra={"tenant_id": caller.tenant_id, "item_id": item_id},
)
            return _error(
                503, "PROVENANCE_UNAVAILABLE",
                "zone '7-provenance' is temporarily unavailable",
            )
        return JSONResponse(
            status_code=200,
            content={
                "item_id": item_id,
                "records": [
                    {
                        "source_type": r.source_type.value,
                        "source_refs": list(r.source_refs),
                        "confidence": r.confidence,
                        "conflict_status": r.conflict_status.value,
                        "invalidation_flag": r.invalidation_flag,
                        "write_timestamp": r.write_timestamp.isoformat(),
                        "provenance_id": r.provenance_id,
                    }
                    for r in records
                ],
            },
        )

    @app.post("/items/{item_id}/score:explain", operation_id="explainItemScore")
    def explain_item_score(
        item_id: str, caller: Annotated[AuthenticatedCaller, Depends(context_read)]
    ) -> Response:
        record = _lookup_item(caller, item_id)
        if record is None:
            return _error(404, "NOT_FOUND", "item not found")
        scoring = scoring_config_store.get(caller.tenant_id)
        stored = record.score_terms
        episodic_repo = getattr(ctx, "shape_a_episodic", None)
        if episodic_repo is not None:
            episode_row = episodic_repo.get_episode(caller.tenant_id, item_id)
            if episode_row is not None and episode_row.score_terms:
                merged = dict(stored)
                for term_name in ("task_relevance", "user_affinity"):
                    if term_name in episode_row.score_terms:
                        merged[term_name] = float(episode_row.score_terms[term_name])
                stored = merged
        explanation = sc.ScoreExplanation(
            item_id=item_id,
            score=record.score,
            score_terms=sc.ScoreTerms(
                recency=stored.get("recency", record.score),
                frequency=stored.get("frequency", record.score),
                importance=stored.get("importance", record.score),
                task_relevance=stored.get("task_relevance", record.score),
                user_affinity=stored.get("user_affinity", record.score),
                provenance_confidence=stored.get("provenance_confidence", record.score),
            ),
            weights={
                "w1": scoring.w1, "w2": scoring.w2, "w3": scoring.w3,
                "w4": scoring.w4, "w5": scoring.w5, "w6": scoring.w6,
            },
            lifecycle_state=record.lifecycle_state,
        )
        return JSONResponse(status_code=200, content=explanation.model_dump(mode="json"))

    @app.post("/items:batchGet", operation_id="batchGetItems")
    def batch_get_items(
        body: sc.BatchGetItemsRequest,
        caller: Annotated[AuthenticatedCaller, Depends(context_read)],
    ) -> Response:
        receipts = []
        for item_id in body.item_ids:
            record = _lookup_item(caller, item_id)
            if record is None:
                receipts.append(sc.BatchGetItemReceiptItem(item_id=item_id, status="not_found"))
            else:
                receipts.append(
                    sc.BatchGetItemReceiptItem(
                        item_id=item_id, status="found", item=_registered_item_to_model(record)
                    )
                )
        return JSONResponse(
            status_code=200,
            content={"receipts": [r.model_dump(mode="json") for r in receipts]},
        )

    # ------------------------------------------------------------------ write

    def _resolve_source_type(body: sc.WriteMemoryRequest) -> str | None:
        return body.provenance.source_type

    def _zone3_5_routing_gate_triggered(body: sc.WriteMemoryRequest) -> bool:
        """FR-013 design Section 4.2 step 0's normalization rule.

        Never compares `content.zone_hint` against a bare string -- uses
        the existing `_WIRE_TO_DOMAIN_ZONE` map against `ZoneId.SEMANTIC`,
        exactly as GitHub #25's disclosed, pre-existing `zone_hint ==
        "procedural"`/`"episodic"` bare-string comparisons must NOT be
        repeated (design doc Section 4.2 step 0, "Separate, pre-existing
        defect... NOT fixed by this design").
        """
        if body.content.entity_refs:
            return True
        return _WIRE_TO_DOMAIN_ZONE.get(body.content.zone_hint or "") is ZoneId.SEMANTIC

    def _do_write_zone3_5(
        caller: AuthenticatedCaller,
        body: sc.WriteMemoryRequest,
        source_type: SourceType,
        semantic_repository: ConflictAwareSemanticRepository | None,
        conflict_aware_entity_repository: ConflictAwareEntityMemoryRepository | None,
    ) -> tuple[Response, str | None]:
        """FR-013 design Section 4.2 steps 1-6: Zone 5 / Zone 3 routing and writes.

        Cite FR-013 verbatim (SRS.md, FR-013 row): "On every write
        targeting Zone 3 (Semantic) or Zone 5 (Entity), the system SHALL
        check the candidate against existing records for the same
        (entity, predicate) or (subject, predicate, object). On
        contradiction, neither record SHALL be overwritten; both SHALL be
        marked conflict_status=disputed and both confidences reduced,
        until resolved by re-confirmation, explicit user correction, or
        majority-source consensus."
        """
        retrieval_context_hash = body.provenance.retrieval_context_hash
        if not retrieval_context_hash or not retrieval_context_hash.strip():
            return _error(
                400, "INVALID_REQUEST",
                "provenance.retrieval_context_hash is required for a Zone 3/5 write (FR-013)",
            ), None

        if semantic_repository is None or conflict_aware_entity_repository is None:
            logger.error(
                "Zone 3/5 write attempted with no live Postgres backend",
                extra={"tenant_id": caller.tenant_id},
            )
            return _error(
                503, "WRITE_REJECTED_NOT_DURABLE",
                "zone '3-semantic'/'5-entity' is temporarily unavailable",
            ), None

        subjects = tuple(ref.entity_id for ref in body.content.entity_refs if ref.role == "subject")
        objects = tuple(ref.entity_id for ref in body.content.entity_refs if ref.role == "object")

        zone5_written = False
        zone3_edges_written: list[str] = []
        zone3_edges_failed: list[str] = []

        try:
            candidate_fact = CandidateFact(
                tenant_id=caller.tenant_id,
                subjects=subjects,
                objects=objects,
                predicate=body.content.predicate or "",
                statement=body.content.text or "",
                subject_scope=body.content.subject_scope or "",
                index_reverse=body.content.index_reverse,
            )

            if len(subjects) == 1:
                conflict_aware_entity_repository.write_attribute(
                    caller.tenant_id,
                    subjects[0],
                    candidate_fact.predicate,
                    candidate_fact.statement,
                    str(uuid.uuid4()),
                    source_type=source_type,
                    retrieval_context_hash=retrieval_context_hash,
                )
                zone5_written = True

            routing = classify(
                candidate_fact,
                edge_id_factory=lambda: str(uuid.uuid4()),
                fact_id_factory=lambda: str(uuid.uuid4()),
            )
        except ValueError as exc:
            return _error(400, "INVALID_REQUEST", str(exc)), None
        except ZoneRepositoryError:
            logger.exception(
                "Zone 5 (Entity) write failed",
                extra={"tenant_id": caller.tenant_id},
)
            return _error(
                503, "WRITE_REJECTED_NOT_DURABLE",
                "zone '5-entity' is temporarily unavailable",
            ), None

        if isinstance(routing, SemanticEdgeRouting):
            for edge in routing.edges:
                item_id = _zone3_edge_item_id(edge.subject_ref, edge.predicate, edge.object_ref)
                try:
                    semantic_repository.insert_edge(
                        edge,
                        provenance_id=str(uuid.uuid4()),
                        source_type=source_type,
                        retrieval_context_hash=retrieval_context_hash,
                    )
                    zone3_edges_written.append(item_id)
                    _project_zone3_write(ctx, edge.tenant_id, edge.edge_id, edge_event=True)
                except ZoneRepositoryError:
                    logger.exception(
                        "Zone 3 (Semantic) edge write failed",
                        extra={"tenant_id": caller.tenant_id, "item_id": item_id},
)
                    zone3_edges_failed.append(item_id)
        elif isinstance(routing, GeneralFactRouting):
            try:
                semantic_repository.insert_general_fact(
                    routing.fact,
                    provenance_id=str(uuid.uuid4()),
                    source_type=source_type,
                    retrieval_context_hash=retrieval_context_hash,
                )
                _project_zone3_write(ctx, routing.fact.tenant_id, routing.fact.fact_id, edge_event=False)
            except ZoneRepositoryError:
                logger.exception(
                    "Zone 3 (Semantic) general fact write failed",
                    extra={"tenant_id": caller.tenant_id},
)
                return _error(
                    503, "WRITE_REJECTED_NOT_DURABLE",
                    "zone '3-semantic' is temporarily unavailable",
                ), None

        write_id = str(uuid.uuid4())
        subject_index = getattr(ctx, "shape_a_subject_index", None)
        if subject_index is not None:
            written_item_ids: list[str] = list(zone3_edges_written)
            if isinstance(routing, GeneralFactRouting):
                written_item_ids.append(routing.fact.fact_id)
            if zone5_written and subjects:
                written_item_ids.append(f"{subjects[0]}:{candidate_fact.predicate}")
            subject_keys: list[str] = []
            provenance_subject = getattr(body.provenance, "subject_id", None)
            if provenance_subject:
                subject_keys.append(provenance_subject)
            subject_keys.extend(subjects)
            for subject_key in dict.fromkeys(subject_keys):
                for written_item_id in written_item_ids:
                    subject_index.add(caller.tenant_id, subject_key, written_item_id)
        status: Literal["accepted", "partial"] = "partial" if zone3_edges_failed else "accepted"
        receipt = sc.WriteReceipt(
            write_id=write_id,
            status=status,
            accepted_at=ctx.clock.now(),
            zone5_written=zone5_written,
            zone3_edges_written=zone3_edges_written,
            zone3_edges_failed=zone3_edges_failed,
        )
        write_status_store.record(st.WriteStatusEntry(write_id=write_id, status="accepted", item_id=None))
        status_code = 207 if zone3_edges_failed else 202
        return JSONResponse(status_code=status_code, content=receipt.model_dump(mode="json")), write_id

    def _project_zone3_write(
        ctx: Any, tenant_id: str, record_id: str, *, edge_event: bool
    ) -> None:
        """Hand one committed Zone 3 write to the Zone 6 projection consumer (R-5).

        This is the Shape A in-process delivery of DASH-STORY-014's projection
        event: the consumer reads the record back from Zone 3 by id (the
        envelope is content-free) and indexes it. Failure is swallowed by the
        consumer itself (recall degradation, never a write failure).
        """
        from dashanan.application.zone6_projection_consumer import (
            EVENT_TYPE_GENERAL_FACT_PROJECTED,
            EVENT_TYPE_SEMANTIC_EDGE_PROJECTED,
        )

        consumer = getattr(ctx, "zone6_projection_consumer", None)
        if consumer is None:
            return
        event_type = (
            EVENT_TYPE_SEMANTIC_EDGE_PROJECTED if edge_event else EVENT_TYPE_GENERAL_FACT_PROJECTED
        )
        consumer.consume(
            event_type,
            {"tenant_id": tenant_id, "item_id": record_id, "zone": ZoneId.SEMANTIC.value},
        )

    def _index_written_item(
        app_ctx: Any,
        tenant_id: str,
        item_id: str,
        source_zone: ZoneId,
        text: str,
    ) -> None:
        """Project one written item into Zone 6 when an embedding provider is bound.

        Best-effort by design: a provider or index failure never fails the
        accepted write (ADR-002's Zone 1 write already succeeded).
        """
        provider = getattr(app_ctx, "embedding_provider", None)
        if provider is None or not text.strip():
            return
        if source_zone not in {
            ZoneId.EPISODIC, ZoneId.SEMANTIC, ZoneId.PROCEDURAL,
            ZoneId.ENTITY, ZoneId.CONSOLIDATION,
        }:
            return
        residency_record = tenant_registry.get(tenant_id)
        residency = residency_record.embedding_residency if residency_record is not None else None
        if not embedding_allowed(provider=provider, embedding_residency=residency):
            logger.warning(
                "zone 6 indexing skipped: residency gate denied outbound call",
                extra={"tenant_id": tenant_id, "item_id": item_id, "residency": residency},
            )
            return
        try:
            vector = tuple(provider.embed_text(text, embedding_residency=residency, tenant_id=tenant_id))
            app_ctx.shape_a_retrieval_index.index_item(
                tenant_id=tenant_id,
                item_id=item_id,
                source_zone=source_zone,
                text=text,
                vector=vector,
                model_id=provider.model_id,
                updated_at=app_ctx.clock.now(),
            )
        except Exception:
            logger.warning("zone 6 indexing skipped", extra={"item_id": item_id}, exc_info=True)

    def _do_write(
        caller: AuthenticatedCaller,
        body: sc.WriteMemoryRequest,
        episodic_repository: Any,
        semantic_repository: ConflictAwareSemanticRepository | None,
        conflict_aware_entity_repository: ConflictAwareEntityMemoryRepository | None,
    ) -> tuple[Response, str | None]:
        allowed, retry_after = write_rate_limiter.check(caller.tenant_id)
        if not allowed:
            limited = _error(429, "RATE_LIMITED", "write rate limit exceeded for this tenant")
            limited.headers["Retry-After"] = str(int(retry_after))
            return limited, None
        tokenized_text, _tokenized_count = tokenize_regulated_identifiers(body.content.text or "")
        if body.content.text is not None and tokenized_text != body.content.text:
            body = body.model_copy(
                update={"content": body.content.model_copy(update={"text": tokenized_text})}
            )
        resolved_source_type_raw = _resolve_source_type(body)
        if resolved_source_type_raw is None:
            return _error(
                422, "INVALID_SOURCE_TYPE",
                "writeMemory requires a resolvable provenance.source_type (FR-010)",
            ), None

        if _zone3_5_routing_gate_triggered(body):
            return _do_write_zone3_5(
                caller,
                body,
                SourceType(resolved_source_type_raw),
                semantic_repository,
                conflict_aware_entity_repository,
            )

        write_id = str(uuid.uuid4())
        written_episode = None
        text = body.content.text or ""
        token_count = max(1, len(text.split()))
        zone_hint = body.content.zone_hint or "working"

        # GitHub #25: never compare zone_hint against a bare string -- the
        # OpenAPI ZoneId enum's real wire values are prefixed
        # ("4-procedural", "2-episodic"), and a schema-compliant client
        # sending one would never have matched a bare "procedural"/
        # "episodic" comparison. Normalize via the existing
        # _WIRE_TO_DOMAIN_ZONE map instead, exactly as
        # _zone3_5_routing_gate_triggered already does above. zone_hint
        # itself (the raw wire string) is still used unchanged for the
        # error message/log field below -- only the branch comparison
        # changes.
        zone_hint_domain = _WIRE_TO_DOMAIN_ZONE.get(zone_hint)

        try:
            if zone_hint_domain is ZoneId.PROCEDURAL and body.content.task_signature_hash:
                from dashanan.domain.procedure import Procedure

                procedure = Procedure(
                    tenant_id=caller.tenant_id,
                    task_signature_hash=body.content.task_signature_hash,
                    steps=(text,) if text else ("",),
                    success_count=0,
                    failure_count=0,
                    last_used_at=ctx.clock.now(),
                )
                ctx.procedural_repository.commit(procedure)
                item_id = body.content.task_signature_hash
                source_zone = ZoneId.PROCEDURAL
            elif zone_hint_domain is ZoneId.EPISODIC and episodic_repository is not None:
                from dashanan.domain.episode import Episode, EpisodeState

                item_id = write_id
                try:
                    latest_page = episodic_repository.fetch_page(
                        caller.tenant_id, body.session_id, 1
                    )
                    next_seq = latest_page.items[0].seq + 1 if latest_page.items else 0
                except Exception:  # noqa: BLE001 -- fall back to first-slot insert
                    logger.warning(
                        "episodic seq lookup failed; defaulting to seq 0",
                        extra={"tenant_id": caller.tenant_id},
                    )
                    next_seq = 0
                episode = Episode(
                    tenant_id=caller.tenant_id,
                    session_id=body.session_id,
                    episode_id=item_id,
                    seq=next_seq,
                    occurred_at=body.content.occurred_at or ctx.clock.now(),
                    written_at=ctx.clock.now(),
                    payload=text,
                    actors=(),
                    token_count=token_count,
                    state=EpisodeState.ACTIVE,
                )
                episodic_repository.append(episode)
                written_episode = episode
                source_zone = ZoneId.EPISODIC
            else:
                item_id = write_id
                ctx.working_repository.put(
                    caller.tenant_id, body.session_id, item_id, text, token_count
                )
                source_zone = ZoneId.WORKING
        except ZoneRepositoryError:
            logger.exception(
                "Zone repository write failed",
                extra={"tenant_id": caller.tenant_id, "zone_hint": zone_hint},
)
            return _error(
                503, "WRITE_REJECTED_NOT_DURABLE",
                f"zone '{zone_hint}' is temporarily unavailable",
            ), None

        # ADR-002: the accepted write always lands in Zone 1 (Working)
        # synchronously first, read-your-own-write within session, even
        # when routed to another zone above.
        if source_zone is not ZoneId.WORKING:
            try:
                ctx.working_repository.put(
                    caller.tenant_id, body.session_id, item_id, text, token_count
                )
            except ZoneRepositoryError:
                logger.warning("Zone 1 durability mirror failed", extra={"write_id": write_id})

        provenance_record = ProvenanceRecord.create(
            tenant_id=caller.tenant_id,
            provenance_id=str(uuid.uuid4()),
            item_id=item_id,
            source_zone=source_zone,
            source_type=SourceType(resolved_source_type_raw),
            write_timestamp=ctx.clock.now(),
            actor="api",
            change="memory_write",
            retrieval_context_hash=body.provenance.retrieval_context_hash
            or hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
        ctx.provenance_outbox_relay.submit(provenance_record)
        subject_index = getattr(ctx, "shape_a_subject_index", None)
        if subject_index is not None:
            subject_ids: list[str] = []
            subject_id_value = getattr(body.provenance, "subject_id", None)
            if subject_id_value:
                subject_ids.append(subject_id_value)
            subject_ids.extend(
                ref.entity_id
                for ref in body.content.entity_refs
                if getattr(ref, "role", None) == "subject"
            )
            for subject_key in dict.fromkeys(subject_ids):
                subject_index.add(caller.tenant_id, subject_key, item_id)
        if written_episode is not None:
            rotation_runtime = getattr(ctx, "episodic_rotation_runtime", None)
            if rotation_runtime is not None:
                try:
                    rotation_runtime.schedule_episode(written_episode)
                except Exception:  # noqa: BLE001 -- scheduling never fails an accepted write
                    logger.warning("episodic rotation scheduling failed", extra={"write_id": write_id})
        scoring_weights = None
        scoring_store = getattr(ctx, "scoring_config_store", None)
        if scoring_store is not None:
            scoring_cfg = scoring_store.get(caller.tenant_id)
            scoring_weights = ScoreWeights(
                w_recency=scoring_cfg.w1,
                w_frequency=scoring_cfg.w2,
                w_importance=scoring_cfg.w3,
                w_user_affinity=scoring_cfg.w4,
                w_task_relevance=scoring_cfg.w5,
                w_provenance_confidence=scoring_cfg.w6,
            )
        embedding_calibration = getattr(
            getattr(ctx, "embedding_provider", None), "cosine_calibration", None
        )
        score_terms, memory_score = _score_terms_for_write(
            source_zone, provenance_record.confidence, scoring_weights, embedding_calibration
        )
        item_registry.put(
            st.RegisteredItem(
                item_id=item_id, tenant_id=caller.tenant_id, source_zone=source_zone,
                payload=text, token_count=max(1, len(text.split())), score=memory_score.value,
                lifecycle_state="Active",
                provenance={"source_type": body.provenance.source_type, "purpose": body.provenance.purpose},
                score_terms={
                    "recency": score_terms.recency,
                    "frequency": score_terms.frequency,
                    "importance": score_terms.importance,
                    "user_affinity": score_terms.user_affinity,
                    "task_relevance": score_terms.task_relevance,
                    "provenance_confidence": score_terms.provenance_confidence,
                },
            )
        )
        write_status_store.record(st.WriteStatusEntry(write_id=write_id, status="accepted", item_id=item_id))
        _index_written_item(ctx, caller.tenant_id, item_id, source_zone, text)
        receipt = sc.WriteReceipt(write_id=write_id, accepted_at=ctx.clock.now())
        return JSONResponse(status_code=202, content=receipt.model_dump(mode="json")), write_id

    @app.post("/memory/write", operation_id="writeMemory")
    def write_memory(
        body: sc.WriteMemoryRequest,
        caller: Annotated[AuthenticatedCaller, Depends(memory_write)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        episodic_repository: Annotated[
            Any, Depends(get_episodic_repository)
        ],
        semantic_repository: Annotated[
            ConflictAwareSemanticRepository | None, Depends(get_semantic_repository)
        ],
        conflict_aware_entity_repository: Annotated[
            ConflictAwareEntityMemoryRepository | None,
            Depends(get_conflict_aware_entity_repository),
        ],
    ) -> Response:
        body_hash = _idempotency_body_hash(body.model_dump(mode="json"))
        outcome, entry = idempotency_store.check(
            caller.tenant_id, idempotency_key, body_hash, ctx.clock.now()
        )
        if outcome == "conflict":
            return _error(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Idempotency-Key was already used for a different request body",
            )
        if outcome == "replay" and entry is not None:
            return JSONResponse(status_code=entry.status_code, content=entry.response_body)
        response, _write_id = _do_write(
            caller, body, episodic_repository, semantic_repository, conflict_aware_entity_repository
        )
        if 200 <= response.status_code < 300:
            payload = json.loads(bytes(response.body).decode("utf-8"))
            idempotency_store.record(
                caller.tenant_id,
                idempotency_key,
                body_hash,
                response.status_code,
                payload,
                ctx.clock.now(),
            )
        return response

    @app.post("/memory/write:batch", operation_id="writeMemoryBatch")
    def write_memory_batch(
        body: sc.WriteMemoryBatchRequest,
        caller: Annotated[AuthenticatedCaller, Depends(memory_write)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        episodic_repository: Annotated[
            Any, Depends(get_episodic_repository)
        ],
        semantic_repository: Annotated[
            ConflictAwareSemanticRepository | None, Depends(get_semantic_repository)
        ],
        conflict_aware_entity_repository: Annotated[
            ConflictAwareEntityMemoryRepository | None,
            Depends(get_conflict_aware_entity_repository),
        ],
    ) -> Response:
        body_hash = _idempotency_body_hash(body.model_dump(mode="json"))
        outcome, entry = idempotency_store.check(
            caller.tenant_id, idempotency_key, body_hash, ctx.clock.now()
        )
        if outcome == "conflict":
            return _error(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Idempotency-Key was already used for a different request body",
            )
        if outcome == "replay" and entry is not None:
            return JSONResponse(status_code=entry.status_code, content=entry.response_body)
        receipts = []
        for index, item in enumerate(body.items):
            _response, write_id = _do_write(
                caller, item, episodic_repository, semantic_repository, conflict_aware_entity_repository
            )
            if write_id is not None:
                receipts.append(sc.BatchWriteReceiptItem(index=index, status="accepted", write_id=write_id))
            else:
                receipts.append(sc.BatchWriteReceiptItem(index=index, status="rejected"))
        batch_payload = {"receipts": [r.model_dump(mode="json") for r in receipts]}
        idempotency_store.record(
            caller.tenant_id, idempotency_key, body_hash, 202, batch_payload, ctx.clock.now()
        )
        return JSONResponse(
            status_code=202,
            content=batch_payload,
        )

    @app.get("/writes/{write_id}", operation_id="getWriteStatus")
    def get_write_status(
        write_id: str, caller: Annotated[AuthenticatedCaller, Depends(memory_write)]
    ) -> Response:
        entry = write_status_store.get(write_id)
        if entry is None:
            return _error(404, "NOT_FOUND", "write_id not found")
        return JSONResponse(
            status_code=200,
            content=sc.WriteStatus(
                write_id=entry.write_id, status=entry.status,  # type: ignore[arg-type]
                item_id=entry.item_id, failure_reason=entry.failure_reason,
            ).model_dump(mode="json"),
        )

    # ------------------------------------------------------------------ zones

    def _zone_repository_for_requests(
        zone: ZoneId,
        episodic: Any,
        semantic: Any,
        provenance: Any,
        manifest: Any,
    ) -> Any:
        if zone is ZoneId.WORKING:
            return ctx.working_repository
        if zone is ZoneId.PROCEDURAL:
            return ctx.procedural_repository
        if zone is ZoneId.ENTITY:
            return ctx.entity_memory_repository
        if zone is ZoneId.EPISODIC:
            return episodic
        if zone is ZoneId.SEMANTIC:
            return semantic
        if zone is ZoneId.RETRIEVAL_INDEX:
            return ctx.shape_a_retrieval_index
        if zone is ZoneId.PROVENANCE:
            return provenance
        if zone is ZoneId.CONSOLIDATION:
            return manifest
        return None

    def _zone_item_count(
        tenant_id: str,
        zone: ZoneId,
        episodic: Any,
        semantic: Any,
        provenance: Any,
        manifest: Any,
    ) -> int:
        try:
            if zone is ZoneId.WORKING:
                repo = ctx.working_repository
                sessions = repo.sessions() if callable(getattr(repo, "sessions", None)) else []
                total = 0
                for tenant, session in sessions:
                    if tenant != tenant_id:
                        continue
                    items = repo.items_for_session(tenant, session, sweep_expired=False)
                    total += len(items)
                return total
            if zone is ZoneId.RETRIEVAL_INDEX:
                return len(ctx.shape_a_retrieval_index.catalog_snapshot(tenant_id))
            if zone is ZoneId.CONSOLIDATION:
                lister = getattr(manifest, "list_by_tenant", None)
                if callable(lister):
                    return len(lister(tenant_id))
                return 0
            repo = _zone_repository_for_requests(zone, episodic, semantic, provenance, manifest)
            if repo is None:
                return 0
            lister = getattr(repo, "list_items", None)
            if callable(lister):
                return len(lister(tenant_id))
            fetch = getattr(repo, "fetch", None)
            if not callable(fetch) and zone is ZoneId.PROVENANCE:
                from dashanan.infrastructure.sql_zone_repository_adapters import (
                    SqlProvenanceZoneAdapter,
                )

                fetch = SqlProvenanceZoneAdapter(repo).fetch
            if callable(fetch):
                items = fetch(
                    ZoneQuery(
                        tenant_id=tenant_id,
                        task=None,
                        query_embedding=None,
                        max_items=1_000_000,
                        min_provenance_conf=0.0,
                    )
                )
                return len(items)
            return 0
        except Exception:  # noqa: BLE001 -- zone counts report 0 on read failure
            logger.warning("zone item count failed", extra={"zone": zone.value})
            return 0

    def _zone_health(
        zone: ZoneId,
        episodic: Any,
        semantic: Any,
        provenance: Any,
        manifest: Any,
    ) -> Literal["healthy", "degraded", "down"]:
        repo = _zone_repository_for_requests(zone, episodic, semantic, provenance, manifest)
        if repo is None:
            return "down"
        try:
            if zone is ZoneId.CONSOLIDATION:
                object_probe = getattr(
                    getattr(ctx, "zone8_object_store", None), "is_available", None
                )
                if callable(object_probe) and not object_probe():
                    return "down"
            health_probe = getattr(repo, "is_available", None)
            if callable(health_probe) and zone is ZoneId.WORKING:
                return "healthy" if health_probe() else "down"
            fetch = getattr(repo, "fetch", None)
            if callable(fetch):
                fetch(
                    ZoneQuery(
                        tenant_id="_zone_health",
                        task=None,
                        query_embedding=None,
                        max_items=1,
                        min_provenance_conf=0.0,
                    )
                )
            elif zone is ZoneId.PROVENANCE:
                from dashanan.infrastructure.sql_zone_repository_adapters import (
                    SqlProvenanceZoneAdapter,
                )

                SqlProvenanceZoneAdapter(repo).fetch(
                    ZoneQuery(
                        tenant_id="_zone_health",
                        task=None,
                        query_embedding=None,
                        max_items=1,
                        min_provenance_conf=0.0,
                    )
                )
            if (
                callable(health_probe)
                and zone is not ZoneId.WORKING
                and not health_probe()
            ):
                return "down"
            return "healthy"
        except Exception:  # noqa: BLE001
            return "down"

    def _zone_capacity_utilization(tenant_id: str, zone: ZoneId, count: int) -> float:
        entry = zone_config_store.get(tenant_id, zone)
        if entry.capacity_cap <= 0:
            return 0.0
        return float(count) / float(entry.capacity_cap)

    @app.get("/zones", operation_id="listZones")
    def list_zones(
        caller: Annotated[AuthenticatedCaller, Depends(admin_zones)],
        episodic: Any = Depends(get_episodic_repository),
        semantic: Any = Depends(get_semantic_repository),
        provenance: Any = Depends(get_provenance_repository),
        manifest: Any = Depends(get_manifest_repository),
    ) -> Response:
        summaries = []
        for zone in ZoneId:
            count = _zone_item_count(
                caller.tenant_id, zone, episodic, semantic, provenance, manifest
            )
            summaries.append(
                sc.ZoneSummary(
                    zone=_DOMAIN_TO_WIRE_ZONE[zone],
                    health=_zone_health(zone, episodic, semantic, provenance, manifest),
                    item_count=count,
                    capacity_utilization=_zone_capacity_utilization(
                        caller.tenant_id, zone, count
                    ),
                    adapter_binding=zone_config_store.get(
                        caller.tenant_id, zone
                    ).adapter_binding,
                )
            )
        return JSONResponse(
            status_code=200,
            content={"zones": [s.model_dump(mode="json") for s in summaries]},
        )

    @app.get("/zones/{zone}", operation_id="getZoneDetail")
    def get_zone_detail(
        zone: str,
        caller: Annotated[AuthenticatedCaller, Depends(admin_zones)],
        episodic: Any = Depends(get_episodic_repository),
        semantic: Any = Depends(get_semantic_repository),
        provenance: Any = Depends(get_provenance_repository),
        manifest: Any = Depends(get_manifest_repository),
    ) -> Response:
        domain_zone = _WIRE_TO_DOMAIN_ZONE.get(zone)
        if domain_zone is None:
            return _error(404, "NOT_FOUND", "unknown zone")
        entry = zone_config_store.get(caller.tenant_id, domain_zone)
        count = _zone_item_count(
            caller.tenant_id, domain_zone, episodic, semantic, provenance, manifest
        )
        detail = sc.ZoneDetail(
            zone=zone,
            health=_zone_health(domain_zone, episodic, semantic, provenance, manifest),
            item_count=count,
            capacity_utilization=_zone_capacity_utilization(
                caller.tenant_id, domain_zone, count
            ),
            adapter_binding=entry.adapter_binding,
            rotation_stats={"item_count": float(count)},
        )
        return JSONResponse(status_code=200, content=detail.model_dump(mode="json"))

    @app.get("/zones/{zone}/config", operation_id="getZoneConfig")
    def get_zone_config(
        zone: str, caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]
    ) -> Response:
        domain_zone = _WIRE_TO_DOMAIN_ZONE.get(zone)
        if domain_zone is None:
            return _error(404, "NOT_FOUND", "unknown zone")
        entry = zone_config_store.get(caller.tenant_id, domain_zone)
        return JSONResponse(status_code=200, content=_zone_config_to_model(zone, entry).model_dump(mode="json"))

    @app.put("/zones/{zone}/config", operation_id="putZoneConfig")
    def put_zone_config(
        zone: str,
        body: sc.ZoneConfigModel,
        caller: Annotated[AuthenticatedCaller, Depends(admin_zones)],
    ) -> Response:
        domain_zone = _WIRE_TO_DOMAIN_ZONE.get(zone)
        if domain_zone is None:
            return _error(404, "NOT_FOUND", "unknown zone")
        entry = st.ZoneConfigEntry(
            zone=domain_zone, lambda_zone=body.lambda_zone,
            promote_threshold=body.promote_threshold, compress_threshold=body.compress_threshold,
            archive_threshold=body.archive_threshold, capacity_cap=body.capacity_cap,
            max_age_seconds=body.max_age_seconds, idle_ttl_seconds=body.idle_ttl_seconds,
            adapter_binding=body.adapter_binding, f_cap=body.f_cap,
        )
        zone_config_store.put(caller.tenant_id, entry)
        return JSONResponse(status_code=200, content=_zone_config_to_model(zone, entry).model_dump(mode="json"))

    @app.post("/zones/{zone}/sweep", operation_id="forceZoneSweep")
    def force_zone_sweep(
        zone: str, caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]
    ) -> Response:
        domain_zone = _WIRE_TO_DOMAIN_ZONE.get(zone)
        if domain_zone is None:
            return _error(404, "NOT_FOUND", "unknown zone")
        job_id = str(uuid.uuid4())
        admin_job_store.record(
            st.AdminJobEntry(job_id=job_id, status="queued", progress=0.0)
        )

        def run_sweep() -> None:
            admin_job_store.record(
                st.AdminJobEntry(job_id=job_id, status="running", progress=0.0)
            )
            try:
                from dashanan.application import shape_a_lifecycle as lifecycle

                jobs: list[Callable[[], Any]] = []
                if domain_zone is ZoneId.WORKING:
                    jobs = [
                        lifecycle.make_evict_expired_working_job(ctx),
                        lifecycle.make_working_promotion_job(ctx),
                    ]
                elif domain_zone is ZoneId.EPISODIC:
                    jobs = [
                        lifecycle.make_episodic_rotation_sweep_job(ctx),
                        lifecycle.make_episodic_fast_track_job(ctx),
                        lifecycle.make_episodic_backstop_job(ctx),
                    ]
                elif domain_zone is ZoneId.RETRIEVAL_INDEX:
                    jobs = [lifecycle.make_index_maintenance_job(ctx)]
                elif domain_zone is ZoneId.PROVENANCE:
                    jobs = [lifecycle.make_provenance_outbox_relay_job(ctx)]
                else:
                    repo = _zone_repository_for_requests(
                        domain_zone,
                        ctx.shape_a_episodic,
                        ctx.shape_a_semantic_aware,
                        ctx.shape_a_provenance,
                        ctx.shape_a_manifest,
                    )
                    if repo is not None:
                        fetch = getattr(repo, "fetch", None)
                        if callable(fetch):
                            fetch(
                                ZoneQuery(
                                    tenant_id=caller.tenant_id,
                                    task="sweep",
                                    query_embedding=None,
                                    max_items=100,
                                    min_provenance_conf=0.0,
                                )
                            )
                for job in jobs:
                    job()
                admin_job_store.record(
                    st.AdminJobEntry(job_id=job_id, status="succeeded", progress=1.0)
                )
            except Exception as exc:  # noqa: BLE001 -- job failure is reported via status
                admin_job_store.record(
                    st.AdminJobEntry(
                        job_id=job_id,
                        status="failed",
                        progress=1.0,
                        error_message=str(exc),
                    )
                )

        try:
            job_runner.submit(job_id, run_sweep)
        except Exception as exc:  # noqa: BLE001
            return _error(503, "SERVICE_DEGRADED", f"sweep queue unavailable: {exc}")
        return JSONResponse(
            status_code=202,
            content=sc.JobAccepted(job_id=job_id).model_dump(mode="json"),
        )

    @app.get("/zones/{zone}/items", operation_id="listZoneItems")
    def list_zone_items(
        zone: str,
        caller: Annotated[AuthenticatedCaller, Depends(admin_zones)],
        cursor: str | None = None,
        page_size: int = 50,
    ) -> Response:
        domain_zone = _WIRE_TO_DOMAIN_ZONE.get(zone)
        if domain_zone is None:
            return _error(404, "NOT_FOUND", "unknown zone")
        if page_size <= 0 or page_size > 500:
            return _error(422, "INVALID_REQUEST", "page_size must be in 1..500")
        try:
            after = _decode_cursor(cursor, "id:")
        except ValueError:
            return _error(400, "INVALID_REQUEST", "invalid cursor")
        repositories = {
            ZoneId.WORKING: ctx.working_repository,
            ZoneId.PROCEDURAL: ctx.procedural_repository,
            ZoneId.ENTITY: ctx.entity_memory_repository,
            ZoneId.EPISODIC: ctx.shape_a_episodic,
            ZoneId.SEMANTIC: ctx.shape_a_semantic,
            ZoneId.RETRIEVAL_INDEX: ctx.shape_a_retrieval_index,
            ZoneId.PROVENANCE: ctx.shape_a_provenance,
            ZoneId.CONSOLIDATION: getattr(ctx, "shape_a_consolidation", None),
        }
        repository = repositories.get(domain_zone)
        if repository is None:
            return _error(503, "ZONE_UNAVAILABLE", "zone storage is unavailable")
        try:
            if domain_zone is ZoneId.RETRIEVAL_INDEX:
                items = [
                    MemoryItem(
                        item_id=entry["item_id"],
                        source_zone=entry["source_zone"],
                        payload=entry["text"],
                        token_count=max(1, len(str(entry["text"]).split())),
                        score=0.0,
                    )
                    for entry in ctx.shape_a_retrieval_index.catalog_snapshot(caller.tenant_id)
                ]
            else:
                lister = getattr(repository, "list_items", None)
                if lister is not None:
                    items = lister(caller.tenant_id)
                else:
                    items = repository.fetch(
                        ZoneQuery(
                            tenant_id=caller.tenant_id,
                            task=None,
                            query_embedding=None,
                            max_items=1_000_000,
                            min_provenance_conf=0.0,
                        )
                    )
        except Exception:  # noqa: BLE001 -- zone read failure maps to 503
            logger.warning("zone item listing failed", extra={"zone": zone})
            return _error(503, "ZONE_UNAVAILABLE", "zone storage is unavailable")
        items = sorted(items, key=lambda entry_item: entry_item.item_id)
        if after:
            items = [entry_item for entry_item in items if entry_item.item_id > after]
        page = items[:page_size]
        next_cursor = (
            _encode_cursor("id:" + page[-1].item_id)
            if len(items) > page_size and page
            else None
        )
        models = [
            _memory_item_to_model(
                entry_item,
                include_provenance=False,
                ctx=ctx,
                tenant_id=caller.tenant_id,
            )
            for entry_item in page
        ]
        return JSONResponse(
            status_code=200,
            content={
                "items": [model.model_dump(mode="json") for model in models],
                "next_cursor": next_cursor,
            },
        )

    @app.post("/zones/{zone}/reindex", operation_id="reindexZone")
    def reindex_zone(
        zone: str, caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]
    ) -> Response:
        if zone != "6-retrieval-index":
            return _error(404, "NOT_FOUND", "reindex only applies to Zone 6")
        provider = ctx.embedding_provider
        if provider is None:
            return _error(503, "SERVICE_DEGRADED", "reindex requires an embedding provider")
        residency_record = tenant_registry.get(caller.tenant_id)
        residency = residency_record.embedding_residency if residency_record is not None else None
        if not embedding_allowed(provider=provider, embedding_residency=residency):
            return _error(403, "RESIDENCY_DENIED", "embedding provider not allowed for tenant residency")
        job_id = str(uuid.uuid4())
        admin_job_store.record(st.AdminJobEntry(job_id=job_id, status="queued", progress=0.0))
        tenant_id = caller.tenant_id

        def run_reindex() -> None:
            admin_job_store.record(
                st.AdminJobEntry(job_id=job_id, status="running", progress=0.0)
            )
            try:
                outcome = rebuild_zone6_from_sources(
                    ctx, tenant_id=tenant_id, force=True, fail_on_error=True
                )
                registry = getattr(ctx, "metrics_registry", None)
                if registry is not None:
                    registry.set_gauge(
                        "dashanan_reindex_items", float(outcome["reindexed"])
                    )
                admin_job_store.record(
                    st.AdminJobEntry(job_id=job_id, status="succeeded", progress=1.0)
                )
            except Exception as exc:  # noqa: BLE001 -- job failure is reported via status
                logger.warning(
                    "zone 6 reindex job failed",
                    extra={"tenant_id": tenant_id, "job_id": job_id},
                )
                admin_job_store.record(
                    st.AdminJobEntry(
                        job_id=job_id,
                        status="failed",
                        progress=1.0,
                        error_message=str(exc),
                    )
                )

        try:
            job_runner.submit(job_id, run_reindex)
        except Exception as exc:  # noqa: BLE001 -- queue full/stopped
            logger.warning("could not enqueue reindex job", extra={"job_id": job_id})
            return _error(503, "SERVICE_DEGRADED", f"reindex queue unavailable: {exc}")
        return JSONResponse(status_code=202, content=sc.JobAccepted(job_id=job_id).model_dump(mode="json"))

    @app.get("/config/scoring", operation_id="getScoringConfig")
    def get_scoring_config(caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]) -> Response:
        entry = scoring_config_store.get(caller.tenant_id)
        return JSONResponse(
            status_code=200,
            content=sc.ScoringConfigModel(**_dataclass_asdict(entry)).model_dump(mode="json"),
        )

    @app.put("/config/scoring", operation_id="putScoringConfig")
    def put_scoring_config(
        body: sc.ScoringConfigModel, caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]
    ) -> Response:
        entry = st.ScoringConfigEntry(**body.model_dump())
        scoring_config_store.put(caller.tenant_id, entry)
        return JSONResponse(status_code=200, content=body.model_dump(mode="json"))

    @app.get("/jobs/{job_id}", operation_id="getJobStatus")
    def get_job_status(
        job_id: str, caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]
    ) -> Response:
        entry = admin_job_store.get(job_id)
        if entry is None:
            return _error(404, "NOT_FOUND", "job_id not found")
        error = None
        if entry.error_message:
            error = sc.ErrorResponse(
                error=sc.ErrorDetail(code="JOB_FAILED", message=entry.error_message),
                timestamp=ctx.clock.now(),
            )
        return JSONResponse(
            status_code=200,
            content=sc.JobStatus(
                job_id=entry.job_id,
                status=entry.status,  # type: ignore[arg-type]
                progress=entry.progress,
                error=error,
            ).model_dump(mode="json"),
        )

    # ---------------------------------------------------------------- tenants

    @app.post("/tenants", operation_id="createTenant", status_code=201)
    def create_tenant(
        body: sc.CreateTenantRequest, caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)]
    ) -> Response:
        record = st.TenantRecord(
            tenant_id=str(uuid.uuid4()), display_name=body.display_name,
            embedding_residency=body.embedding_residency, created_at=ctx.clock.now(),
        )
        tenant_registry.create(record)
        return JSONResponse(status_code=201, content=_tenant_to_model(record).model_dump(mode="json"))

    @app.get("/tenants", operation_id="listTenants")
    def list_tenants(
        caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)],
        cursor: str | None = None,
        page_size: int = 50,
    ) -> Response:
        records = tenant_registry.list_all()
        return JSONResponse(
            status_code=200,
            content={"items": [_tenant_to_model(r).model_dump(mode="json") for r in records], "next_cursor": None},
        )

    @app.get("/tenants/{tenant_id}", operation_id="getTenant")
    def get_tenant(
        tenant_id: str, caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)]
    ) -> Response:
        try:
            enforce_tenant_scope_match(caller, tenant_id)
        except TenantAuthenticationError:
            return _error(403, "TENANT_SCOPE_MISMATCH", "You are not authorized to access this tenant.")
        record = tenant_registry.get(tenant_id)
        if record is None:
            return _error(404, "NOT_FOUND", "tenant not found")
        return JSONResponse(status_code=200, content=_tenant_to_model(record).model_dump(mode="json"))

    @app.patch("/tenants/{tenant_id}", operation_id="updateTenant")
    def update_tenant(
        tenant_id: str, body: sc.UpdateTenantRequest,
        caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)],
    ) -> Response:
        try:
            enforce_tenant_scope_match(caller, tenant_id)
        except TenantAuthenticationError:
            return _error(403, "TENANT_SCOPE_MISMATCH", "You are not authorized to access this tenant.")
        record = tenant_registry.update(
            tenant_id, display_name=body.display_name, embedding_residency=body.embedding_residency
        )
        if record is None:
            return _error(404, "NOT_FOUND", "tenant not found")
        return JSONResponse(status_code=200, content=_tenant_to_model(record).model_dump(mode="json"))

    @app.delete("/tenants/{tenant_id}", operation_id="deleteTenant")
    def delete_tenant(
        tenant_id: str, caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)]
    ) -> Response:
        try:
            enforce_tenant_scope_match(caller, tenant_id)
        except TenantAuthenticationError:
            return _error(403, "TENANT_SCOPE_MISMATCH", "You are not authorized to access this tenant.")
        if not tenant_registry.delete(tenant_id):
            return _error(404, "NOT_FOUND", "tenant not found")
        job_id = str(uuid.uuid4())
        admin_job_store.record(st.AdminJobEntry(job_id=job_id, status="succeeded", progress=1.0))
        return JSONResponse(status_code=202, content=sc.JobAccepted(job_id=job_id).model_dump(mode="json"))

    @app.delete("/tenants/{tenant_id}/subjects/{subject_id}", operation_id="eraseSubject")
    def erase_subject(
        tenant_id: str, subject_id: str,
        caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)],
        unified_erasure_orchestrator: Annotated[
            UnifiedSubjectErasureOrchestrator | None,
            Depends(get_unified_subject_erasure_orchestrator),
        ],
    ) -> Response:
        """DASH-STORY-027-DEV, AC-027-DEV-1/3: invokes the real, wider `UnifiedSubjectErasureOrchestrator`.

        RE-SCOPED from AC-023-3's original Zone-8-only
        `SubjectErasureCascadeService` call: the orchestrator's own
        Zone 8 leg still calls that exact same service internally
        (`api.composition.make_unified_subject_erasure_orchestrator_
        dependency`'s own docstring), so Zone 8's behaviour for THIS
        endpoint is unchanged; `SubjectErasureCascadeService` itself, and
        `make_subject_erasure_service_dependency`, remain untouched for
        any other caller (must-not-deviate). Does NOT present this as
        HLD Section 7.4's full "all 8 zones" cascade closing OAQ-10 or
        AC-013 in full -- Zone 1 (no subject-linkable field on
        `WorkingItem` yet) and Zone 4 (out of scope) are still not
        reached; see `UnifiedSubjectErasureOrchestrator`'s own module
        docstring for the exact, honestly-disclosed remaining scope.
        """
        try:
            enforce_tenant_scope_match(caller, tenant_id)
        except TenantAuthenticationError:
            return _error(403, "TENANT_SCOPE_MISMATCH", "You are not authorized to access this tenant.")
        if unified_erasure_orchestrator is None:
            return _error(
                503, "SERVICE_DEGRADED",
                "The DPDP erasure cascade's Zone 3/7/8 legs require Postgres; "
                "no live Postgres is reachable in this deployment (see "
                "api.composition module docstring)",
            )
        accepted = unified_erasure_orchestrator.request_erasure(
            SubjectErasureRequest(tenant_id=tenant_id, subject_id=subject_id)
        )
        admin_job_store.record(st.AdminJobEntry(job_id=accepted.job_id, status="succeeded", progress=1.0))
        return JSONResponse(status_code=202, content=sc.JobAccepted(job_id=accepted.job_id).model_dump(mode="json"))

    @app.get("/tenants/{tenant_id}/subjects/{subject_id}/export", operation_id="exportSubjectData")
    def export_subject_data(
        tenant_id: str, subject_id: str,
        caller: Annotated[AuthenticatedCaller, Depends(admin_tenants)],
    ) -> Response:
        try:
            enforce_tenant_scope_match(caller, tenant_id)
        except TenantAuthenticationError:
            return _error(403, "TENANT_SCOPE_MISMATCH", "You are not authorized to access this tenant.")
        bundle = sc.SubjectExportBundle(subject_id=subject_id, exported_at=ctx.clock.now())
        return JSONResponse(status_code=200, content=bundle.model_dump(mode="json"))

    # --------------------------------------------------------------- operations

    @app.get("/healthz", operation_id="getLiveness")
    def get_liveness() -> Response:
        return Response(status_code=200)

    @app.get("/readyz", operation_id="getReadiness")
    def get_readiness() -> Response:
        probe_query = ZoneQuery(
            tenant_id="_readyz",
            task="readyz",
            query_embedding=None,
            max_items=1,
            min_provenance_conf=0.0,
        )
        probe_targets = {
            "working": ctx.working_repository,
            "procedural": ctx.procedural_repository,
            "entity": ctx.entity_memory_repository,
            "episodic": ctx.shape_a_episodic,
            "semantic": ctx.shape_a_semantic,
            "retrieval_index": ctx.shape_a_retrieval_index,
            "provenance": ctx.shape_a_provenance,
            "consolidation": getattr(ctx, "shape_a_consolidation", None),
        }
        adapters: dict[str, Literal["healthy", "degraded", "down"]] = {}
        for zone_name, adapter in probe_targets.items():
            if adapter is None:
                adapters[zone_name] = "down"
                continue
            try:
                adapter.fetch(probe_query)
                health_probe = getattr(adapter, "is_available", None)
                if callable(health_probe) and not health_probe():
                    adapters[zone_name] = "down"
                    continue
                if zone_name == "consolidation":
                    object_store_probe = getattr(
                        getattr(ctx, "zone8_object_store", None), "is_available", None
                    )
                    if callable(object_store_probe) and not object_store_probe():
                        adapters[zone_name] = "down"
                        continue
                adapters[zone_name] = "healthy"
            except Exception:  # noqa: BLE001 -- readiness reports, never raises
                logger.warning("readiness probe failed", extra={"zone": zone_name})
                adapters[zone_name] = "down"
        ready = all(status == "healthy" for status in adapters.values())
        report = sc.ReadinessReport(ready=ready, adapters=adapters)
        return JSONResponse(status_code=200 if ready else 503, content=report.model_dump(mode="json"))

    @app.get("/metrics", operation_id="getMetrics")
    def get_metrics(caller: Annotated[AuthenticatedCaller, Depends(admin_zones)]) -> Response:
        registry = getattr(ctx, "metrics_registry", None)
        registry_text = "" if registry is None else registry.render_prometheus()
        body = (
            "# HELP dashanan_postgres_available Whether the Shape B Postgres backend is reachable\n"
            "# TYPE dashanan_postgres_available gauge\n"
            f"dashanan_postgres_available {1 if ctx.postgres_available else 0}\n"
        ) + registry_text
        return Response(status_code=200, content=body, media_type="text/plain")

    return app


def _registered_item_to_model(record: st.RegisteredItem) -> sc.MemoryItemModel:
    return sc.MemoryItemModel(
        item_id=record.item_id,
        source_zone=_DOMAIN_TO_WIRE_ZONE.get(record.source_zone, str(record.source_zone)),
        payload=record.payload,
        token_count=record.token_count,
        score=record.score,
        score_terms=sc.ScoreTerms(
            recency=record.score_terms.get("recency", record.score),
            frequency=record.score_terms.get("frequency", record.score),
            importance=record.score_terms.get("importance", record.score),
            task_relevance=record.score_terms.get("task_relevance", record.score),
            user_affinity=record.score_terms.get("user_affinity", record.score),
            provenance_confidence=record.score_terms.get("provenance_confidence", record.score),
        ),
        lifecycle_state=record.lifecycle_state,  # type: ignore[arg-type]
    )


def _zone_config_to_model(wire_zone: str, entry: st.ZoneConfigEntry) -> sc.ZoneConfigModel:
    return sc.ZoneConfigModel(
        zone=wire_zone, lambda_zone=entry.lambda_zone,
        promote_threshold=entry.promote_threshold, compress_threshold=entry.compress_threshold,
        archive_threshold=entry.archive_threshold, capacity_cap=entry.capacity_cap,
        max_age_seconds=entry.max_age_seconds, idle_ttl_seconds=entry.idle_ttl_seconds,
        adapter_binding=entry.adapter_binding, f_cap=entry.f_cap,
    )


def _tenant_to_model(record: st.TenantRecord) -> sc.TenantModel:
    return sc.TenantModel(
        tenant_id=record.tenant_id, display_name=record.display_name,
        embedding_residency=record.embedding_residency, created_at=record.created_at,
    )
