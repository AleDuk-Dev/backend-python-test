import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from typing import Any

ENV_PREFIX = "NOTIF_"


@dataclass(frozen=True)
class Settings:
    provider_url: str = "http://localhost:3001"
    api_key: str = "test-dev-2026"
    workers: int = 4
    rate_limit_max: int = 45
    rate_limit_window: float = 10.0
    max_attempts: int = 5
    backoff_base: float = 0.5
    backoff_cap: float = 30.0
    connect_timeout: float = 2.0
    read_timeout: float = 5.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        """Build settings from NOTIF_* variables, failing fast on unparseable values."""
        converters: dict[type, Callable[[str], Any]] = {int: int, float: float, str: str}
        values: dict[str, Any] = {}
        for f in fields(cls):
            name = ENV_PREFIX + f.name.upper()
            raw = env.get(name)
            if raw is None:
                continue
            try:
                values[f.name] = converters[type(f.default)](raw)
            except ValueError:
                raise ValueError(f"invalid value for {name}: {raw!r}") from None
        return cls(**values)
