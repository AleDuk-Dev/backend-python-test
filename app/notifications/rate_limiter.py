import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class SlidingWindowLimiter:
    """Allows at most `max_events` acquisitions in any rolling `window` seconds."""

    def __init__(
        self,
        max_events: int,
        window: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_events < 1:
            raise ValueError("max_events must be >= 1")
        if window <= 0:
            raise ValueError("window must be > 0")
        self._max_events = max_events
        self._window = window
        self._clock = clock
        self._sleep = sleep
        self._events: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        # The lock makes waiters FIFO and avoids a thundering herd.
        async with self._lock:
            while True:
                now = self._clock()
                while self._events and self._events[0] <= now - self._window:
                    self._events.popleft()
                if len(self._events) < self._max_events:
                    self._events.append(now)
                    return
                await self._sleep(self._events[0] + self._window - now)
