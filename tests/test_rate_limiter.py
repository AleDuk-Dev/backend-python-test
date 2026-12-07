import asyncio

import pytest
from notifications.rate_limiter import SlidingWindowLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, d: float) -> None:
        self.sleeps.append(d)
        target = self.now + d
        self.now = max(self.now, target)
        await asyncio.sleep(0)  # yield so concurrent tasks really interleave


def make(max_events: int, window: float) -> tuple[SlidingWindowLimiter, FakeClock]:
    clock = FakeClock()
    return SlidingWindowLimiter(max_events, window, clock=clock, sleep=clock.sleep), clock


async def test_allows_up_to_max_without_waiting() -> None:
    limiter, clock = make(3, 10.0)
    for _ in range(3):
        await limiter.acquire()
    assert clock.sleeps == []


async def test_fourth_call_waits_until_oldest_expires() -> None:
    limiter, clock = make(3, 10.0)
    for _ in range(3):
        await limiter.acquire()
    await limiter.acquire()
    assert clock.sleeps == [10.0]
    assert clock.now >= 10.0


async def test_never_exceeds_max_in_any_window() -> None:
    max_events, window = 45, 10.0
    limiter, clock = make(max_events, window)
    stamps: list[float] = []
    for _ in range(100):
        await limiter.acquire()
        stamps.append(clock.now)
    for t in stamps:
        assert sum(1 for s in stamps if t <= s < t + window) <= max_events


@pytest.mark.parametrize(("max_events", "window"), [(0, 10.0), (-1, 10.0), (3, 0.0), (3, -1.0)])
def test_rejects_invalid_arguments(max_events: int, window: float) -> None:
    with pytest.raises(ValueError, match="max_events|window"):
        SlidingWindowLimiter(max_events, window)


async def test_concurrent_callers_never_exceed_max_in_any_window() -> None:
    max_events, window = 45, 10.0
    limiter, clock = make(max_events, window)
    stamps: list[float] = []

    async def worker() -> None:
        for _ in range(25):
            await limiter.acquire()
            stamps.append(clock.now)

    await asyncio.gather(*(worker() for _ in range(4)))

    assert len(stamps) == 100
    for t in stamps:
        assert sum(1 for s in stamps if t <= s < t + window) <= max_events


async def test_concurrent_waiters_are_served_fifo_without_thundering_herd() -> None:
    limiter, clock = make(45, 10.0)
    order: list[int] = []

    async def caller(i: int) -> None:
        await limiter.acquire()
        order.append(i)

    await asyncio.gather(*(caller(i) for i in range(100)))

    assert order == list(range(100))
    # Only the waiter holding the lock sleeps: one sleep per full window (t=0 and t=10).
    assert clock.sleeps == [10.0, 10.0]
