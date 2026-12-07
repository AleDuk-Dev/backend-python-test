import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from conftest import wait_for_status
from notifications.dispatcher import Dispatcher
from notifications.models import Notification, Status
from notifications.provider_client import (
    Delivered,
    Permanent,
    RateLimited,
    Retryable,
    SendResult,
)
from notifications.repository import InMemoryRepository


class FakeProvider:
    """Returns (or raises) the scripted outcomes in order; delivers once exhausted."""

    def __init__(self, outcomes: list[SendResult | Exception] | None = None) -> None:
        self._outcomes = list(outcomes or [])
        self.calls: list[str] = []

    async def send(self, n: Notification) -> SendResult:
        self.calls.append(n.id)
        outcome = self._outcomes.pop(0) if self._outcomes else Delivered("p-default")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class NoopLimiter:
    def __init__(self) -> None:
        self.acquired = 0

    async def acquire(self) -> None:
        self.acquired += 1


Factory = Callable[..., Dispatcher]


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository()


@pytest.fixture
async def make_dispatcher(repo: InMemoryRepository) -> AsyncIterator[Factory]:
    started: list[Dispatcher] = []

    def factory(
        provider: FakeProvider,
        *,
        limiter: NoopLimiter | None = None,
        workers: int = 2,
        max_attempts: int = 5,
        backoff: Callable[[int], float] = lambda attempt: 0.0,
    ) -> Dispatcher:
        dispatcher = Dispatcher(
            repo,
            provider,
            limiter or NoopLimiter(),
            workers=workers,
            max_attempts=max_attempts,
            backoff=backoff,
            rate_limited_delay=lambda: 0.0,
        )
        dispatcher.start()
        started.append(dispatcher)
        return dispatcher

    try:
        yield factory
    finally:
        for dispatcher in started:
            await dispatcher.stop()


def unstarted_dispatcher(repo: InMemoryRepository, provider: FakeProvider) -> Dispatcher:
    return Dispatcher(
        repo,
        provider,
        NoopLimiter(),
        workers=1,
        max_attempts=5,
        backoff=lambda attempt: 0.0,
        rate_limited_delay=lambda: 0.0,
    )


async def wait_for_pending_retry(dispatcher: Dispatcher) -> None:
    for _ in range(100):
        if dispatcher._timers:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("no retry was scheduled")


async def submit(repo: InMemoryRepository, dispatcher: Dispatcher) -> str:
    n = Notification.new("user@example.com", "hello", "email")
    await repo.add(n)
    await dispatcher.request_processing(n.id)
    return n.id


async def test_delivered_ends_sent(repo: InMemoryRepository, make_dispatcher: Factory) -> None:
    dispatcher = make_dispatcher(FakeProvider([Delivered("p-1")]))
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.SENT)

    assert n.provider_id == "p-1"
    assert n.enqueued is False


async def test_retryable_then_delivered_ends_sent(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([Retryable("http 500"), Retryable("timeout"), Delivered("p-1")])
    dispatcher = make_dispatcher(provider)
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.SENT)

    assert n.attempts == 2
    assert len(provider.calls) == 3


async def test_exhausting_attempts_ends_failed(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([Retryable("http 503")] * 5)
    dispatcher = make_dispatcher(provider, max_attempts=5)
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.FAILED)

    assert n.attempts == 5
    assert n.last_error == "http 503"
    assert n.enqueued is False
    assert len(provider.calls) == 5


async def test_rate_limited_does_not_consume_attempts(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([RateLimited()] * 10 + [Delivered("p-1")])
    dispatcher = make_dispatcher(provider, max_attempts=5)
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.SENT)

    assert n.attempts == 0
    assert len(provider.calls) == 11


async def test_permanent_fails_immediately(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([Permanent("http 400")])
    dispatcher = make_dispatcher(provider)
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.FAILED)

    assert n.last_error == "http 400"
    assert n.enqueued is False
    assert len(provider.calls) == 1


async def test_double_request_processing_enqueues_once(repo: InMemoryRepository) -> None:
    dispatcher = unstarted_dispatcher(repo, FakeProvider())
    n = Notification.new("user@example.com", "hello", "email")
    await repo.add(n)

    await asyncio.gather(dispatcher.request_processing(n.id), dispatcher.request_processing(n.id))

    assert dispatcher._queue.qsize() == 1
    assert n.enqueued is True


async def test_request_processing_while_retry_pending_is_noop(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([Retryable("http 500")])
    dispatcher = make_dispatcher(provider, backoff=lambda attempt: 60.0)
    id = await submit(repo, dispatcher)
    await wait_for_pending_retry(dispatcher)

    returned = await dispatcher.request_processing(id)

    assert returned is not None
    assert returned.status == Status.QUEUED
    assert returned.enqueued is True
    assert dispatcher._queue.qsize() == 0
    assert len(provider.calls) == 1


async def test_request_processing_on_terminal_is_noop(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([Delivered("p-1")])
    dispatcher = make_dispatcher(provider)
    id = await submit(repo, dispatcher)
    await wait_for_status(repo, id, Status.SENT)

    returned = await dispatcher.request_processing(id)

    assert dispatcher._queue.qsize() == 0
    assert returned is not None
    assert returned.status == Status.SENT
    assert returned.enqueued is False
    assert len(provider.calls) == 1


async def test_request_processing_unknown_id_returns_none(make_dispatcher: Factory) -> None:
    dispatcher = make_dispatcher(FakeProvider())

    assert await dispatcher.request_processing("does-not-exist") is None


async def test_worker_survives_unexpected_exception(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    provider = FakeProvider([RuntimeError("boom"), Delivered("p-1"), Delivered("p-2")])
    dispatcher = make_dispatcher(provider, workers=1)
    first = await submit(repo, dispatcher)

    n = await wait_for_status(repo, first, Status.SENT)
    assert n.attempts == 1
    assert n.last_error == "internal error"

    second = await submit(repo, dispatcher)
    m = await wait_for_status(repo, second, Status.SENT)
    assert m.provider_id == "p-2"


async def test_exception_before_processing_is_retried(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    class FlakyLimiter(NoopLimiter):
        async def acquire(self) -> None:
            await super().acquire()
            if self.acquired == 1:
                raise RuntimeError("limiter broke")

    provider = FakeProvider([Delivered("p-1")])
    dispatcher = make_dispatcher(provider, limiter=FlakyLimiter(), workers=1)
    id = await submit(repo, dispatcher)

    n = await wait_for_status(repo, id, Status.SENT)

    assert n.attempts == 1
    assert len(provider.calls) == 1


async def test_limiter_is_awaited_before_each_send(
    repo: InMemoryRepository, make_dispatcher: Factory
) -> None:
    limiter = NoopLimiter()
    provider = FakeProvider([RateLimited(), Retryable("http 500"), Delivered("p-1")])
    dispatcher = make_dispatcher(provider, limiter=limiter)
    id = await submit(repo, dispatcher)

    await wait_for_status(repo, id, Status.SENT)

    assert len(provider.calls) == 3
    assert limiter.acquired == len(provider.calls)


async def test_stop_is_clean(repo: InMemoryRepository) -> None:
    provider = FakeProvider([Retryable("http 500")])
    dispatcher = Dispatcher(
        repo,
        provider,
        NoopLimiter(),
        workers=2,
        max_attempts=5,
        backoff=lambda attempt: 60.0,
        rate_limited_delay=lambda: 0.0,
    )
    dispatcher.start()
    tasks = list(dispatcher._tasks)
    id = await submit(repo, dispatcher)
    await wait_for_pending_retry(dispatcher)
    timers = list(dispatcher._timers)
    assert len(timers) == 1
    n = await repo.get(id)
    assert n is not None and n.status == Status.QUEUED and n.attempts == 1

    await dispatcher.stop()
    await dispatcher.stop()  # idempotent

    assert all(t.cancelled() for t in timers)
    assert not dispatcher._timers
    assert all(task.done() for task in tasks)


async def test_start_after_stop_raises(repo: InMemoryRepository) -> None:
    dispatcher = unstarted_dispatcher(repo, FakeProvider())
    dispatcher.start()
    await dispatcher.stop()

    with pytest.raises(RuntimeError):
        dispatcher.start()
