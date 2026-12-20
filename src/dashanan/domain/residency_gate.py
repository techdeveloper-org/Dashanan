"""DPDP residency gate for outbound embedding calls (fail-closed).

Pure policy: a provider that declares ``is_local is True`` never leaves the
machine and is always allowed; every other provider (including one missing
the attribute) is allowed only for a tenant whose recorded residency is
``global``. Unknown or ``in-region`` residency is denied.
"""

from __future__ import annotations


def embedding_allowed(*, provider: object, embedding_residency: str | None) -> bool:
    """Decide whether an outbound embedding call is allowed for this tenant."""
    if getattr(provider, "is_local", False) is True:
        return True
    return (embedding_residency or "").strip().lower() == "global"
