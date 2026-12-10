"""Infrastructure settings, read from the environment only.

Functional configuration (Kindle address, SMTP, sources, KCC profile...) lives in
the database and is edited from the UI; see ``kamome.services.settings``.
Only what is needed to *start* the stack is read here.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from functools import cached_property
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogFormat = Literal["json", "console"]

# Private ranges: the app is only ever reached through Docker networking
# (Caddy, an existing reverse proxy, or the 127.0.0.1 port mapping).
DEFAULT_FORWARDED_ALLOW_IPS = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

# The project was first published as "mangaflow": existing installs keep working.
LEGACY_ENV_PREFIX = "MANGAFLOW_"
LEGACY_DB_NAME = "mangaflow.db"


def adopt_legacy_env(environ: MutableMapping[str, str]) -> None:
    """Copy ``MANGAFLOW_*`` variables to ``KAMOME_*`` when the new name is unset."""
    for key in [k for k in environ if k.startswith(LEGACY_ENV_PREFIX)]:
        environ.setdefault("KAMOME_" + key.removeprefix(LEGACY_ENV_PREFIX), environ[key])


def adopt_legacy_db(data_dir: Path) -> str:
    """Rename ``mangaflow.db`` (and its WAL files) to ``kamome.db`` once.

    Until then the old name only won while no ``kamome.db`` existed, so any
    stray empty ``kamome.db`` hid every setting and passkey. Returns
    "renamed", "none" (nothing to do) or "both" (two databases: neither is
    touched and ``kamome.db`` is used, the caller should warn).
    """
    current, legacy = data_dir / "kamome.db", data_dir / LEGACY_DB_NAME
    if not legacy.exists():
        return "none"
    if current.exists():
        return "both"
    for suffix in ("-wal", "-shm"):
        side = legacy.with_name(legacy.name + suffix)
        if side.exists():
            side.replace(current.with_name(current.name + suffix))
    legacy.replace(current)
    return "renamed"


class InfraSettings(BaseSettings):
    """Environment-driven settings. Every field has a sane default."""

    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    tz: str = Field(default="Etc/UTC", validation_alias="TZ")
    app_port: int = Field(default=8080, validation_alias="APP_PORT")
    domain: str | None = Field(default=None, validation_alias="DOMAIN")
    acme_email: str | None = Field(default=None, validation_alias="ACME_EMAIL")
    public_url_override: str | None = Field(default=None, validation_alias="PUBLIC_URL")

    data_dir: Path = Field(default=Path("/data"), validation_alias="KAMOME_DATA_DIR")
    suwayomi_url: str = Field(
        default="http://suwayomi:4567", validation_alias="KAMOME_SUWAYOMI_URL"
    )
    flaresolverr_url: str = Field(
        default="http://flaresolverr:8191", validation_alias="KAMOME_FLARESOLVERR_URL"
    )
    suwayomi_downloads_dir: Path = Field(
        default=Path("/suwayomi-downloads"), validation_alias="KAMOME_SUWAYOMI_DOWNLOADS"
    )
    kcc_command: str = Field(default="/opt/kcc/bin/kcc-c2e", validation_alias="KAMOME_KCC")
    # KCC image processes; each needs a few hundred MB on large scans.
    ebook_convert_command: str = Field(
        default="ebook-convert", validation_alias="KAMOME_EBOOK_CONVERT"
    )
    kcc_workers: int = Field(default=3, ge=1, le=16, validation_alias="KAMOME_KCC_WORKERS")
    listen_host: str = Field(default="0.0.0.0", validation_alias="KAMOME_HOST")  # noqa: S104
    listen_port: int = Field(default=8080, validation_alias="KAMOME_PORT")
    forwarded_allow_ips: str = Field(
        default=DEFAULT_FORWARDED_ALLOW_IPS, validation_alias="KAMOME_FORWARDED_ALLOW_IPS"
    )
    log_format: LogFormat = Field(default="json", validation_alias="KAMOME_LOG_FORMAT")
    log_level: str = Field(default="INFO", validation_alias="KAMOME_LOG_LEVEL")

    @field_validator("domain", "acme_email", "public_url_override", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("public_url_override")
    @classmethod
    def _check_public_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            msg = "PUBLIC_URL must be an absolute http(s) URL, e.g. https://manga.example.org"
            raise ValueError(msg)
        return value.rstrip("/")

    @cached_property
    def public_url(self) -> str:
        """Canonical external URL of the instance (no trailing slash)."""
        if self.public_url_override:
            return self.public_url_override
        if self.domain:
            return f"https://{self.domain}"
        return f"http://localhost:{self.app_port}"

    @property
    def rp_id(self) -> str:
        """WebAuthn Relying Party ID: the host name of the public URL."""
        host = urlsplit(self.public_url).hostname
        if host is None:  # pragma: no cover - prevented by validation
            msg = f"public URL has no host: {self.public_url}"
            raise ValueError(msg)
        return host

    @property
    def origin(self) -> str:
        """Expected WebAuthn origin (scheme://host[:port])."""
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def is_https(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def db_path(self) -> Path:
        current, legacy = self.data_dir / "kamome.db", self.data_dir / LEGACY_DB_NAME
        return legacy if legacy.exists() and not current.exists() else current

    @property
    def secret_key_path(self) -> Path:
        return self.data_dir / "secret.key"

    @property
    def library_dir(self) -> Path:
        return self.data_dir / "library"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"
