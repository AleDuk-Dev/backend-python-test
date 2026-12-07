from notifications.models import Notification
from notifications.repository import InMemoryRepository, NotificationRepository


async def test_add_then_get_returns_same_notification() -> None:
    repo = InMemoryRepository()
    n = Notification.new("a@b.com", "hi", "email")

    await repo.add(n)

    assert await repo.get(n.id) is n


async def test_get_unknown_id_returns_none() -> None:
    repo = InMemoryRepository()

    assert await repo.get("missing") is None


async def test_save_persists_changes() -> None:
    repo = InMemoryRepository()
    n = Notification.new("a@b.com", "hi", "email")
    await repo.add(n)

    n.attempts = 2
    await repo.save(n)

    stored = await repo.get(n.id)
    assert stored is not None
    assert stored.attempts == 2


def test_in_memory_repository_satisfies_protocol() -> None:
    repo: NotificationRepository = InMemoryRepository()

    assert repo is not None
