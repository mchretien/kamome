"""Owner authentication: setup code, passkeys (WebAuthn), magic links, sessions.

V1 has exactly one owner per instance, so there is no user table: a passkey
*is* the owner's credential.
"""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidCBORData,
    InvalidJSONStructure,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from kamome.adapters.crypto import hash_token, new_token
from kamome.db.models import (
    AuthSession,
    MagicLink,
    Passkey,
    SetupCode,
    WebAuthnChallenge,
    utcnow,
)
from kamome.domain import setup_code
from kamome.services import settings_store

SETUP_CODE_TTL = timedelta(minutes=30)
SETUP_CODE_MAX_FAILURES = 10
SETUP_SESSION_TTL = timedelta(minutes=15)
OWNER_SESSION_TTL = timedelta(days=30)
CHALLENGE_TTL = timedelta(minutes=5)
MAGIC_LINK_TTL = timedelta(minutes=15)
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)

SCOPE_SETUP = "setup"
SCOPE_OWNER = "owner"
USER_HANDLE_KEY = "auth.user_handle"
RP_NAME = "kamome"

Clock = Callable[[], datetime]

_WEBAUTHN_ERRORS = (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
    InvalidJSONStructure,
    InvalidCBORData,
    ValueError,
    KeyError,
    TypeError,
)


class AuthError(Exception):
    """Authentication failed. ``code`` is a stable i18n-able identifier."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class IssuedCode:
    code: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Ceremony:
    """WebAuthn options to send to the browser, and the id of the stored challenge."""

    challenge_id: str
    options_json: str


class AuthService:
    def __init__(self, *, rp_id: str, origin: str, clock: Clock = utcnow) -> None:
        self.rp_id = rp_id
        self.origin = origin
        self.now = clock

    # ------------------------------------------------------------------ owner
    async def has_owner(self, db: AsyncSession) -> bool:
        count = await db.scalar(select(func.count()).select_from(Passkey))
        return bool(count)

    async def _user_handle(self, db: AsyncSession) -> bytes:
        stored = await settings_store.get_json(db, USER_HANDLE_KEY)
        if isinstance(stored, str):
            return base64.urlsafe_b64decode(stored)
        handle = secrets.token_bytes(32)
        await settings_store.set_json(
            db, USER_HANDLE_KEY, base64.urlsafe_b64encode(handle).decode()
        )
        return handle

    # ------------------------------------------------------------ setup codes
    async def issue_setup_code(self, db: AsyncSession) -> IssuedCode:
        """Revoke any pending code and create a fresh one."""
        now = self.now()
        await db.execute(
            update(SetupCode)
            .where(SetupCode.used_at.is_(None), SetupCode.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        code = setup_code.generate()
        expires_at = now + SETUP_CODE_TTL
        db.add(
            SetupCode(
                code_hash=hash_token(setup_code.normalize(code)),
                created_at=now,
                expires_at=expires_at,
                failed_attempts=0,
            )
        )
        await db.commit()
        return IssuedCode(code=code, expires_at=expires_at)

    async def ensure_setup_code(self, db: AsyncSession) -> IssuedCode | None:
        """At startup: while no passkey exists, (re)generate the setup code."""
        if await self.has_owner(db):
            return None
        return await self.issue_setup_code(db)

    async def verify_setup_code(self, db: AsyncSession, user_input: str) -> None:
        """Consume the setup code or raise ``AuthError``."""
        now = self.now()
        pending = await db.scalar(
            select(SetupCode)
            .where(SetupCode.used_at.is_(None), SetupCode.revoked_at.is_(None))
            .order_by(SetupCode.id.desc())
            .limit(1)
        )
        if pending is None:
            raise AuthError("setup.no_code")
        if pending.expires_at <= now:
            raise AuthError("setup.code_expired")
        normalized = setup_code.normalize(user_input)
        if not normalized or hash_token(normalized) != pending.code_hash:
            pending.failed_attempts += 1
            if pending.failed_attempts >= SETUP_CODE_MAX_FAILURES:
                pending.revoked_at = now
            await db.commit()
            raise AuthError("setup.code_invalid")
        pending.used_at = now
        await db.commit()

    # --------------------------------------------------------------- sessions
    async def create_session(
        self, db: AsyncSession, *, scope: str, passkey_id: int | None = None, user_agent: str = ""
    ) -> str:
        now = self.now()
        token = new_token()
        ttl = SETUP_SESSION_TTL if scope == SCOPE_SETUP else OWNER_SESSION_TTL
        db.add(
            AuthSession(
                token_hash=hash_token(token),
                scope=scope,
                created_at=now,
                expires_at=now + ttl,
                last_seen_at=now,
                passkey_id=passkey_id,
                user_agent=user_agent[:300],
            )
        )
        await db.commit()
        return token

    async def get_session(self, db: AsyncSession, token: str | None) -> AuthSession | None:
        if not token:
            return None
        row = await db.get(AuthSession, hash_token(token))
        if row is None:
            return None
        now = self.now()
        if row.expires_at <= now:
            await db.delete(row)
            await db.commit()
            return None
        if now - row.last_seen_at >= SESSION_TOUCH_INTERVAL:
            row.last_seen_at = now
            await db.commit()
        return row

    async def delete_session(self, db: AsyncSession, token: str | None) -> None:
        if token:
            await db.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(token)))
            await db.commit()

    async def purge_expired(self, db: AsyncSession) -> None:
        now = self.now()
        await db.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
        await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.expires_at <= now))
        await db.execute(delete(MagicLink).where(MagicLink.expires_at <= now))
        await db.commit()

    # ------------------------------------------------------------- challenges
    async def _store_challenge(self, db: AsyncSession, kind: str, challenge: bytes) -> str:
        challenge_id = new_token(24)
        db.add(
            WebAuthnChallenge(
                id_hash=hash_token(challenge_id),
                kind=kind,
                challenge=challenge,
                expires_at=self.now() + CHALLENGE_TTL,
            )
        )
        await db.commit()
        return challenge_id

    async def _pop_challenge(self, db: AsyncSession, challenge_id: str | None, kind: str) -> bytes:
        if not challenge_id:
            raise AuthError("webauthn.no_challenge")
        row = await db.get(WebAuthnChallenge, hash_token(challenge_id))
        if row is None:
            raise AuthError("webauthn.no_challenge")
        await db.delete(row)
        await db.commit()
        if row.kind != kind or row.expires_at <= self.now():
            raise AuthError("webauthn.no_challenge")
        return row.challenge

    # ----------------------------------------------------------- registration
    async def begin_registration(self, db: AsyncSession) -> Ceremony:
        existing = (await db.scalars(select(Passkey))).all()
        options = generate_registration_options(
            rp_id=self.rp_id,
            rp_name=RP_NAME,
            user_id=await self._user_handle(db),
            user_name="owner",
            user_display_name="kamome",
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.PREFERRED,
            ),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(
                    id=p.credential_id, transports=_parse_transports(p.transports)
                )
                for p in existing
            ],
        )
        challenge_id = await self._store_challenge(db, "register", options.challenge)
        return Ceremony(challenge_id=challenge_id, options_json=options_to_json(options))

    async def finish_registration(
        self, db: AsyncSession, *, challenge_id: str | None, credential: str, name: str
    ) -> Passkey:
        challenge = await self._pop_challenge(db, challenge_id, "register")
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
            )
        except _WEBAUTHN_ERRORS as exc:
            raise AuthError("webauthn.registration_failed") from exc
        transports = _transports_from_client(credential)
        passkey = Passkey(
            credential_id=verified.credential_id,
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            transports=json.dumps(transports),
            name=(name.strip() or "Passkey")[:100],
            backed_up=verified.credential_backed_up,
            created_at=self.now(),
        )
        db.add(passkey)
        await db.commit()
        return passkey

    # --------------------------------------------------------- authentication
    async def begin_authentication(self, db: AsyncSession) -> Ceremony:
        options = generate_authentication_options(
            rp_id=self.rp_id, user_verification=UserVerificationRequirement.PREFERRED
        )
        challenge_id = await self._store_challenge(db, "login", options.challenge)
        return Ceremony(challenge_id=challenge_id, options_json=options_to_json(options))

    async def finish_authentication(
        self, db: AsyncSession, *, challenge_id: str | None, credential: str
    ) -> Passkey:
        challenge = await self._pop_challenge(db, challenge_id, "login")
        try:
            parsed = parse_authentication_credential_json(credential)
        except _WEBAUTHN_ERRORS as exc:
            raise AuthError("webauthn.login_failed") from exc
        passkey = await db.scalar(select(Passkey).where(Passkey.credential_id == parsed.raw_id))
        if passkey is None:
            raise AuthError("webauthn.unknown_passkey")
        try:
            verified = verify_authentication_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                credential_public_key=passkey.public_key,
                credential_current_sign_count=passkey.sign_count,
            )
        except _WEBAUTHN_ERRORS as exc:
            raise AuthError("webauthn.login_failed") from exc
        passkey.sign_count = verified.new_sign_count
        passkey.backed_up = verified.credential_backed_up
        passkey.last_used_at = self.now()
        await db.commit()
        return passkey

    # --------------------------------------------------------------- passkeys
    async def list_passkeys(self, db: AsyncSession) -> Sequence[Passkey]:
        return (await db.scalars(select(Passkey).order_by(Passkey.created_at))).all()

    async def rename_passkey(self, db: AsyncSession, passkey_id: int, name: str) -> None:
        passkey = await db.get(Passkey, passkey_id)
        if passkey is None:
            raise AuthError("passkey.not_found")
        passkey.name = (name.strip() or passkey.name)[:100]
        await db.commit()

    async def revoke_passkey(self, db: AsyncSession, passkey_id: int) -> None:
        """Delete a passkey (and its sessions). The last one cannot be revoked."""
        passkey = await db.get(Passkey, passkey_id)
        if passkey is None:
            raise AuthError("passkey.not_found")
        total = await db.scalar(select(func.count()).select_from(Passkey))
        if (total or 0) <= 1:
            raise AuthError("passkey.last_one")
        await db.execute(delete(AuthSession).where(AuthSession.passkey_id == passkey_id))
        await db.delete(passkey)
        await db.commit()

    # ------------------------------------------------------------ magic links
    async def create_magic_link(self, db: AsyncSession) -> str:
        now = self.now()
        token = new_token()
        db.add(
            MagicLink(token_hash=hash_token(token), created_at=now, expires_at=now + MAGIC_LINK_TTL)
        )
        await db.commit()
        return token

    async def consume_magic_link(self, db: AsyncSession, token: str) -> None:
        """Mark the link used, or raise ``AuthError``. Single use, 15 minutes."""
        now = self.now()
        link = await db.get(MagicLink, hash_token(token))
        if link is None or link.used_at is not None or link.expires_at <= now:
            raise AuthError("magic.invalid")
        link.used_at = now
        await db.commit()

    async def peek_magic_link(self, db: AsyncSession, token: str) -> bool:
        link = await db.get(MagicLink, hash_token(token))
        return link is not None and link.used_at is None and link.expires_at > self.now()

    # ------------------------------------------------------------------ reset
    async def reset(self, db: AsyncSession) -> IssuedCode:
        """Forget every credential and session, then issue a new setup code."""
        for model in (AuthSession, WebAuthnChallenge, MagicLink, Passkey):
            await db.execute(delete(model))
        await db.commit()
        return await self.issue_setup_code(db)


def _parse_transports(raw: str) -> list[AuthenticatorTransport]:
    values: list[AuthenticatorTransport] = []
    for item in json.loads(raw or "[]"):
        try:
            values.append(AuthenticatorTransport(item))
        except ValueError:
            continue
    return values


def _transports_from_client(credential: str) -> list[str]:
    try:
        data = json.loads(credential)
        transports = data.get("response", {}).get("transports", [])
    except (ValueError, AttributeError):
        return []
    known = {t.value for t in AuthenticatorTransport}
    return [t for t in transports if isinstance(t, str) and t in known]
