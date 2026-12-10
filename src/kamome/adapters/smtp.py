"""SMTP delivery (stdlib smtplib, run in a worker thread).

Errors are mapped to stable codes so the UI can explain what to fix
(wrong app password, blocked port, message too large...).
"""

from __future__ import annotations

import asyncio
import smtplib
import socket
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

from kamome.logging_setup import get_logger

log = get_logger(__name__)
TIMEOUT_SECONDS = 60


class SmtpError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class SmtpConfig:
    host: str
    port: int
    security: str  # starttls | ssl | none
    username: str
    password: str
    from_address: str

    @property
    def sender(self) -> str:
        return self.from_address or self.username

    def __repr__(self) -> str:  # keep the password out of logs and tracebacks
        return f"SmtpConfig(host={self.host!r}, port={self.port}, security={self.security!r})"


class SmtpMailer:
    def __init__(self, config: SmtpConfig) -> None:
        self.config = config

    async def send(self, message: EmailMessage) -> None:
        await asyncio.to_thread(self._send_sync, message)

    def _send_sync(self, message: EmailMessage) -> None:
        cfg = self.config
        raw = message.as_bytes()
        stage = "connect"
        try:
            context = ssl.create_default_context()
            client: smtplib.SMTP
            if cfg.security == "ssl":
                client = smtplib.SMTP_SSL(
                    cfg.host, cfg.port, timeout=TIMEOUT_SECONDS, context=context
                )
            else:
                client = smtplib.SMTP(cfg.host, cfg.port, timeout=TIMEOUT_SECONDS)
            with client:
                if cfg.security == "starttls":
                    stage = "tls"
                    client.ehlo()
                    client.starttls(context=context)
                client.ehlo()
                limit = client.esmtp_features.get("size", "")
                if limit.isdigit() and int(limit) > 0 and len(raw) > int(limit):
                    raise SmtpError("smtp.too_large", f"{len(raw)} > {limit}")
                if cfg.username:
                    stage = "login"
                    client.login(cfg.username, cfg.password)
                stage = "send"
                client.send_message(message)
        except SmtpError:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            error = map_error(exc, stage)
            # Class name, SMTP code and stage only: server replies may echo the username.
            log.warning("smtp.failed", code=error.code, stage=stage, detail=error.detail)
            raise error from exc
        log.info("smtp.sent", host=cfg.host, bytes=len(raw))


def map_error(exc: BaseException, stage: str) -> SmtpError:  # noqa: PLR0911 - flat table
    """Translate an smtplib/socket failure into a code the UI can explain."""
    smtp_code = getattr(exc, "smtp_code", None)
    detail = f"{type(exc).__name__}" + (f" {smtp_code}" if smtp_code else "")
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return SmtpError("smtp.auth_failed", detail)
    if isinstance(exc, smtplib.SMTPServerDisconnected) and stage == "login":
        # Gmail hangs up when the username is not a full address.
        return SmtpError("smtp.login_rejected", detail)
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        code = "smtp.auth_unsupported" if stage == "login" else "smtp.tls_unsupported"
        return SmtpError(code, detail)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        if smtp_code == 530:
            return SmtpError("smtp.auth_required", detail)
        return SmtpError("smtp.too_large" if smtp_code == 552 else "smtp.sender_refused", detail)
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return SmtpError("smtp.recipient_refused", detail)
    if isinstance(exc, smtplib.SMTPDataError):
        return SmtpError("smtp.too_large" if smtp_code == 552 else "smtp.rejected", detail)
    if isinstance(exc, ssl.SSLError):
        return SmtpError("smtp.tls_failed", detail)
    if isinstance(exc, socket.gaierror):
        return SmtpError("smtp.host_not_found", detail)
    if isinstance(exc, TimeoutError):
        return SmtpError("smtp.timeout", detail)
    if isinstance(exc, (ConnectionRefusedError, smtplib.SMTPConnectError)):
        return SmtpError("smtp.connection_refused", detail)
    return SmtpError("smtp.failed", detail)
