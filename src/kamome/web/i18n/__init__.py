"""Tiny dictionary-based i18n (FR/EN).

Messages live in ``<lang>.json`` next to this file. Missing keys fall back to
English, then to the key itself, so a missing translation never breaks a page.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Final, Literal, cast

Lang = Literal["fr", "en"]
SUPPORTED: Final[tuple[Lang, ...]] = ("fr", "en")
DEFAULT_LANG: Final[Lang] = "en"
_DIR = Path(__file__).parent


@cache
def messages(lang: Lang) -> dict[str, str]:
    data = json.loads((_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    return cast(dict[str, str], data)


def translate(lang: Lang, key: str, /, **params: object) -> str:
    text = messages(lang).get(key) or messages(DEFAULT_LANG).get(key) or key
    return text.format(**params) if params else text


def coerce_lang(value: str | None) -> Lang | None:
    if value is None:
        return None
    code = value.strip().lower()[:2]
    return code if code in SUPPORTED else None


def negotiate(cookie_value: str | None, accept_language: str | None) -> Lang:
    """Pick the UI language: explicit cookie, then browser preference, then English."""
    if (lang := coerce_lang(cookie_value)) is not None:
        return lang
    if accept_language:
        weighted: list[tuple[float, int, str]] = []
        for index, part in enumerate(accept_language.split(",")):
            tag, _, params = part.strip().partition(";")
            quality = 1.0
            if params.strip().startswith("q="):
                try:
                    quality = float(params.strip()[2:])
                except ValueError:
                    quality = 0.0
            if quality > 0:  # q=0 means "not acceptable"
                weighted.append((-quality, index, tag))
        for _, _, tag in sorted(weighted):
            if (lang := coerce_lang(tag)) is not None:
                return lang
    return DEFAULT_LANG
