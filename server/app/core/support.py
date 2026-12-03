"""Support references: a short, non-sensitive code a customer can quote to support (`HG-8F2KQ7`).

A reference names *an event*, never a person: it is derived from (or logged next to) the internal id of the thing
that failed — a verification challenge, an unhandled request — and staff find the full technical record (provider,
provider code, masked destination, timestamps) by searching operations events and logs for it. It never encodes a
phone number, an e-mail address, a secret or a stack trace.
"""
from __future__ import annotations

import hashlib
import secrets

# Crockford-style alphabet without 0/O/1/I/L/U: readable over the phone and in a screenshot.
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode(raw: bytes, length: int = 6) -> str:
    n = int.from_bytes(raw, "big")
    out = []
    for _ in range(length):
        n, r = divmod(n, len(_ALPHABET))
        out.append(_ALPHABET[r])
    return "HG-" + "".join(out)


def reference_for(internal_id: object) -> str:
    """Stable reference for a known internal id (the same challenge always gives the same code)."""
    return _encode(hashlib.sha256(f"support:{internal_id}".encode()).digest()[:8])


def new_reference() -> str:
    """Fresh reference for an event that has no row of its own (an unhandled server error)."""
    return _encode(secrets.token_bytes(8))
