"""Dropbox, to hand books to a Kobo: the Kobo downloads whatever lands in
``/Apps/Rakuten Kobo`` once it is linked to the same Dropbox account.

The owner creates their own Dropbox app (scoped, "Full Dropbox") and kamome
connects to it with OAuth 2 + PKCE and no redirect URL: Dropbox shows a code
that the owner pastes back. Only the app key and the refresh token are kept;
no app secret is ever needed.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

from kamome.logging_setup import get_logger

log = get_logger(__name__)

KOBO_FOLDER = "/Apps/Rakuten Kobo"
AUTHORIZE_URL = "https://www.dropbox.com/oauth2/authorize"
API_URL = "https://api.dropboxapi.com"
CONTENT_URL = "https://content.dropboxapi.com"
CHUNK = 32 * 1024 * 1024  # upload session chunks (Dropbox allows up to 150 MB)
APP_KEY_MAX = 64


class DropboxError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def pkce_pair() -> tuple[str, str]:
    """(verifier, S256 challenge)."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(app_key: str, challenge: str) -> str:
    query = {
        "client_id": app_key,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "token_access_type": "offline",  # a refresh token, valid until revoked
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def kobo_path(filename: str) -> str:
    return f"{KOBO_FOLDER}/{filename}"


def _read_chunk(source: Path, offset: int) -> bytes:
    with source.open("rb") as handle:
        handle.seek(offset)
        return handle.read(CHUNK)


def _arg(value: dict[str, Any]) -> str:
    """Dropbox-API-Arg must be ASCII: json.dumps escapes everything else."""
    return json.dumps(value, ensure_ascii=True)


class DropboxGateway(Protocol):
    async def exchange_code(self, app_key: str, code: str, verifier: str) -> str: ...
    async def access_token(self, app_key: str, refresh_token: str) -> str: ...
    async def revoke(self, token: str) -> None: ...
    async def account_name(self, token: str) -> str: ...
    async def folder_exists(self, token: str, path: str) -> bool: ...
    async def free_space(self, token: str) -> int | None: ...
    async def upload(self, token: str, source: Path, dest: str) -> None: ...
    async def delete(self, token: str, path: str) -> None: ...


class DropboxClient:
    def __init__(
        self, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 120.0
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    @asynccontextmanager
    async def _http(self) -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout, connect=10.0), transport=self._transport
        ) as client:
            yield client

    async def _send(self, request: httpx.Request) -> httpx.Response:
        async with self._http() as client:
            try:
                return await client.send(request)
            except httpx.HTTPError as exc:
                raise DropboxError("dropbox.network", type(exc).__name__) from exc

    @staticmethod
    def _check(response: httpx.Response) -> httpx.Response:
        if response.status_code < 300:
            return response
        text = response.text[:300]
        if response.status_code == 401 or "invalid_grant" in text or "invalid_access" in text:
            raise DropboxError("dropbox.auth", text)
        if "insufficient_space" in text:
            raise DropboxError("dropbox.full", text)
        if "missing_scope" in text:
            raise DropboxError("dropbox.scope", text)
        if "invalid_client" in text or "client_id" in text:
            raise DropboxError("dropbox.app_key", text)
        raise DropboxError("dropbox.failed", f"{response.status_code} {text}")

    # ------------------------------------------------------------- OAuth
    async def _token(self, data: dict[str, str]) -> dict[str, Any]:
        request = httpx.Request("POST", f"{API_URL}/oauth2/token", data=data)
        response = await self._send(request)
        if response.status_code == 400:
            text = response.text[:300]
            code = "dropbox.app_key" if "client" in text else "dropbox.bad_code"
            raise DropboxError(code, text)
        body: dict[str, Any] = self._check(response).json()
        return body

    async def exchange_code(self, app_key: str, code: str, verifier: str) -> str:
        body = await self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": app_key,
            }
        )
        refresh = body.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise DropboxError("dropbox.failed", "no refresh token")
        return refresh

    async def access_token(self, app_key: str, refresh_token: str) -> str:
        try:
            body = await self._token(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": app_key,
                }
            )
        except DropboxError as exc:
            if exc.code == "dropbox.bad_code":  # invalid_grant: revoked or expired
                raise DropboxError("dropbox.auth", exc.detail) from exc
            raise
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise DropboxError("dropbox.failed", "no access token")
        return token

    async def revoke(self, token: str) -> None:
        request = httpx.Request(
            "POST", f"{API_URL}/2/auth/token/revoke", headers={"Authorization": f"Bearer {token}"}
        )
        await self._send(request)  # best effort: the token is forgotten anyway

    # -------------------------------------------------------------- files
    async def _rpc(self, token: str, endpoint: str, payload: dict[str, Any] | None) -> Any:
        request = httpx.Request(
            "POST",
            f"{API_URL}/2/{endpoint}",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )
        return self._check(await self._send(request)).json()

    async def account_name(self, token: str) -> str:
        body = await self._rpc(token, "users/get_current_account", None)
        name = body.get("name", {}).get("display_name") or body.get("email") or ""
        return str(name)

    async def folder_exists(self, token: str, path: str) -> bool:
        try:
            body = await self._rpc(token, "files/get_metadata", {"path": path})
        except DropboxError as exc:
            if "not_found" in exc.detail:
                return False
            raise
        return bool(body.get(".tag") == "folder")

    async def free_space(self, token: str) -> int | None:
        body = await self._rpc(token, "users/get_space_usage", None)
        allocation = body.get("allocation", {})
        allocated = allocation.get("allocated")
        if not isinstance(allocated, int):  # team space: let the upload decide
            return None
        return max(0, allocated - int(body.get("used", 0)))

    async def delete(self, token: str, path: str) -> None:
        try:
            await self._rpc(token, "files/delete_v2", {"path": path})
        except DropboxError as exc:
            if "not_found" not in exc.detail:
                raise

    async def upload(self, token: str, source: Path, dest: str) -> None:
        """Upload session, chunk by chunk (volumes are often over 150 MB)."""
        size = await asyncio.to_thread(os.path.getsize, source)
        auth = {"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"}
        first = await asyncio.to_thread(_read_chunk, source, 0)
        response = await self._send(
            httpx.Request(
                "POST",
                f"{CONTENT_URL}/2/files/upload_session/start",
                headers={**auth, "Dropbox-API-Arg": _arg({"close": False})},
                content=first,
            )
        )
        session = self._check(response).json()["session_id"]
        offset = len(first)
        while offset < size:
            chunk = await asyncio.to_thread(_read_chunk, source, offset)
            if not chunk:
                break
            response = await self._send(
                httpx.Request(
                    "POST",
                    f"{CONTENT_URL}/2/files/upload_session/append_v2",
                    headers={
                        **auth,
                        "Dropbox-API-Arg": _arg(
                            {"cursor": {"session_id": session, "offset": offset}}
                        ),
                    },
                    content=chunk,
                )
            )
            self._check(response)
            offset += len(chunk)
        commit = {"path": dest, "mode": "overwrite", "autorename": False, "mute": True}
        response = await self._send(
            httpx.Request(
                "POST",
                f"{CONTENT_URL}/2/files/upload_session/finish",
                headers={
                    **auth,
                    "Dropbox-API-Arg": _arg(
                        {"cursor": {"session_id": session, "offset": offset}, "commit": commit}
                    ),
                },
                content=b"",
            )
        )
        self._check(response)
        log.info("dropbox.uploaded", size=size)
