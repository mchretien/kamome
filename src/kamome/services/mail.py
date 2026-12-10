"""Outgoing mail abstraction.

The concrete SMTP adapter is wired in by the settings service once SMTP is
configured. Until then, ``MailResolver`` returns ``None`` and every feature that
needs e-mail (magic links, notifications) is shown as unavailable.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession


class Mailer(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


@dataclass(frozen=True, slots=True)
class OwnerMail:
    """A ready-to-use mailer plus the owner's own address."""

    mailer: Mailer
    sender: str
    owner_address: str


MailResolver = Callable[[AsyncSession], Awaitable[OwnerMail | None]]


async def no_mail(_session: AsyncSession) -> OwnerMail | None:
    return None
