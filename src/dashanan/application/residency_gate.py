"""DPDP residency gate for outbound embedding calls (fail-closed).

Any embedding provider whose endpoint is not verified loopback sends text off
this machine. A tenant whose policy is ``in-region`` (or whose residency is
unknown, e.g. the tenant was never registered) must never reach such a
provider. The gate therefore allows only:

* a provider that declares ``is_local is True`` (loopback endpoint, nothing
  leaves the machine), or
* a tenant whose recorded ``embedding_residency`` is ``global``.

Everything else -- including a provider object that lacks the ``is_local``
attribute -- is denied (fail-closed).
"""

from __future__ import annotations


def embedding_allowed(*, provider: object, embedding_residency: str | None) -> bool:
    """Decide whether an outbound embedding call is allowed for this tenant.

    Args:
        provider: The bound embedding provider; its ``is_local`` attribute
            must be literally ``True`` to count as local.
        embedding_residency: The tenant's recorded retention/residency policy
            (``"in-region"`` or ``"global"``), or None when the tenant is not
            registered.

    Returns:
        bool: True when the call may proceed.
    """
    if getattr(provider, "is_local", False) is True:
        return True
    return (embedding_residency or "").strip().lower() == "global"
