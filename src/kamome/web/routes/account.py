"""Owner security settings: passkeys (list, add, rename, revoke)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from kamome.logging_setup import get_logger
from kamome.services.auth import AuthError
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.security import OwnerDep
from kamome.web.templating import render

router = APIRouter(prefix="/settings/security")
log = get_logger(__name__)


async def _page(
    request: Request,
    container: ContainerDep,
    db: SessionDep,
    auth: OwnerDep,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    passkeys = await container.auth.list_passkeys(db)
    template = "partials/passkeys.html" if "HX-Request" in request.headers else "security.html"
    return render(
        request,
        template,
        {"passkeys": passkeys, "current_passkey_id": auth.passkey_id, "error": error},
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def security_page(
    request: Request, container: ContainerDep, db: SessionDep, auth: OwnerDep
) -> HTMLResponse:
    return await _page(request, container, db, auth)


@router.post("/passkeys/{passkey_id}/rename", response_class=HTMLResponse)
async def rename_passkey(
    request: Request,
    passkey_id: int,
    container: ContainerDep,
    db: SessionDep,
    auth: OwnerDep,
    name: Annotated[str, Form(max_length=100)],
) -> HTMLResponse:
    try:
        await container.auth.rename_passkey(db, passkey_id, name)
    except AuthError as exc:
        return await _page(request, container, db, auth, error=exc.code, status_code=404)
    return await _page(request, container, db, auth)


@router.post("/passkeys/{passkey_id}/revoke", response_class=HTMLResponse)
async def revoke_passkey(
    request: Request, passkey_id: int, container: ContainerDep, db: SessionDep, auth: OwnerDep
) -> HTMLResponse:
    try:
        await container.auth.revoke_passkey(db, passkey_id)
    except AuthError as exc:
        return await _page(request, container, db, auth, error=exc.code, status_code=400)
    log.info("passkey.revoked", passkey_id=passkey_id)
    return await _page(request, container, db, auth)
