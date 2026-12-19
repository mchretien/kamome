"""Typed functional settings: database-backed, overridable by the environment.

Resolution order for every key: environment variable > database > default.
A key set in the environment (``KAMOME_<KEY>``, e.g. ``KAMOME_SMTP_HOST``)
is shown as "managed by the environment" in the UI and cannot be edited there.

Secret keys are encrypted at rest (Fernet) and never sent back to the browser.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.crypto import InvalidToken, SecretBox
from kamome.db.models import Setting, utcnow
from kamome.domain import kindle, readers
from kamome.logging_setup import get_logger

log = get_logger(__name__)

Kind = type[str] | type[int] | type[bool]
Source = Literal["env", "db", "default"]


@dataclass(frozen=True, slots=True)
class SettingDef:
    key: str
    kind: Kind
    default: Any
    secret: bool = False

    @property
    def env_var(self) -> str:
        return "KAMOME_" + self.key.upper().replace(".", "_")


DEFINITIONS: dict[str, SettingDef] = {
    d.key: d
    for d in (
        SettingDef("reader.kind", str, readers.DEFAULT_READER),  # kindle | kobo
        SettingDef("kindle.email", str, ""),
        SettingDef("kindle.profile", str, kindle.DEFAULT_PROFILE),
        SettingDef("kobo.profile", str, readers.DEFAULT_KOBO_PROFILE),
        SettingDef("dropbox.app_key", str, ""),
        SettingDef("dropbox.refresh_token", str, "", secret=True),
        SettingDef("dropbox.pkce_verifier", str, "", secret=True),  # between the two steps
        SettingDef("dropbox.account", str, ""),  # display name, shown once connected
        SettingDef("smtp.host", str, ""),
        SettingDef("smtp.port", int, 587),
        SettingDef("smtp.security", str, "starttls"),  # starttls | ssl | none
        SettingDef("smtp.username", str, ""),
        SettingDef("smtp.password", str, "", secret=True),
        SettingDef("smtp.from_address", str, ""),
        SettingDef("mail.max_attachment_mb", int, kindle.DEFAULT_MAX_ATTACHMENT_MB),
        SettingDef("owner.email", str, ""),
        SettingDef("sources.repo_url", str, ""),
        SettingDef("sources.flaresolverr_enabled", bool, False),
        SettingDef("mangadex.cache_hours", int, 24),
        SettingDef("downloads.timeout_minutes", int, 30),
        # A book nobody downloaded is deleted after this many hours.
        SettingDef("library.keep_hours", int, 6),
        SettingDef("subscriptions.interval_minutes", int, 60),
        SettingDef("notify.kindle_sent", bool, True),
        SettingDef("chapters.preferred_lang", str, ""),  # "" = every language
        SettingDef("onboarding.completed", bool, False),
    )
}

SMTP_SECURITY = ("starttls", "ssl", "none")


class SettingsError(Exception):
    def __init__(self, code: str, key: str = "") -> None:
        super().__init__(f"{code}: {key}")
        self.code = code
        self.key = key


@dataclass(frozen=True, slots=True)
class Resolved:
    key: str
    value: Any
    source: Source
    secret: bool

    @property
    def managed_by_env(self) -> bool:
        return self.source == "env"

    @property
    def is_set(self) -> bool:
        return self.value not in ("", None)

    @property
    def display(self) -> Any:
        """Value safe to render in a page: secrets are never echoed."""
        return "" if self.secret else self.value


def _coerce(definition: SettingDef, raw: Any) -> Any:
    kind = definition.kind
    if kind is bool:
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    if kind is int:
        try:
            return int(str(raw).strip())
        except ValueError as exc:
            raise SettingsError("settings.invalid_number", definition.key) from exc
    return str(raw).strip()


class SettingsService:
    def __init__(self, secrets: SecretBox, environ: Mapping[str, str] | None = None) -> None:
        self._secrets = secrets
        self._environ = os.environ if environ is None else environ

    def _definition(self, key: str) -> SettingDef:
        try:
            return DEFINITIONS[key]
        except KeyError as exc:
            raise SettingsError("settings.unknown_key", key) from exc

    async def all(self, db: AsyncSession) -> dict[str, Resolved]:
        rows = {row.key: row for row in (await db.scalars(select(Setting))).all()}
        return {
            key: self._resolve(definition, rows.get(key)) for key, definition in DEFINITIONS.items()
        }

    async def get(self, db: AsyncSession, key: str) -> Any:
        definition = self._definition(key)
        return self._resolve(definition, await db.get(Setting, key)).value

    def _resolve(self, definition: SettingDef, row: Setting | None) -> Resolved:
        env_value = self._environ.get(definition.env_var)
        if env_value is not None and env_value != "":
            return Resolved(
                definition.key, _coerce(definition, env_value), "env", definition.secret
            )
        if row is not None:
            if definition.secret:
                try:
                    value: Any = self._secrets.decrypt(row.value)
                except InvalidToken:
                    # Key file replaced: the secret is unrecoverable, ask again.
                    log.warning("settings.secret_undecryptable", key=definition.key)
                    return Resolved(definition.key, "", "default", True)
            else:
                value = json.loads(row.value)
            return Resolved(definition.key, _coerce(definition, value), "db", definition.secret)
        return Resolved(definition.key, definition.default, "default", definition.secret)

    async def set_many(self, db: AsyncSession, values: Mapping[str, Any]) -> None:
        """Persist several keys atomically. Empty secrets mean "keep the current one"."""
        for key, raw in values.items():
            definition = self._definition(key)
            if self._environ.get(definition.env_var):
                raise SettingsError("settings.managed_by_env", key)
            value = _coerce(definition, raw)
            if definition.secret and value == "":
                continue
            stored = self._secrets.encrypt(value) if definition.secret else json.dumps(value)
            row = await db.get(Setting, key)
            if row is None:
                db.add(
                    Setting(key=key, value=stored, is_secret=definition.secret, updated_at=utcnow())
                )
            else:
                row.value = stored
                row.is_secret = definition.secret
                row.updated_at = utcnow()
        await db.commit()

    async def clear(self, db: AsyncSession, key: str) -> None:
        self._definition(key)
        row = await db.get(Setting, key)
        if row is not None:
            await db.delete(row)
            await db.commit()
