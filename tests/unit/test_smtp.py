"""SmtpMailer error mapping, with smtplib replaced by a fake (no network)."""

from __future__ import annotations

import smtplib
import socket
from email.message import EmailMessage
from typing import Any

import pytest

from kamome.adapters import smtp as smtp_module
from kamome.adapters.smtp import SmtpConfig, SmtpError, SmtpMailer

CONFIG = SmtpConfig(
    host="smtp.example.org",
    port=587,
    security="starttls",
    username="me@example.org",
    password="secret-pw",
    from_address="",
)


class FakeSMTP:
    behaviour: str = "ok"
    size_limit: str = ""
    instances: list[FakeSMTP] = []  # noqa: RUF012

    def __init__(self, host: str, port: int, timeout: float = 0, **_: Any) -> None:
        if self.behaviour == "dns":
            raise socket.gaierror("nope")
        if self.behaviour == "refused":
            raise ConnectionRefusedError
        self.esmtp_features = {"size": self.size_limit} if self.size_limit else {}
        self.logged_in: tuple[str, str] | None = None
        self.sent: list[EmailMessage] = []
        self.started_tls = False
        FakeSMTP.instances.append(self)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, context: Any = None) -> None:
        self.started_tls = True

    def login(self, user: str, password: str) -> None:
        if self.behaviour == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        if self.behaviour == "hangup":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        if self.behaviour == "no_auth":
            raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")
        self.logged_in = (user, password)

    def send_message(self, message: EmailMessage) -> None:
        if self.behaviour == "too_large":
            raise smtplib.SMTPDataError(552, b"too big")
        if self.behaviour == "recipient":
            raise smtplib.SMTPRecipientsRefused({})
        if self.behaviour == "auth_required":
            raise smtplib.SMTPSenderRefused(530, b"5.7.0 Authentication Required", "x")
        self.sent.append(message)


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.behaviour = "ok"
    FakeSMTP.size_limit = ""
    FakeSMTP.instances = []
    monkeypatch.setattr(smtp_module.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtp_module.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def message(size: int = 10) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "me@example.org", "r@kindle.com", "t"
    msg.set_content("x" * size)
    return msg


async def test_sends_with_starttls_and_login() -> None:
    await SmtpMailer(CONFIG).send(message())
    instance = FakeSMTP.instances[0]
    assert instance.started_tls
    assert instance.logged_in == ("me@example.org", "secret-pw")
    assert len(instance.sent) == 1


@pytest.mark.parametrize(
    ("behaviour", "code"),
    [
        ("auth", "smtp.auth_failed"),
        ("dns", "smtp.host_not_found"),
        ("refused", "smtp.connection_refused"),
        ("too_large", "smtp.too_large"),
        ("recipient", "smtp.recipient_refused"),
        ("hangup", "smtp.login_rejected"),
        ("no_auth", "smtp.auth_unsupported"),
    ],
)
async def test_error_mapping(behaviour: str, code: str) -> None:
    FakeSMTP.behaviour = behaviour
    with pytest.raises(SmtpError) as info:
        await SmtpMailer(CONFIG).send(message())
    assert info.value.code == code


async def test_advertised_size_is_checked_before_sending() -> None:
    FakeSMTP.size_limit = "100"
    with pytest.raises(SmtpError) as info:
        await SmtpMailer(CONFIG).send(message(size=500))
    assert info.value.code == "smtp.too_large"
    assert FakeSMTP.instances[0].sent == []


def test_password_not_in_repr() -> None:
    assert "secret-pw" not in repr(CONFIG)
    assert CONFIG.sender == "me@example.org"


async def test_missing_login_is_explained() -> None:
    FakeSMTP.behaviour = "auth_required"
    anonymous = SmtpConfig(
        host="smtp.example.org",
        port=587,
        security="starttls",
        username="",
        password="",
        from_address="me@example.org",
    )
    with pytest.raises(SmtpError) as info:
        await SmtpMailer(anonymous).send(message())
    assert info.value.code == "smtp.auth_required"
    assert info.value.detail == "SMTPSenderRefused 530"
