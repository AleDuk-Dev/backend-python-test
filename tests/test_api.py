import asyncio
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from main import create_app
from notifications.config import Settings

VALID_BODY = {"to": "a@b.c", "message": "hi", "type": "email"}
VALID_STATUSES = {"queued", "processing", "sent", "failed"}

SETTINGS = Settings(workers=2, backoff_base=0.001, backoff_cap=0.01, max_attempts=3)


def ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": "prov-1"})


def error_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(500)


async def slow_handler(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(1)
    return httpx.Response(200, json={"id": "prov-1"})


def make_client(handler: Callable[[httpx.Request], Any]) -> TestClient:
    app = create_app(SETTINGS, provider_transport=httpx.MockTransport(handler))
    return TestClient(app)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client(ok_handler) as c:
        yield c


def create(client: TestClient) -> str:
    response = client.post("/v1/requests", json=VALID_BODY)
    assert response.status_code == 201
    return str(response.json()["id"])


def wait_for_sent(client: TestClient, id: str, timeout: float = 2.0) -> None:
    deadline = time.perf_counter() + timeout
    status = None
    while time.perf_counter() < deadline:
        status = client.get(f"/v1/requests/{id}").json()["status"]
        if status == "sent":
            return
        time.sleep(0.01)
    raise AssertionError(f"not sent within {timeout}s (last status: {status})")


def test_create_returns_201_with_id(client: TestClient) -> None:
    response = client.post("/v1/requests", json=VALID_BODY)
    assert response.status_code == 201
    assert response.json()["id"]


def test_get_new_request_is_queued(client: TestClient) -> None:
    id = create(client)
    response = client.get(f"/v1/requests/{id}")
    assert response.status_code == 200
    assert response.json() == {"id": id, "status": "queued"}


def test_process_returns_202_and_eventually_sent(client: TestClient) -> None:
    id = create(client)
    response = client.post(f"/v1/requests/{id}/process")
    assert response.status_code == 202
    assert response.json()["id"] == id
    wait_for_sent(client, id)


def test_process_terminal_returns_200(client: TestClient) -> None:
    id = create(client)
    client.post(f"/v1/requests/{id}/process")
    wait_for_sent(client, id)
    response = client.post(f"/v1/requests/{id}/process")
    assert response.status_code == 200
    assert response.json() == {"id": id, "status": "sent"}


def test_process_unknown_returns_404(client: TestClient) -> None:
    response = client.post("/v1/requests/nope/process")
    assert response.status_code == 404
    assert response.json() == {"detail": "notification not found"}


def test_get_unknown_returns_404(client: TestClient) -> None:
    response = client.get("/v1/requests/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "notification not found"}


@pytest.mark.parametrize(
    "content",
    [
        '{"to": "a@b.c", "message": "hi", "type": "fax"}',
        '{"to": "", "message": "hi", "type": "email"}',
        '{"to": "a@b.c", "type": "email"}',
        "{not json",
    ],
    ids=["bad-type", "empty-to", "missing-message", "broken-json"],
)
def test_invalid_body_returns_422(client: TestClient, content: str) -> None:
    response = client.post(
        "/v1/requests", content=content, headers={"content-type": "application/json"}
    )
    assert response.status_code == 422


def test_process_does_not_wait_for_provider() -> None:
    with make_client(slow_handler) as client:
        id = create(client)
        start = time.perf_counter()
        response = client.post(f"/v1/requests/{id}/process")
        elapsed = time.perf_counter() - start
    assert response.status_code == 202
    assert elapsed < 0.2


def test_provider_errors_never_surface_to_client() -> None:
    with make_client(error_handler) as client:
        id = create(client)
        assert client.post(f"/v1/requests/{id}/process").status_code == 202
        deadline = time.perf_counter() + 2.0
        status = None
        while status != "failed" and time.perf_counter() < deadline:
            response = client.get(f"/v1/requests/{id}")
            assert response.status_code == 200
            status = response.json()["status"]
            assert status in VALID_STATUSES
            time.sleep(0.02)
        assert status == "failed"


def test_unhandled_exception_returns_500_internal_error() -> None:
    app = create_app(SETTINGS, provider_transport=httpx.MockTransport(ok_handler))

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}
