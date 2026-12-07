import pytest
from notifications.config import Settings


def test_settings_defaults() -> None:
    s = Settings.from_env({})
    assert s == Settings(
        provider_url="http://localhost:3001",
        api_key="test-dev-2026",
        workers=4,
        rate_limit_max=45,
        rate_limit_window=10.0,
        max_attempts=5,
        backoff_base=0.5,
        backoff_cap=30.0,
        connect_timeout=2.0,
        read_timeout=5.0,
    )


def test_settings_from_env_overrides_defaults() -> None:
    s = Settings.from_env({"NOTIF_WORKERS": "2", "NOTIF_BACKOFF_CAP": "1.5"})
    assert s.workers == 2
    assert s.backoff_cap == 1.5
    assert s.rate_limit_max == 45


def test_settings_invalid_value_names_variable() -> None:
    with pytest.raises(ValueError, match="NOTIF_WORKERS"):
        Settings.from_env({"NOTIF_WORKERS": "many"})
