from __future__ import annotations

from kamome.domain.smtp_rules import clean_password, identity_errors


def test_gmail_app_password_spaces_are_dropped() -> None:
    assert clean_password("smtp.gmail.com", " abcd efgh ijkl mnop ") == "abcdefghijklmnop"
    assert clean_password("SMTP.Gmail.com", "ab cd") == "abcd"
    assert clean_password("smtp.example.org", "pass word") == "pass word"


def test_gmail_needs_full_address_and_password() -> None:
    errors = identity_errors(
        host="smtp.gmail.com", username="Kamome", from_address="", has_password=False
    )
    assert errors == {
        "smtp_username": "smtp.gmail_username",
        "smtp_password": "smtp.gmail_password",
    }
    assert (
        identity_errors(
            host="smtp.gmail.com", username="me@gmail.com", from_address="", has_password=True
        )
        == {}
    )


def test_other_provider_needs_a_sender_address() -> None:
    assert identity_errors(
        host="smtp.example.org", username="login42", from_address="", has_password=True
    ) == {"smtp_from_address": "smtp.from_required"}
    assert (
        identity_errors(
            host="smtp.example.org",
            username="login42",
            from_address="me@example.org",
            has_password=True,
        )
        == {}
    )
    assert identity_errors(
        host="smtp.example.org", username="", from_address="nope", has_password=False
    ) == {"smtp_from_address": "smtp.invalid_email"}
