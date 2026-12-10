"""One-time setup codes: generation and input normalisation (pure)."""

from __future__ import annotations

import secrets

# No 0/O, 1/I/L, 5/S, 8/B: easy to read from logs and type on a phone.
ALPHABET = "ACDEFGHJKMNPQRTUVWXY2346789"
GROUPS = 2
GROUP_SIZE = 4
LENGTH = GROUPS * GROUP_SIZE  # 27**8 ~ 2.8e11 combinations (~38 bits), rate-limited


def generate() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    return format_code(raw)


def format_code(raw: str) -> str:
    return "-".join(raw[i : i + GROUP_SIZE] for i in range(0, len(raw), GROUP_SIZE))


def normalize(user_input: str) -> str:
    """Uppercase, drop separators/whitespace. Returns '' when malformed."""
    cleaned = "".join(ch for ch in user_input.upper() if ch.isalnum())
    if len(cleaned) != LENGTH or any(ch not in ALPHABET for ch in cleaned):
        return ""
    return cleaned
