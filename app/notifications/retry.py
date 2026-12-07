import random
from collections.abc import Callable

_MAX_EXPONENT = 64


def backoff_delay(
    attempt: int,
    *,
    base: float,
    cap: float,
    rng: Callable[[], float] = random.random,
) -> float:
    """Exponential backoff with full jitter; `attempt` is 1-based."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    exponent = min(attempt - 1, _MAX_EXPONENT)
    return rng() * min(cap, base * 2.0**exponent)


def rate_limited_delay(rng: Callable[[], float] = random.random) -> float:
    """Delay in [1.0, 2.0) before retrying after a provider 429."""
    return 1.0 + rng()
