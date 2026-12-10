"""Building and sending Send-to-Kindle e-mails from the stored settings."""

from __future__ import annotations

from collections.abc import Callable
from email.message import EmailMessage

from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.smtp import SmtpConfig, SmtpMailer
from kamome.domain.smtp_rules import clean_password
from kamome.services.mail import Mailer, MailResolver, OwnerMail
from kamome.services.settings import SettingsService

EPUB_MIME = ("application", "epub+zip")

MailerFactory = Callable[[SmtpConfig], Mailer]


def kindle_message(
    *, sender: str, to: str, filename: str, data: bytes, subject: str
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to
    message.set_content("Sent by kamome.")
    message.add_attachment(data, maintype=EPUB_MIME[0], subtype=EPUB_MIME[1], filename=filename)
    return message


async def smtp_config(prefs: SettingsService, db: AsyncSession) -> SmtpConfig | None:
    values = await prefs.all(db)
    host = values["smtp.host"].value
    if not host:
        return None
    return SmtpConfig(
        host=host,
        port=values["smtp.port"].value,
        security=values["smtp.security"].value,
        username=values["smtp.username"].value,
        password=clean_password(host, values["smtp.password"].value),
        from_address=values["smtp.from_address"].value,
    )


def make_mail_resolver(prefs: SettingsService, factory: MailerFactory = SmtpMailer) -> MailResolver:
    """Owner mail is available once SMTP and the owner's address are configured."""

    async def resolve(db: AsyncSession) -> OwnerMail | None:
        config = await smtp_config(prefs, db)
        owner = await prefs.get(db, "owner.email")
        if config is None or not owner or not config.sender:
            return None
        return OwnerMail(mailer=factory(config), sender=config.sender, owner_address=owner)

    return resolve
