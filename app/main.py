import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from notifications.api import router
from notifications.config import Settings
from notifications.dispatcher import Dispatcher
from notifications.provider_client import ProviderClient
from notifications.rate_limiter import SlidingWindowLimiter
from notifications.repository import InMemoryRepository
from notifications.retry import backoff_delay, rate_limited_delay

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    provider_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        client = httpx.AsyncClient(
            base_url=settings.provider_url,
            timeout=httpx.Timeout(settings.read_timeout, connect=settings.connect_timeout),
            transport=provider_transport,
        )
        repo = InMemoryRepository()
        dispatcher = Dispatcher(
            repo,
            ProviderClient(client, settings.api_key),
            SlidingWindowLimiter(settings.rate_limit_max, settings.rate_limit_window),
            workers=settings.workers,
            max_attempts=settings.max_attempts,
            backoff=partial(backoff_delay, base=settings.backoff_base, cap=settings.backoff_cap),
            rate_limited_delay=rate_limited_delay,
        )
        app.state.repo = repo
        app.state.dispatcher = dispatcher
        dispatcher.start()
        try:
            yield
        finally:
            await dispatcher.stop()
            await client.aclose()

    app = FastAPI(title="Notification Service (Technical Test)", lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    return app


app = create_app()
