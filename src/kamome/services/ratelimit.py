"""In-memory sliding-window rate limiter.

kamome runs as a single process, so a process-local limiter is exact.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Rule:
    limit: int
    window_seconds: float


@dataclass(slots=True)
class RateLimiter:
    clock: Callable[[], float] = time.monotonic
    _hits: dict[tuple[str, str], deque[float]] = field(default_factory=dict)

    def hit(self, bucket: str, key: str, rule: Rule) -> bool:
        """Record an attempt. Returns False when the limit is exceeded."""
        now = self.clock()
        hits = self._hits.setdefault((bucket, key), deque())
        while hits and now - hits[0] >= rule.window_seconds:
            hits.popleft()
        if len(hits) >= rule.limit:
            return False
        hits.append(now)
        return True

    def retry_after(self, bucket: str, key: str, rule: Rule) -> int:
        hits = self._hits.get((bucket, key))
        if not hits:
            return 0
        return max(0, int(rule.window_seconds - (self.clock() - hits[0])) + 1)

    def reset(self) -> None:
        self._hits.clear()


# Limits for authentication endpoints.
SETUP_CODE = Rule(limit=5, window_seconds=15 * 60)
WEBAUTHN = Rule(limit=30, window_seconds=5 * 60)
MAGIC_REQUEST = Rule(limit=3, window_seconds=15 * 60)
MAGIC_REQUEST_GLOBAL = Rule(limit=10, window_seconds=60 * 60)
MAGIC_CONSUME = Rule(limit=10, window_seconds=15 * 60)
