"""In-memory subject_id -> item_id index for Shape A DPDP erasure resolution."""

from __future__ import annotations


class InMemorySubjectToItemIndex:
    """Maps (tenant_id, subject_id) to the item ids written for that subject."""

    def __init__(self) -> None:
        """Create an empty index."""
        self._items: dict[tuple[str, str], list[str]] = {}

    @staticmethod
    def _require(value: str, name: str) -> None:
        if not value.strip():
            raise ValueError(f"{name} must not be blank")

    def add(self, tenant_id: str, subject_id: str, item_id: str) -> None:
        """Record that ``item_id`` belongs to ``subject_id`` (idempotent)."""
        self._require(tenant_id, "tenant_id")
        self._require(subject_id, "subject_id")
        self._require(item_id, "item_id")
        bucket = self._items.setdefault((tenant_id, subject_id), [])
        if item_id not in bucket:
            bucket.append(item_id)

    def items_for_subject(self, tenant_id: str, subject_id: str) -> tuple[str, ...]:
        """Return every item id recorded for one subject."""
        self._require(tenant_id, "tenant_id")
        self._require(subject_id, "subject_id")
        return tuple(self._items.get((tenant_id, subject_id), ()))

    def remove(self, tenant_id: str, subject_id: str) -> bool:
        """Drop the subject's mapping, returning True when one existed."""
        self._require(tenant_id, "tenant_id")
        self._require(subject_id, "subject_id")
        return self._items.pop((tenant_id, subject_id), None) is not None
