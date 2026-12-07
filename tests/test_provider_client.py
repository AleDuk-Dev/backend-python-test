import json
from collections.abc import Callable

import httpx
import pytest
from notifications.config import Settings
from notifications.models import Notification
from notifications.provider_client import (
    Delivered,
    Permanent,
    ProviderClient,
    RateLimited,
    Retryable,
    SendResult,
)


def make_notification() -> Notification:
    return Notification.new("user@example.com", "hello", "email")


async def send_with(
    handler: Callable[[httpx.Request], httpx.Response], n: Notification
) -> SendResult:
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(base_url="http://provider", transport=transport) as http:
        return await ProviderClient(http, "test-dev-2026").send(n)


async def test_sends_expected_request() -> None:
    n = make_notification()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"status": "delivered", "provider_id": "p-1"})

    await send_with(handler, n)

    (request,) = captured
    assert request.method == "POST"
    assert request.url.path == "/v1/notify"
    assert request.headers["X-API-Key"] == "test-dev-2026"
    assert request.url.params["trace_id"] == n.id
    assert json.loads(request.content) == {
        "to": "user@example.com",
        "message": "hello",
        "type": "email",
    }


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            httpx.Response(200, json={"status": "delivered", "provider_id": "p-1234"}),
            Delivered("p-1234"),
        ),
        (httpx.Response(200, content=b"not json"), Delivered(None)),
        (httpx.Response(200, json=["x"]), Delivered(None)),
        (httpx.Response(200, json={"provider_id": 7}), Delivered(None)),
        (httpx.Response(202, json={}), Delivered(None)),
        (httpx.Response(429), RateLimited()),
        (httpx.Response(500), Retryable("http 500")),
        (httpx.Response(502), Retryable("http 502")),
        (httpx.Response(503), Retryable("http 503")),
        (httpx.Response(408), Retryable("http 408")),
        (httpx.Response(401), Permanent("http 401")),
        (httpx.Response(403), Permanent("http 403")),
        (httpx.Response(404), Permanent("http 404")),
        (httpx.Response(422), Permanent("http 422")),
        (httpx.Response(302), Permanent("http 302")),
    ],
)
async def test_classification(response: httpx.Response, expected: SendResult) -> None:
    result = await send_with(lambda request: response, make_notification())
    assert result == expected


async def test_timeout_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert await send_with(handler, make_notification()) == Retryable(reason="timeout")


async def test_network_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert await send_with(handler, make_notification()) == Retryable("network error")


def test_settings_defaults() -> None:
    s = Settings.from_env({})
    assert s == Settings(
        provider_url="http://localhost:3001",
        api_key="test-dev-2026",
        workers=4,
        rate_limit_max=45,
        rate_limit_window=10.0,
        max_attempts=5,
        backoff_base=0.5,
        backoff_cap=30.0,
        connect_timeout=2.0,
        read_timeout=5.0,
    )


def test_settings_from_env_overrides_defaults() -> None:
    s = Settings.from_env({"NOTIF_WORKERS": "2", "NOTIF_BACKOFF_CAP": "1.5"})
    assert s.workers == 2
    assert s.backoff_cap == 1.5
    assert s.rate_limit_max == 45


def test_settings_invalid_value_names_variable() -> None:
    with pytest.raises(ValueError, match="NOTIF_WORKERS"):
        Settings.from_env({"NOTIF_WORKERS": "many"})
