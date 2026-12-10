"""Pure checks on SMTP settings, run before saving and before a test send.

They catch the usual Gmail mistakes early, with a message that says what to
fix, instead of letting the server close the connection with no explanation.
"""

from __future__ import annotations

import re

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GMAIL_HOSTS = frozenset({"smtp.gmail.com", "smtp.googlemail.com"})


def is_email(value: str) -> bool:
    return bool(EMAIL.fullmatch(value.strip()))


def is_gmail(host: str) -> bool:
    return host.strip().lower() in GMAIL_HOSTS


def clean_password(host: str, password: str) -> str:
    """Google shows app passwords as 'abcd efgh ijkl mnop': drop the spaces."""
    if is_gmail(host):
        return "".join(password.split())
    return password


def identity_errors(
    *, host: str, username: str, from_address: str, has_password: bool
) -> dict[str, str]:
    """Field name -> error code for the sender identity (username/password/from)."""
    errors: dict[str, str] = {}
    if is_gmail(host):
        if not is_email(username):
            errors["smtp_username"] = "smtp.gmail_username"
        if not has_password:
            errors["smtp_password"] = "smtp.gmail_password"  # noqa: S105 - error code, not a secret
    elif not from_address and username and not is_email(username):
        errors["smtp_from_address"] = "smtp.from_required"
    if from_address and not is_email(from_address):
        errors["smtp_from_address"] = "smtp.invalid_email"
    return errors
