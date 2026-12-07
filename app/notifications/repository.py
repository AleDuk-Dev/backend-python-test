from typing import Protocol

from notifications.models import Notification


class NotificationRepository(Protocol):
    async def add(self, n: Notification) -> None: ...

    async def get(self, id: str) -> Notification | None: ...

    async def save(self, n: Notification) -> None: ...


class InMemoryRepository:
    def __init__(self) -> None:
        self._items: dict[str, Notification] = {}

    async def add(self, n: Notification) -> None:
        self._items[n.id] = n

    async def get(self, id: str) -> Notification | None:
        return self._items.get(id)

    async def save(self, n: Notification) -> None:
        self._items[n.id] = n
