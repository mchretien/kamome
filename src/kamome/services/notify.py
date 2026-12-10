"""Owner notifications. V1 sends e-mail; the ``Notifier`` protocol is the seam
for other channels later (e.g. Apprise)."""

from __future__ import annotations

from email.message import EmailMessage
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.smtp import SmtpError
from kamome.logging_setup import get_logger
from kamome.services.kindle_mail import MailerFactory, smtp_config
from kamome.services.settings import SettingsService

log = get_logger(__name__)


class Notifier(Protocol):
    async def notify(self, title: str, body: str) -> bool:
        """Tell the owner something; returns False if it could not be sent."""
        ...


class EmailNotifier:
    """E-mails the owner through the configured SMTP server: to the owner's
    address (setup wizard, e-mail step) or, if none, to the sending address."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        prefs: SettingsService,
        mailer_factory: MailerFactory,
    ) -> None:
        self.sessions = sessions
        self.prefs = prefs
        self.mailer_factory = mailer_factory

    async def notify(self, title: str, body: str) -> bool:
        async with self.sessions() as db:
            config = await smtp_config(self.prefs, db)
            owner = str(await self.prefs.get(db, "owner.email"))
        if config is None or not config.sender:
            log.info("notify.unavailable")
            return False
        message = EmailMessage()
        message["Subject"] = title
        message["From"] = config.sender
        message["To"] = owner or config.sender
        message.set_content(body)
        try:
            await self.mailer_factory(config).send(message)
        except SmtpError as exc:
            log.warning("notify.failed", error=exc.code)
            return False
        log.info("notify.sent")
        return True
