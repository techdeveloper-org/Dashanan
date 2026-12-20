# Shape A lifecycle workers

In Shape A (embedded, no broker) the automatic lifecycle work runs in one
daemon thread: `dashanan.application.lifecycle_worker.LifecycleWorker`.

## Jobs

| Job | What it does |
|:--|:--|
| `evict_expired_working` | Sweeps idle-TTL expiry for every `(tenant, session)` known to `WorkingMemoryLRURepository` |
| `episodic_rotation_sweep` | Score-driven ACTIVE -> COMPRESSED transition (`MemoryScoreEngine`, threshold 0.35, half-life 172800 s, f_cap 100) |
| `episodic_backstop` | OAQ-4 forced archive: episodes beyond `capacity_per_tenant` (oldest first) and/or older than `max_age_seconds` move to `EpisodeState.ARCHIVED` and are removed from the Zone 6 index; idempotent |

## Configuration (environment)

| Variable | Meaning |
|:--|:--|
| `DASHANAN_LIFECYCLE_INTERVAL` | Seconds between sweeps; unset/`0` disables the worker (default off) |
| `DASHANAN_LIFECYCLE_EPISODIC_CAPACITY` | Episodic capacity cap per tenant (default 100000) |
| `DASHANAN_LIFECYCLE_EPISODIC_MAX_AGE` | Optional episodic max age in seconds before forced archival |

When enabled, `create_app` attaches a FastAPI lifespan that starts and stops the
worker (`app.state.lifecycle_worker`); a failing job is isolated and logged, the
other jobs still run, and `worker.status()` exposes the last outcomes.

## Programmatic use

```python
from dashanan.application.shape_a_lifecycle import build_shape_a_lifecycle_worker

worker = build_shape_a_lifecycle_worker(ctx, interval_seconds=30.0, max_age_seconds=86400)
worker.run_once()   # deterministic single sweep, returns JobOutcome list
```

## Scope note

This is the Shape A backstop, not the score-driven rotation sweep: it
guarantees liveness (capacity/max-age archival) but does not yet compute
MemoryScore thresholds or run the `RotationEngine`/`ArchiveEngine` template
methods, which need SQL transition ports and the timer wheel.

## Related Phase 5 knobs

- `DASHANAN_MAX_BODY_BYTES` - HTTP request body cap (default 1048576); over-limit answers 413.
- `DASHANAN_DISABLE_NUMPY=1` - force the pure-Python cosine path in `InMemoryVectorIndex`.
