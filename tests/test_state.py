import pytest
from notifications.models import Notification, Status
from notifications.state import InvalidTransition, transition


def _make(status: Status) -> Notification:
    n = Notification.new("a@b.com", "hi", "email")
    n.status = status
    return n


@pytest.mark.parametrize(
    ("start", "to"),
    [
        (Status.QUEUED, Status.PROCESSING),
        (Status.PROCESSING, Status.SENT),
        (Status.PROCESSING, Status.FAILED),
        (Status.PROCESSING, Status.QUEUED),
    ],
)
def test_valid_transitions(start: Status, to: Status) -> None:
    n = _make(start)
    transition(n, to)
    assert n.status == to


@pytest.mark.parametrize(
    ("start", "to"),
    [
        (Status.QUEUED, Status.SENT),
        (Status.QUEUED, Status.FAILED),
        (Status.SENT, Status.QUEUED),
        (Status.SENT, Status.PROCESSING),
        (Status.FAILED, Status.QUEUED),
        (Status.FAILED, Status.PROCESSING),
    ],
)
def test_invalid_transitions_raise(start: Status, to: Status) -> None:
    n = _make(start)
    with pytest.raises(InvalidTransition):
        transition(n, to)
    assert n.status == start


def test_new_notification_starts_queued_with_unique_id() -> None:
    a = Notification.new("a@b.com", "hi", "email")
    b = Notification.new("a@b.com", "hi", "email")
    assert a.id != b.id
    assert a.status is Status.QUEUED
    assert a.attempts == 0
