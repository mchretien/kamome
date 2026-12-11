"""Image proxy: covers and extension icons come from Suwayomi, which is never
exposed. Only owner sessions may use it, and only for Suwayomi's image routes."""

from __future__ import annotations

import re

import httpx
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import Response

from kamome.adapters.suwayomi.client import SuwayomiClient
from kamome.web.deps import ContainerDep
from kamome.web.security import OwnerDep

router = APIRouter()

# Relative Suwayomi paths only (no scheme/host, no traversal): e.g.
# /api/v1/extension/icon/<apk>, /api/v1/manga/<id>/thumbnail
ALLOWED_PATH = re.compile(r"^/api/v1/(extension/icon/[\w.\-]+|manga/\d+/thumbnail)(\?[\w=&.\-]*)?$")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# Some sources serve covers as "application/octet-stream" or without a type,
# which Suwayomi passes on: the image is then recognised by its first bytes.
SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def image_type(content_type: str, body: bytes) -> str | None:
    """The type to serve the image with, or None if it is not an image.
    SVG is refused (it can carry scripts)."""
    declared = content_type.split(";", maxsplit=1)[0].strip().lower()
    if declared.startswith("image/") and declared != "image/svg+xml":
        return declared
    for magic, sniffed in SIGNATURES:
        if body.startswith(magic):
            return sniffed
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    if body[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return None


@router.get("/img/suwayomi")
async def suwayomi_image(
    container: ContainerDep, _auth: OwnerDep, path: str = Query(max_length=300)
) -> Response:
    if not ALLOWED_PATH.fullmatch(path) or ".." in path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="bad_path")
    if not isinstance(container.suwayomi, SuwayomiClient):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        upstream = await container.suwayomi.http.get(path, timeout=20.0)
    except httpx.HTTPError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail="upstream") from exc
    media_type = image_type(upstream.headers.get("content-type", ""), upstream.content)
    if upstream.status_code != 200 or media_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if len(upstream.content) > MAX_IMAGE_BYTES:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail="too_large")
    return Response(
        upstream.content,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
