"""Human-readable banner for the one-time setup code (printed to stdout).

The code is deliberately written straight to stdout rather than through the
structured logger, whose redaction would (rightly) mask it.
"""

from __future__ import annotations

import sys
from datetime import datetime


def print_setup_banner(code: str, expires_at: datetime, public_url: str) -> None:
    expires = expires_at.strftime("%H:%M UTC")
    lines = [
        "",
        "=" * 64,
        "  kamome - first-time setup / configuration initiale",
        "",
        f"  Open / Ouvrez : {public_url}/setup",
        f"  Setup code / Code de configuration :   {code}",
        f"  Valid until / Valable jusqu'a : {expires} (single use / usage unique)",
        "",
        "  Expired? Restart the app to get a new code:",
        "  Expire ? Redemarrez l'app pour un nouveau code :",
        "    docker compose restart app",
        "=" * 64,
        "",
    ]
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()
