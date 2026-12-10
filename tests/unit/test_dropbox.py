"""The Dropbox adapter against a fake Dropbox API."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from kamome.adapters import dropbox as dbx
from kamome.adapters.dropbox import DropboxClient, DropboxError, authorize_url, pkce_pair
from kamome.domain.readers import kobo_filename


def test_pkce_and_authorize_url() -> None:
    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode()).digest()
    assert challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    url = authorize_url("key123", challenge)
    assert url.startswith("https://www.dropbox.com/oauth2/authorize?")
    assert "token_access_type=offline" in url and "redirect_uri" not in url


def test_kobo_filename() -> None:
    assert kobo_filename("Saga - Tome 03.epub") == "Saga - Tome 03.kepub.epub"
    assert kobo_filename("Saga.kepub.epub") == "Saga.kepub.epub"


async def test_tokens_are_exchanged_and_refreshed() -> None:
    seen: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        seen.append(form)
        if form["grant_type"] == ["authorization_code"]:
            if form["code"] != ["ok"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"refresh_token": "r1", "access_token": "a0"})
        if form["refresh_token"] != ["r1"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "a1", "expires_in": 14400})

    client = DropboxClient(transport=httpx.MockTransport(handler))
    assert await client.exchange_code("key", "ok", "v" * 50) == "r1"
    assert seen[0]["client_id"] == ["key"] and seen[0]["code_verifier"] == ["v" * 50]
    assert "client_secret" not in seen[0]
    with pytest.raises(DropboxError) as bad:
        await client.exchange_code("key", "nope", "v" * 50)
    assert bad.value.code == "dropbox.bad_code"
    assert await client.access_token("key", "r1") == "a1"
    with pytest.raises(DropboxError) as revoked:
        await client.access_token("key", "gone")
    assert revoked.value.code == "dropbox.auth"


async def test_upload_goes_in_chunks_with_ascii_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dbx, "CHUNK", 4)
    book = tmp_path / "book.epub"
    book.write_bytes(b"0123456789")
    calls: list[tuple[str, dict[str, object], bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        raw = request.headers["Dropbox-API-Arg"]
        assert raw.isascii()
        calls.append((request.url.path, json.loads(raw), request.content))
        if request.url.path.endswith("/start"):
            return httpx.Response(200, json={"session_id": "s1"})
        return httpx.Response(200, json={})

    client = DropboxClient(transport=httpx.MockTransport(handler))
    await client.upload("tok", book, "/Apps/Rakuten Kobo/Tōme 01.kepub.epub")
    paths = [c[0] for c in calls]
    assert paths == [
        "/2/files/upload_session/start",
        "/2/files/upload_session/append_v2",
        "/2/files/upload_session/append_v2",
        "/2/files/upload_session/finish",
    ]
    assert b"".join(c[2] for c in calls) == b"0123456789"
    finish = calls[-1][1]
    assert finish["cursor"] == {"session_id": "s1", "offset": 10}
    assert finish["commit"]["path"] == "/Apps/Rakuten Kobo/Tōme 01.kepub.epub"  # type: ignore[index]


async def test_errors_and_queries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("get_metadata"):
            return httpx.Response(409, json={"error_summary": "path/not_found/.."})
        if path.endswith("get_space_usage"):
            return httpx.Response(
                200, json={"used": 300, "allocation": {".tag": "individual", "allocated": 1000}}
            )
        if path.endswith("delete_v2"):
            return httpx.Response(409, json={"error_summary": "path_lookup/not_found/"})
        if path.endswith("get_current_account"):
            return httpx.Response(401, json={"error_summary": "expired_access_token/"})
        return httpx.Response(409, json={"error_summary": "path/insufficient_space/"})

    client = DropboxClient(transport=httpx.MockTransport(handler))
    assert await client.folder_exists("tok", "/Apps/Rakuten Kobo") is False
    assert await client.free_space("tok") == 700
    await client.delete("tok", "/gone.epub")  # already gone: fine
    with pytest.raises(DropboxError) as auth:
        await client.account_name("tok")
    assert auth.value.code == "dropbox.auth"
    with pytest.raises(DropboxError) as full:
        await client._rpc("tok", "files/copy_v2", {})
    assert full.value.code == "dropbox.full"
