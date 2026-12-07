import asyncio
import logging
from collections.abc import Callable
from typing import Protocol, assert_never

from notifications.models import Notification, Status
from notifications.provider_client import (
    Delivered,
    Permanent,
    RateLimited,
    Retryable,
    SendResult,
)
from notifications.repository import NotificationRepository
from notifications.state import TERMINAL, transition

logger = logging.getLogger(__name__)

INTERNAL_ERROR = "internal error"


class Sender(Protocol):
    async def send(self, n: Notification) -> SendResult: ...


class Limiter(Protocol):
    async def acquire(self) -> None: ...


class Dispatcher:
    """Feeds queued notifications to the provider through a pool of workers.

    Invariant: a notification with `enqueued=True` is either in the queue, being
    handled by a worker, or waiting on a retry timer -- exactly one of them.
    """

    def __init__(
        self,
        repo: NotificationRepository,
        provider: Sender,
        limiter: Limiter,
        *,
        workers: int,
        max_attempts: int,
        backoff: Callable[[int], float],
        rate_limited_delay: Callable[[], float],
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._repo = repo
        self._provider = provider
        self._limiter = limiter
        self._workers = workers
        self._max_attempts = max_attempts
        self._backoff = backoff
        self._rate_limited_delay = rate_limited_delay
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._tasks: list[asyncio.Task[None]] = []
        self._timers: set[asyncio.TimerHandle] = set()
        self._started = False

    async def request_processing(self, id: str) -> Notification | None:
        """Enqueue `id` unless it is unknown, terminal or already enqueued. Never blocks."""
        n = await self._repo.get(id)
        if n is None:
            return None
        if n.status in TERMINAL or n.enqueued:
            return n
        # Dedupe relies on the repo returning the shared live object and on there being no
        # await between the check above and this flag: concurrent callers can't both enqueue.
        n.enqueued = True
        await self._repo.save(n)
        self._queue.put_nowait(id)
        return n

    def start(self) -> None:
        """Launch the workers. A dispatcher can be started only once."""
        if self._started:
            raise RuntimeError("dispatcher already started")
        self._started = True
        self._tasks = [
            asyncio.create_task(self._worker(), name=f"dispatcher-worker-{i}")
            for i in range(self._workers)
        ]

    async def stop(self) -> None:
        """Cancel retry timers and workers and wait for them. Safe to call twice.

        A stopped dispatcher is not meant to be restarted: in-flight sends and pending
        retries are dropped at shutdown, which is acceptable for the in-memory store.
        """
        for timer in self._timers:
            timer.cancel()
        self._timers.clear()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _worker(self) -> None:
        while True:
            id = await self._queue.get()
            try:
                await self._process(id)
            except Exception:
                logger.exception("unexpected error processing notification %s", id)
                await self._recover(id)

    async def _process(self, id: str) -> None:
        n = await self._repo.get(id)
        if n is None or n.status != Status.QUEUED:
            return
        await self._limiter.acquire()
        transition(n, Status.PROCESSING)
        await self._repo.save(n)

        result = await self._provider.send(n)
        match result:
            case Delivered(provider_id=provider_id):
                transition(n, Status.SENT)
                n.provider_id = provider_id
                n.enqueued = False
                await self._repo.save(n)
            case RateLimited():
                transition(n, Status.QUEUED)
                await self._repo.save(n)
                self._schedule(id, self._rate_limited_delay())
            case Retryable(reason=reason):
                await self._retry_or_fail(n, reason)
            case Permanent(reason=reason):
                await self._fail(n, reason)
            case _:
                assert_never(result)

    async def _recover(self, id: str) -> None:
        """Put a notification whose handling blew up back on track, never raising."""
        try:
            n = await self._repo.get(id)
            if n is None or n.status in TERMINAL:
                return
            if n.status == Status.QUEUED:
                # Failed before reaching the provider (e.g. in the limiter). It is no
                # longer in the queue, so it must go through the retry path too.
                transition(n, Status.PROCESSING)
            await self._retry_or_fail(n, INTERNAL_ERROR)
        except Exception:
            logger.exception("could not recover notification %s", id)

    async def _retry_or_fail(self, n: Notification, reason: str) -> None:
        """Retryable failure of a notification in PROCESSING: back off or give up."""
        n.attempts += 1
        n.last_error = reason
        if n.attempts >= self._max_attempts:
            await self._fail(n, reason)
            return
        transition(n, Status.QUEUED)
        await self._repo.save(n)
        delay = self._backoff(n.attempts)
        logger.debug(
            "retrying notification %s in %.2fs (attempt %d: %s)", n.id, delay, n.attempts, reason
        )
        self._schedule(n.id, delay)

    async def _fail(self, n: Notification, reason: str) -> None:
        transition(n, Status.FAILED)
        n.last_error = reason
        n.enqueued = False
        await self._repo.save(n)
        logger.warning("notification %s failed: %s", n.id, n.last_error)

    def _schedule(self, id: str, delay: float) -> None:
        loop = asyncio.get_running_loop()

        def requeue() -> None:
            self._timers.discard(handle)
            self._queue.put_nowait(id)

        handle = loop.call_later(delay, requeue)
        self._timers.add(handle)
