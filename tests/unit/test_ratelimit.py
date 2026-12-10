from __future__ import annotations

from kamome.services.ratelimit import RateLimiter, Rule


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_sliding_window() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock=clock)
    rule = Rule(limit=3, window_seconds=60)
    assert all(limiter.hit("b", "ip", rule) for _ in range(3))
    assert not limiter.hit("b", "ip", rule)
    assert limiter.retry_after("b", "ip", rule) == 61
    clock.now += 30
    assert not limiter.hit("b", "ip", rule)
    clock.now += 31
    assert limiter.hit("b", "ip", rule)


def test_buckets_and_keys_are_independent() -> None:
    limiter = RateLimiter(clock=FakeClock())
    rule = Rule(limit=1, window_seconds=60)
    assert limiter.hit("a", "ip1", rule)
    assert limiter.hit("a", "ip2", rule)
    assert limiter.hit("b", "ip1", rule)
    assert not limiter.hit("a", "ip1", rule)
