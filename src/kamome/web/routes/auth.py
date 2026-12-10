"""First-run setup, passkey sign-in, magic links and sign-out."""

from __future__ import annotations

from email.message import EmailMessage
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from kamome.logging_setup import get_logger
from kamome.services import ratelimit
from kamome.services.auth import (
    CHALLENGE_TTL,
    OWNER_SESSION_TTL,
    SCOPE_OWNER,
    SCOPE_SETUP,
    SETUP_SESSION_TTL,
    AuthError,
    Ceremony,
)
from kamome.web.deps import AppContainer, ContainerDep, SessionDep
from kamome.web.i18n import translate
from kamome.web.routes.pages import safe_next
from kamome.web.security import (
    CHALLENGE_COOKIE,
    SESSION_COOKIE,
    SetupOrOwnerDep,
    clear_cookie,
    current_auth,
    enforce_rate_limit,
    set_cookie,
)
from kamome.web.templating import render, request_lang

router = APIRouter()
log = get_logger(__name__)


class RegistrationIn(BaseModel):
    credential: str = Field(max_length=20_000)
    name: str = Field(default="", max_length=100)


class LoginIn(BaseModel):
    credential: str = Field(max_length=20_000)
    next: str = Field(default="/", max_length=500)


def _host_mismatch(request: Request, container: AppContainer) -> str | None:
    """Passkeys are bound to one host name: warn when the page is opened via another."""
    if request.url.hostname != container.settings.rp_id:
        return container.settings.public_url
    return None


def _start_session(request: Request, response: Response, token: str, scope: str) -> None:
    ttl = SETUP_SESSION_TTL if scope == SCOPE_SETUP else OWNER_SESSION_TTL
    set_cookie(request, response, SESSION_COOKIE, token, max_age=int(ttl.total_seconds()))


def _ceremony_response(request: Request, ceremony: Ceremony) -> Response:
    response = Response(ceremony.options_json, media_type="application/json")
    set_cookie(
        request,
        response,
        CHALLENGE_COOKIE,
        ceremony.challenge_id,
        max_age=int(CHALLENGE_TTL.total_seconds()),
    )
    return response


def _auth_error(request: Request, exc: AuthError, status_code: int = 400) -> JSONResponse:
    message = translate(request_lang(request), f"error.{exc.code}")
    return JSONResponse({"error": exc.code, "message": message}, status_code=status_code)


# -------------------------------------------------------------------- setup
@router.get("/setup", response_class=HTMLResponse, response_model=None)
async def setup_page(request: Request, container: ContainerDep, db: SessionDep) -> Response:
    if await container.auth.has_owner(db):
        return RedirectResponse("/login", status_code=303)
    auth = current_auth(request)
    step = "passkey" if auth is not None and auth.scope == SCOPE_SETUP else "code"
    return render(
        request, "setup.html", {"step": step, "host_mismatch": _host_mismatch(request, container)}
    )


@router.post("/setup", response_class=HTMLResponse, response_model=None)
async def setup_submit(
    request: Request,
    container: ContainerDep,
    db: SessionDep,
    code: Annotated[str, Form(max_length=40)],
) -> Response:
    if await container.auth.has_owner(db):
        return RedirectResponse("/login", status_code=303)
    enforce_rate_limit(request, container, "setup_code", ratelimit.SETUP_CODE)
    try:
        await container.auth.verify_setup_code(db, code)
    except AuthError as exc:
        log.warning("setup.code_rejected", reason=exc.code)
        return render(
            request,
            "setup.html",
            {
                "step": "code",
                "error": exc.code,
                "host_mismatch": _host_mismatch(request, container),
            },
            status_code=400,
        )
    token = await container.auth.create_session(
        db, scope=SCOPE_SETUP, user_agent=request.headers.get("user-agent", "")
    )
    log.info("setup.code_accepted")
    response = RedirectResponse("/setup", status_code=303)
    _start_session(request, response, token, SCOPE_SETUP)
    return response


# ------------------------------------------------------------- registration
@router.post("/auth/register/options")
async def register_options(
    request: Request, container: ContainerDep, db: SessionDep, _auth: SetupOrOwnerDep
) -> Response:
    enforce_rate_limit(request, container, "webauthn", ratelimit.WEBAUTHN)
    return _ceremony_response(request, await container.auth.begin_registration(db))


@router.post("/auth/register/verify")
async def register_verify(
    request: Request,
    container: ContainerDep,
    db: SessionDep,
    auth: SetupOrOwnerDep,
    body: RegistrationIn,
) -> Response:
    enforce_rate_limit(request, container, "webauthn", ratelimit.WEBAUTHN)
    try:
        passkey = await container.auth.finish_registration(
            db,
            challenge_id=request.cookies.get(CHALLENGE_COOKIE),
            credential=body.credential,
            name=body.name,
        )
    except AuthError as exc:
        log.warning("passkey.registration_failed", reason=exc.code)
        return _auth_error(request, exc)
    log.info("passkey.registered", passkey_id=passkey.id)
    if auth.scope == SCOPE_SETUP:
        # First passkey: trade the setup session for a full owner session.
        await container.auth.delete_session(db, request.cookies.get(SESSION_COOKIE))
        token = await container.auth.create_session(
            db,
            scope=SCOPE_OWNER,
            passkey_id=passkey.id,
            user_agent=request.headers.get("user-agent", ""),
        )
        response = JSONResponse({"ok": True, "redirect": "/"})
        _start_session(request, response, token, SCOPE_OWNER)
    else:
        response = JSONResponse({"ok": True, "redirect": "/settings/security"})
    clear_cookie(request, response, CHALLENGE_COOKIE)
    return response


# -------------------------------------------------------------------- login
@router.get("/login", response_class=HTMLResponse, response_model=None)
async def login_page(
    request: Request, container: ContainerDep, db: SessionDep, next: str | None = None
) -> Response:
    if not await container.auth.has_owner(db):
        return RedirectResponse("/setup", status_code=303)
    auth = current_auth(request)
    if auth is not None and auth.scope == SCOPE_OWNER:
        return RedirectResponse(safe_next(next), status_code=303)
    return await _render_login(request, container, db, next=safe_next(next))


async def _render_login(
    request: Request,
    container: AppContainer,
    db: SessionDep,
    *,
    next: str = "/",
    notice: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        request,
        "login.html",
        {
            "next": next,
            "magic_available": await container.resolve_mail(db) is not None,
            "host_mismatch": _host_mismatch(request, container),
            "notice": notice,
            "error": error,
        },
        status_code=status_code,
    )


@router.post("/auth/login/options")
async def login_options(request: Request, container: ContainerDep, db: SessionDep) -> Response:
    enforce_rate_limit(request, container, "webauthn", ratelimit.WEBAUTHN)
    return _ceremony_response(request, await container.auth.begin_authentication(db))


@router.post("/auth/login/verify")
async def login_verify(
    request: Request, container: ContainerDep, db: SessionDep, body: LoginIn
) -> Response:
    enforce_rate_limit(request, container, "webauthn", ratelimit.WEBAUTHN)
    try:
        passkey = await container.auth.finish_authentication(
            db, challenge_id=request.cookies.get(CHALLENGE_COOKIE), credential=body.credential
        )
    except AuthError as exc:
        log.warning("auth.login_failed", reason=exc.code)
        return _auth_error(request, exc, status_code=401)
    await container.auth.delete_session(db, request.cookies.get(SESSION_COOKIE))
    token = await container.auth.create_session(
        db,
        scope=SCOPE_OWNER,
        passkey_id=passkey.id,
        user_agent=request.headers.get("user-agent", ""),
    )
    log.info("auth.login", method="passkey", passkey_id=passkey.id)
    response = JSONResponse({"ok": True, "redirect": safe_next(body.next)})
    _start_session(request, response, token, SCOPE_OWNER)
    clear_cookie(request, response, CHALLENGE_COOKIE)
    return response


@router.post("/logout")
async def logout(request: Request, container: ContainerDep, db: SessionDep) -> Response:
    await container.auth.delete_session(db, request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    clear_cookie(request, response, SESSION_COOKIE)
    return response


# -------------------------------------------------------------- magic links
@router.post("/auth/magic-link", response_class=HTMLResponse)
async def magic_link_request(
    request: Request, container: ContainerDep, db: SessionDep
) -> HTMLResponse:
    enforce_rate_limit(request, container, "magic_request", ratelimit.MAGIC_REQUEST)
    if not container.limiter.hit("magic_request_global", "*", ratelimit.MAGIC_REQUEST_GLOBAL):
        return await _render_login(
            request, container, db, error="magic.rate_limited", status_code=429
        )
    mail = await container.resolve_mail(db)
    if mail is None:
        return await _render_login(
            request, container, db, error="magic.unavailable", status_code=400
        )
    token = await container.auth.create_magic_link(db)
    lang = request_lang(request)
    link = f"{container.settings.public_url}/auth/magic/{token}"
    message = EmailMessage()
    message["Subject"] = translate(lang, "magic.email_subject")
    message["From"] = mail.sender
    message["To"] = mail.owner_address
    message.set_content(translate(lang, "magic.email_body", link=link))
    try:
        await mail.mailer.send(message)
    except Exception as exc:
        log.error("auth.magic_link_send_failed", error_type=type(exc).__name__)
        return await _render_login(
            request, container, db, error="magic.send_failed", status_code=502
        )
    log.info("auth.magic_link_sent")
    return await _render_login(request, container, db, notice="magic.sent")


@router.get("/auth/magic/{token}", response_class=HTMLResponse)
async def magic_link_landing(
    request: Request, token: str, container: ContainerDep, db: SessionDep
) -> HTMLResponse:
    # Never consume on GET: mail scanners prefetch links. The user confirms with a POST.
    valid = await container.auth.peek_magic_link(db, token)
    return render(request, "magic.html", {"token": token, "valid": valid})


@router.post("/auth/magic/{token}", response_class=HTMLResponse, response_model=None)
async def magic_link_consume(
    request: Request, token: str, container: ContainerDep, db: SessionDep
) -> Response:
    enforce_rate_limit(request, container, "magic_consume", ratelimit.MAGIC_CONSUME)
    try:
        await container.auth.consume_magic_link(db, token)
    except AuthError:
        log.warning("auth.magic_link_rejected")
        return render(request, "magic.html", {"token": token, "valid": False}, status_code=400)
    session_token = await container.auth.create_session(
        db, scope=SCOPE_OWNER, user_agent=request.headers.get("user-agent", "")
    )
    log.info("auth.login", method="magic_link")
    response = RedirectResponse("/", status_code=303)
    _start_session(request, response, session_token, SCOPE_OWNER)
    return response
