"""Session cookies, CSRF protection, access control and rate limiting for routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from kamome.adapters.crypto import new_token, tokens_equal
from kamome.db.models import AuthSession
from kamome.services.auth import SCOPE_OWNER, SCOPE_SETUP
from kamome.services.ratelimit import Rule
from kamome.web.deps import ContainerDep, SessionDep

SESSION_COOKIE = "km_session"
CSRF_COOKIE = "km_csrf"
CHALLENGE_COOKIE = "km_challenge"
CSRF_HEADER = "x-csrf-token"
CSRF_FIELD = "csrf_token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

Next = Callable[[Request], Awaitable[Response]]


def is_secure(request: Request) -> bool:
    """True when the browser talks HTTPS to us (directly or via a trusted proxy)."""
    return request.url.scheme == "https"


def set_cookie(
    request: Request, response: Response, name: str, value: str, *, max_age: int | None
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=is_secure(request),
        path="/",
    )


def clear_cookie(request: Request, response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=is_secure(request), httponly=True, samesite="lax")


# --------------------------------------------------------------------- CSRF
class CSRFCookieMiddleware(BaseHTTPMiddleware):
    """Make sure every visitor has a CSRF token (double-submit cookie pattern).

    The token is exposed to templates as ``request.state.csrf_token``; forms send
    it back in a hidden field, HTMX and fetch() in the ``X-CSRF-Token`` header.
    """

    async def dispatch(self, request: Request, call_next: Next) -> Response:
        cookie = request.cookies.get(CSRF_COOKIE)
        fresh = cookie is None or len(cookie) < 32
        token = new_token() if cookie is None or fresh else cookie
        request.state.csrf_token = token
        response = await call_next(request)
        if fresh:
            set_cookie(request, response, CSRF_COOKIE, token, max_age=None)
        return response


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None or origin == "null":
        # Older browsers omit Origin on same-origin POSTs; the token check still applies.
        return origin is None
    return origin == f"{request.url.scheme}://{request.url.netloc}"


async def csrf_protect(request: Request) -> None:
    """Global dependency: reject state-changing requests without a valid token."""
    if request.method in SAFE_METHODS:
        return
    expected = request.cookies.get(CSRF_COOKIE)
    sent = request.headers.get(CSRF_HEADER)
    if sent is None and request.headers.get("content-type", "").startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    ):
        form = await request.form()  # cached by Starlette, endpoints can re-read it
        value = form.get(CSRF_FIELD)
        sent = value if isinstance(value, str) else None
    if not expected or not sent or not tokens_equal(expected, sent) or not _same_origin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="csrf")


# ------------------------------------------------------------ access control
class LoginRequiredError(Exception):
    def __init__(self, next_path: str, *, setup: bool) -> None:
        self.next_path = next_path
        self.setup = setup


def login_redirect_target(exc: LoginRequiredError) -> str:
    if exc.setup:
        return "/setup"
    return f"/login?next={quote(exc.next_path, safe='/')}"


async def load_auth(request: Request, container: ContainerDep, db: SessionDep) -> None:
    """Global dependency: attach the current session (if any) to ``request.state``."""
    request.state.auth = await container.auth.get_session(db, request.cookies.get(SESSION_COOKIE))


def current_auth(request: Request) -> AuthSession | None:
    auth: AuthSession | None = getattr(request.state, "auth", None)
    return auth


async def require_owner(request: Request, container: ContainerDep, db: SessionDep) -> AuthSession:
    auth = current_auth(request)
    if auth is not None and auth.scope == SCOPE_OWNER:
        return auth
    raise LoginRequiredError(request.url.path, setup=not await container.auth.has_owner(db))


async def require_setup_or_owner(request: Request) -> AuthSession:
    auth = current_auth(request)
    if auth is not None and auth.scope in {SCOPE_SETUP, SCOPE_OWNER}:
        return auth
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="auth_required")


OwnerDep = Annotated[AuthSession, Depends(require_owner)]
SetupOrOwnerDep = Annotated[AuthSession, Depends(require_setup_or_owner)]


# ------------------------------------------------------------- rate limiting
def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_rate_limit(request: Request, container: ContainerDep, bucket: str, rule: Rule) -> None:
    ip = client_ip(request)
    if not container.limiter.hit(bucket, ip, rule):
        retry = container.limiter.retry_after(bucket, ip, rule)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="rate_limited",
            headers={"Retry-After": str(retry)},
        )
