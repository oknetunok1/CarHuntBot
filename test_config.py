from __future__ import annotations

import pytest

from config import Settings, validate_bot_token


def test_mini_app_is_enabled_only_for_https(settings) -> None:
    assert settings.mini_app_enabled is True
    local_http = Settings(
        settings.telegram_bot_token,
        "http://127.0.0.1:8000",
        settings.bot_username,
        settings.init_data_max_age_seconds,
        settings.db_path,
        settings.log_level,
    )
    assert local_http.mini_app_enabled is False


def test_demo_mode_is_explicit(settings) -> None:
    demo = Settings(
        settings.telegram_bot_token,
        settings.mini_app_url,
        settings.bot_username,
        settings.init_data_max_age_seconds,
        settings.db_path,
        settings.log_level,
        "demo",
    )
    assert demo.demo_mode is True
    assert settings.demo_mode is False


def test_token_validation_rejects_example_placeholder(settings) -> None:
    invalid = Settings(
        "PUT_NEW_BOTFATHER_TOKEN_HERE",
        settings.mini_app_url,
        settings.bot_username,
        settings.init_data_max_age_seconds,
        settings.db_path,
        settings.log_level,
    )
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN"):
        validate_bot_token(invalid)
