from notifications.models import Notification, Status

ALLOWED: dict[Status, frozenset[Status]] = {
    Status.QUEUED: frozenset({Status.PROCESSING}),
    Status.PROCESSING: frozenset({Status.SENT, Status.FAILED, Status.QUEUED}),
    Status.SENT: frozenset(),
    Status.FAILED: frozenset(),
}

TERMINAL: frozenset[Status] = frozenset({Status.SENT, Status.FAILED})


class InvalidTransition(Exception):
    pass


def transition(n: Notification, to: Status) -> None:
    if to not in ALLOWED[n.status]:
        raise InvalidTransition(f"cannot transition from {n.status} to {to}")
    n.status = to
