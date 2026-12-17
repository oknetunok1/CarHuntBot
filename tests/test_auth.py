from __future__ import annotations

import time
from urllib.parse import parse_qsl, urlencode

import pytest

from api import InitDataError, validate_init_data
from conftest import BOT_TOKEN, make_init_data


def test_valid_telegram_init_data_is_accepted() -> None:
    identity = validate_init_data(make_init_data(9001), BOT_TOKEN)
    assert identity.telegram_id == 9001
    assert identity.username == "p9001"
    assert identity.display_name == "Player9001"


def test_tampered_user_id_is_rejected() -> None:
    valid = make_init_data(9001)
    values = dict(parse_qsl(valid, keep_blank_values=True))
    values["user"] = values["user"].replace('"id":9001', '"id":9002')
    tampered = urlencode(values)
    with pytest.raises(InitDataError):
        validate_init_data(tampered, BOT_TOKEN)


def test_expired_init_data_is_rejected() -> None:
    old = make_init_data(9001, auth_date=int(time.time()) - 4000)
    with pytest.raises(InitDataError, match="expired"):
        validate_init_data(old, BOT_TOKEN, max_age_seconds=3600)


def test_future_auth_date_is_rejected() -> None:
    future = make_init_data(9001, auth_date=int(time.time()) + 120)
    with pytest.raises(InitDataError, match="future"):
        validate_init_data(future, BOT_TOKEN)


def test_duplicate_fields_are_rejected() -> None:
    valid = make_init_data(9001)
    with pytest.raises(InitDataError, match="duplicate"):
        validate_init_data(valid + "&auth_date=1", BOT_TOKEN)


def test_oversized_init_data_is_rejected() -> None:
    with pytest.raises(InitDataError, match="too_large"):
        validate_init_data("x" * 16_385, BOT_TOKEN)
