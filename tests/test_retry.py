import pytest
from notifications.retry import backoff_delay, rate_limited_delay


def test_backoff_grows_and_is_capped() -> None:
    def delay(attempt: int) -> float:
        return backoff_delay(attempt, base=0.5, cap=30.0, rng=lambda: 1.0)

    assert delay(1) == 0.5
    assert delay(2) == 1.0
    assert delay(3) == 2.0
    assert delay(10) == 30.0


def test_backoff_full_jitter_lower_bound() -> None:
    for attempt in (1, 2, 5, 50):
        assert backoff_delay(attempt, base=0.5, cap=30.0, rng=lambda: 0.0) == 0.0


def test_backoff_huge_attempt_does_not_overflow() -> None:
    assert backoff_delay(10_000, base=0.5, cap=30.0, rng=lambda: 0.5) == 15.0


def test_backoff_rejects_attempt_below_one() -> None:
    with pytest.raises(ValueError, match="attempt"):
        backoff_delay(0, base=0.5, cap=30.0)


def test_rate_limited_delay_range() -> None:
    assert rate_limited_delay(rng=lambda: 0.0) == 1.0
    assert rate_limited_delay(rng=lambda: 0.999) < 2.0
