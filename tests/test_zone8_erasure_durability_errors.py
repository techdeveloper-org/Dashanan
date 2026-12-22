"""SqlErasureMarkerStore error-wrapping branches (Zone-8 erasure durability, Shape B).

The SQL marker store wraps every driver failure in `Zone8ErasureDurabilityError` so a
Postgres outage surfaces as a typed durability error rather than a raw driver exception.
A connection whose cursor raises drives those branches deterministically.
"""

from __future__ import annotations

import datetime as dt

import pytest

from dashanan.application.zone8_erasure_durability import (
    ErasureMarker,
    ErasureMarkerStatus,
    SqlErasureMarkerStore,
    Zone8ErasureDurabilityError,
)


class _BrokenCursor:
    def execute(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("cursor exploded")

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[object]:
        return []


class _BrokenConnection:
    def cursor(self) -> _BrokenCursor:
        return _BrokenCursor()

    def commit(self) -> None:
        raise RuntimeError("commit exploded")


class _EmptyConnection:
    """A connection whose queries succeed but return no rows."""

    class _Cursor:
        def execute(self, *_args: object, **_kwargs: object) -> None:
            return None

        def fetchone(self) -> None:
            return None

        def fetchall(self) -> list[object]:
            return []

    def cursor(self) -> _EmptyConnection._Cursor:
        return _EmptyConnection._Cursor()

    def commit(self) -> None:
        return None


def _marker() -> ErasureMarker:
    return ErasureMarker(
        marker_id="marker-1",
        tenant_id="tenant-a",
        subject_id="subject-1",
        item_ids=("item-1",),
        status=ErasureMarkerStatus.PENDING,
        created_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        retry_count=0,
    )


def test_append_wraps_a_driver_failure_in_a_durability_error() -> None:
    """A failing append raises Zone8ErasureDurabilityError naming the marker id."""
    store = SqlErasureMarkerStore(_BrokenConnection())  # type: ignore[arg-type]
    with pytest.raises(Zone8ErasureDurabilityError, match="append failed"):
        store.append(_marker())


def test_get_wraps_a_driver_failure_in_a_durability_error() -> None:
    """A failing get raises Zone8ErasureDurabilityError naming the marker id."""
    store = SqlErasureMarkerStore(_BrokenConnection())  # type: ignore[arg-type]
    with pytest.raises(Zone8ErasureDurabilityError, match="get failed"):
        store.get("marker-1")


def test_list_unfinalized_wraps_a_driver_failure_in_a_durability_error() -> None:
    """A failing list raises Zone8ErasureDurabilityError."""
    store = SqlErasureMarkerStore(_BrokenConnection())  # type: ignore[arg-type]
    with pytest.raises(Zone8ErasureDurabilityError, match="list_unfinalized failed"):
        store.list_unfinalized()


def test_empty_results_are_not_errors() -> None:
    """No rows -> get None and an empty list_unfinalized tuple."""
    store = SqlErasureMarkerStore(_EmptyConnection())  # type: ignore[arg-type]
    assert store.get("marker-1") is None
    assert store.list_unfinalized() == ()
