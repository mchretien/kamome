"""Liveness endpoint used by Docker healthchecks and reverse proxies."""

from __future__ import annotations

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from kamome import __version__
from kamome.web.deps import SessionDep

router = APIRouter()


@router.get("/healthz", include_in_schema=False)
async def healthz(session: SessionDep, response: Response) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "error", "version": __version__}
    return {"status": "ok", "version": __version__}
