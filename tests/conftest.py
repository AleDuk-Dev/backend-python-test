import asyncio

from notifications.models import Notification, Status
from notifications.repository import NotificationRepository


async def wait_for_status(
    repo: NotificationRepository, id: str, status: Status, timeout: float = 2.0
) -> Notification:
    """Poll the repository until notification `id` reaches `status`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last_seen: Status | None = None
    while True:
        n = await repo.get(id)
        if n is not None:
            last_seen = n.status
            if n.status == status:
                return n
        if loop.time() >= deadline:
            raise AssertionError(
                f"notification {id} did not reach {status} within {timeout}s "
                f"(last seen: {last_seen})"
            )
        await asyncio.sleep(0.01)
