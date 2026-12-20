"""Regulated structured identifier tokenization (SRS AC-019, ADR-017).

Before a write is persisted anywhere (journal, zones, Zone 6 index), values
that look like regulated identifiers from the configured set are replaced by
a deterministic token ``[REGULATED:<kind>:<hash12>]``; the rest of the text
is stored unredacted. Supported kinds:

- ``aadhaar``: 12 digits (optionally grouped 4-4-4 with spaces/hyphens) that
  pass the Verhoeff checksum.
- ``pan``: Indian PAN, ``ABCDE1234F``.
- ``card``: 13-19 digit payment card numbers passing the Luhn checksum.

The enabled set comes from ``DASHANAN_REGULATED_IDENTIFIERS`` (comma list of
kinds; default all three; ``none`` disables tokenization).
"""

from __future__ import annotations

import hashlib
import os
import re

ENV_REGULATED_IDENTIFIERS = "DASHANAN_REGULATED_IDENTIFIERS"
ENV_IDENTIFIER_TOKEN_SALT = "DASHANAN_IDENTIFIER_TOKEN_SALT"
DEFAULT_KINDS = ("aadhaar", "pan", "card")

_AADHAAR_RE = re.compile(r"(?<!\d)(\d{4}[ -]?\d{4}[ -]?\d{4})(?!\d)")
_PAN_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{5}\d{4}[A-Z])(?![A-Z0-9])")
_CARD_RE = re.compile(r"(?<!\d)(\d(?:[ -]?\d){12,18})(?!\d)")

_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_VERHOEFF_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_valid(digits: str) -> bool:
    """Return True when ``digits`` passes the Verhoeff checksum."""
    if not digits.isdigit() or not digits:
        return False
    checksum = 0
    for position, char in enumerate(reversed(digits)):
        checksum = _VERHOEFF_D[checksum][_VERHOEFF_P[position % 8][int(char)]]
    return checksum == 0


def luhn_valid(digits: str) -> bool:
    """Return True when ``digits`` passes the Luhn checksum."""
    if not digits.isdigit() or not digits:
        return False
    total = 0
    for position, char in enumerate(reversed(digits)):
        value = int(char)
        if position % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def enabled_kinds() -> tuple[str, ...]:
    """Return enabled identifier kinds from the environment."""
    raw = os.environ.get(ENV_REGULATED_IDENTIFIERS, "").strip()
    if not raw:
        return DEFAULT_KINDS
    if raw.lower() == "none":
        return ()
    kinds = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
    return tuple(kind for kind in kinds if kind in DEFAULT_KINDS)


def tokenize_regulated_identifiers(
    text: str, *, enabled: tuple[str, ...] | None = None, salt: str | None = None
) -> tuple[str, int]:
    """Replace regulated identifiers in ``text`` with deterministic tokens.

    Args:
        text: Text about to be persisted.
        enabled: Kinds to tokenize; defaults to :func:`enabled_kinds`.
        salt: Hash salt; defaults to ``DASHANAN_IDENTIFIER_TOKEN_SALT``.

    Returns:
        tuple[str, int]: The tokenized text and the number of identifier
        values replaced.
    """
    if not text:
        return text, 0
    active = enabled_kinds() if enabled is None else enabled
    if not active:
        return text, 0
    resolved_salt = (os.environ.get(ENV_IDENTIFIER_TOKEN_SALT, "") if salt is None else salt).encode()
    replaced = 0

    def _token(kind: str, raw: str) -> str:
        digest = hashlib.sha256(resolved_salt + raw.encode("utf-8")).hexdigest()[:12]
        return f"[REGULATED:{kind}:{digest}]"

    result = text
    if "aadhaar" in active:
        def _aadhaar(match: re.Match[str]) -> str:
            nonlocal replaced
            digits = re.sub(r"[ -]", "", match.group(1))
            if len(digits) == 12 and verhoeff_valid(digits) and digits[0] in "23456789":
                replaced += 1
                return _token("aadhaar", digits)
            return match.group(0)

        result = _AADHAAR_RE.sub(_aadhaar, result)
    if "pan" in active:
        def _pan(match: re.Match[str]) -> str:
            nonlocal replaced
            replaced += 1
            return _token("pan", match.group(1))

        result = _PAN_RE.sub(_pan, result)
    if "card" in active:
        def _card(match: re.Match[str]) -> str:
            nonlocal replaced
            digits = re.sub(r"[ -]", "", match.group(1))
            if 13 <= len(digits) <= 19 and luhn_valid(digits):
                replaced += 1
                return _token("card", digits)
            return match.group(0)

        result = _CARD_RE.sub(_card, result)
    return result, replaced
