"""Low-level key/value access to the ``settings`` table (JSON values).

Higher-level, typed functional settings (with environment overrides and secret
handling) build on top of this.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.models import Setting, utcnow


async def get_json(session: AsyncSession, key: str, default: Any = None) -> Any:
    row = await session.get(Setting, key)
    if row is None or row.is_secret:
        return default
    return json.loads(row.value)


async def set_json(session: AsyncSession, key: str, value: Any) -> None:
    row = await session.get(Setting, key)
    encoded = json.dumps(value)
    if row is None:
        session.add(Setting(key=key, value=encoded, is_secret=False, updated_at=utcnow()))
    else:
        row.value = encoded
        row.is_secret = False
        row.updated_at = utcnow()
