"""Shape A offline DPDP subject erasure cascade (AC-013, HLD Section 7.4).

One `request_erasure` call removes every locally stored copy of a subject's
data across all eight zones of the embedded engine:

- subject->item index entries and manifest rows whose `subject_id` matches;
- semantic edges (`subject_ref`) and general facts (`subject_scope`);
- entity attributes via `EntityMemoryRepository.erase_entity`;
- working, episodic, procedural rows and Zone 6 index entries by item id;
- Zone 8 manifest rows plus their now-unreferenced content-addressed blobs,
  the subject's archive key (`destroy_key`, crypto-shredding) and the Zone 8
  subject index;
- the provenance chain itself is intentionally left intact and verifiable
  (it stores hashes/metadata, not the erased payload text).

A job record tracks ACCEPTED -> COMPLETED (or FAILED on error) in the same
in-memory job store the route already exposes.
"""

from __future__ import annotations

import uuid
from typing import Any

from dashanan.application.subject_erasure_cascade import (
    SubjectErasureJob,
    SubjectErasureJobStatus,
)
from dashanan.application.unified_subject_erasure_orchestrator import (
    UnifiedSubjectErasureOrchestratorError,
)
from dashanan.domain.subject_erasure import (
    ErasureCascadeAccepted,
    SubjectErasureRequest,
)


class ShapeASubjectErasureService:
    """Offline equivalent of `UnifiedSubjectErasureOrchestrator` for Shape A."""

    def __init__(
        self,
        *,
        working_repository: Any,
        episodic_repository: Any,
        semantic_repository: Any,
        procedural_repository: Any,
        entity_repository: Any,
        retrieval_index: Any,
        manifest_repository: Any,
        object_store: Any,
        key_store: Any,
        zone8_subject_index: Any,
        subject_index: Any,
        job_store: Any,
        clock: Any,
    ) -> None:
        """Bind the cascade to the Shape A stores (no I/O at construction)."""
        self._working = working_repository
        self._episodic = episodic_repository
        self._semantic = semantic_repository
        self._procedural = procedural_repository
        self._entity = entity_repository
        self._retrieval = retrieval_index
        self._manifest = manifest_repository
        self._object_store = object_store
        self._key_store = key_store
        self._zone8_subject_index = zone8_subject_index
        self._subject_index = subject_index
        self._job_store = job_store
        self._clock = clock

    def request_erasure(self, request: SubjectErasureRequest) -> ErasureCascadeAccepted:
        """Run the full offline cascade and return the accepted (202) outcome."""
        job_id = str(uuid.uuid4())
        accepted_at = self._clock.now()
        accepted = ErasureCascadeAccepted.for_request(
            request, job_id=job_id, accepted_at=accepted_at
        )
        self._job_store.save(
            SubjectErasureJob(
                job_id=job_id,
                tenant_id=request.tenant_id,
                subject_id=request.subject_id,
                status=SubjectErasureJobStatus.ACCEPTED,
            )
        )
        try:
            item_ids = self._erase(request.tenant_id, request.subject_id)
        except Exception as exc:
            self._job_store.save(
                SubjectErasureJob(
                    job_id=job_id,
                    tenant_id=request.tenant_id,
                    subject_id=request.subject_id,
                    status=SubjectErasureJobStatus.FAILED,
                )
            )
            raise UnifiedSubjectErasureOrchestratorError(
                f"shape A erasure failed for tenant={request.tenant_id!r} "
                f"subject={request.subject_id!r}: {exc}"
            ) from exc
        self._job_store.save(
            SubjectErasureJob(
                job_id=job_id,
                tenant_id=request.tenant_id,
                subject_id=request.subject_id,
                status=SubjectErasureJobStatus.COMPLETED,
                item_ids=item_ids,
            )
        )
        return accepted

    def get_job(self, job_id: str) -> SubjectErasureJob | None:
        """Resolve one cascade job's status."""
        job = self._job_store.get(job_id)
        return job if isinstance(job, SubjectErasureJob) else None

    def _erase(self, tenant_id: str, subject_id: str) -> tuple[str, ...]:
        """Erase every local record tied to the subject; return affected item ids."""
        affected: set[str] = set(self._subject_index.items_for_subject(tenant_id, subject_id))
        manifest_rows = list(self._manifest.list_by_tenant(tenant_id))
        subject_manifest_ids = {
            entry.item_id
            for entry in manifest_rows
            if getattr(entry, "subject_id", None) == subject_id
        }
        affected.update(subject_manifest_ids)
        affected.update(self._semantic.delete_edges_by_subject(tenant_id, subject_id))
        affected.update(self._semantic.delete_facts_by_subject_scope(tenant_id, subject_id))
        affected.update(self._entity.erase_entity(tenant_id, subject_id))
        for item_id in sorted(affected):
            self._working.delete_item(tenant_id, item_id)
            self._episodic.delete_by_episode_id(tenant_id, item_id)
            self._procedural.delete_by_task_signature_hash(tenant_id, item_id)
            self._retrieval.delete_item(tenant_id, item_id)
        rows_to_delete = {
            entry.item_id
            for entry in manifest_rows
            if entry.item_id in affected or entry.item_id in subject_manifest_ids
        }
        removed_rows = self._manifest.delete_by_item_ids(tenant_id, tuple(rows_to_delete))
        remaining_blobs = {
            entry.blob_id for entry in self._manifest.list_by_tenant(tenant_id)
        }
        for row in removed_rows:
            if row.blob_id not in remaining_blobs:
                self._object_store.delete(row.blob_id)
        self._key_store.destroy_key(tenant_id, subject_id)
        zone8_items = self._zone8_subject_index.remove_subject(tenant_id, subject_id)
        affected.update(zone8_items)
        affected.update(rows_to_delete)
        self._subject_index.remove(tenant_id, subject_id)
        return tuple(sorted(affected))
