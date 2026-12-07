from dataclasses import dataclass

import httpx

from notifications.models import Notification


@dataclass(frozen=True)
class Delivered:
    provider_id: str | None


@dataclass(frozen=True)
class RateLimited:
    pass


@dataclass(frozen=True)
class Retryable:
    reason: str


@dataclass(frozen=True)
class Permanent:
    reason: str


SendResult = Delivered | RateLimited | Retryable | Permanent


class ProviderClient:
    def __init__(self, http: httpx.AsyncClient, api_key: str) -> None:
        self._http = http
        self._api_key = api_key

    async def send(self, n: Notification) -> SendResult:
        try:
            response = await self._http.post(
                "/v1/notify",
                params={"trace_id": n.id},
                headers={"X-API-Key": self._api_key},
                json={"to": n.to, "message": n.message, "type": n.type},
            )
        except httpx.TimeoutException:
            return Retryable("timeout")
        except httpx.TransportError:
            return Retryable("network error")
        return _classify(response)


def _classify(response: httpx.Response) -> SendResult:
    status = response.status_code
    if 200 <= status < 300:
        # Any 2xx means the provider accepted it; re-sending would duplicate.
        return Delivered(_provider_id(response))
    if status == 429:
        return RateLimited()
    if status == 408 or status >= 500:
        return Retryable(f"http {status}")
    return Permanent(f"http {status}")


def _provider_id(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, dict):
        provider_id = body.get("provider_id")
        if isinstance(provider_id, str):
            return provider_id
    return None
