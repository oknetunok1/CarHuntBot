from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import pytest

from config import Settings

BOT_TOKEN = "123456789:test-token-for-unit-tests"


def make_init_data(
    telegram_id: int,
    *,
    auth_date: int | None = None,
    token: str = BOT_TOKEN,
) -> str:
    values = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAEAA-test-query",
        "user": json.dumps(
            {
                "id": telegram_id,
                "first_name": f"Player{telegram_id}",
                "username": f"p{telegram_id}",
            },
            separators=(",", ":"),
        ),
    }
    data_check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


@dataclass
class User:
    id: int
    telegram_id: int
    username: str | None
    display_name: str


@dataclass
class Capture:
    id: int
    car_id: int
    brand: str
    model: str
    generation: str | None
    price_usd: int
    rarity: str
    points: int
    photo_file_id: str
    created_at: str


@dataclass
class Profile:
    user: User
    total_points: int
    capture_count: int
    distinct_models: int


@dataclass
class CollectionPage:
    items: list[Capture]
    total: int
    offset: int
    limit: int


class FakeRepository:
    def __init__(self) -> None:
        self.users: dict[int, User] = {}
        self.captures: dict[int, list[Capture]] = {}
        self.users[1] = User(1, 101, "p101", "Player 101")
        self.users[2] = User(2, 202, "p202", "Player 202")
        self.captures[1] = [
            Capture(
                11,
                1,
                "Porsche",
                "911 Turbo S",
                "992",
                230000,
                "epic",
                150,
                "file-own",
                "2026-12-15T10:00:00.000Z",
            ),
            Capture(
                12,
                2,
                "Bugatti",
                "Veyron",
                None,
                1900000,
                "legendary",
                300,
                "file-own-2",
                "2026-12-15T11:00:00.000Z",
            ),
        ]
        self.captures[2] = [
            Capture(
                21,
                3,
                "Ferrari",
                "F8 Tributo",
                None,
                280000,
                "epic",
                150,
                "file-other",
                "2026-12-15T12:00:00.000Z",
            )
        ]

    def register_user(self, telegram_id: int, username: str | None, display_name: str) -> User:
        user = next(
            (item for item in self.users.values() if item.telegram_id == telegram_id),
            None,
        )
        if user is None:
            internal_id = max(self.users, default=0) + 1
            user = User(internal_id, telegram_id, username, display_name)
            self.users[internal_id] = user
        user.username = username
        user.display_name = display_name
        return user

    def get_collection(self, user_id: int, limit: int = 1, offset: int = 0) -> CollectionPage:
        rows = self.captures.get(user_id, [])
        return CollectionPage(rows[offset : offset + limit], len(rows), offset, limit)

    def get_profile(self, user_id: int) -> Profile:
        user = next(
            (u for u in self.users.values() if u.id == user_id),
            User(user_id, user_id, None, "Player"),
        )
        rows = self.captures.get(user_id, [])
        return Profile(
            user,
            sum(row.points for row in rows),
            len(rows),
            len({row.car_id for row in rows}),
        )

    def get_leaderboard(self, limit: int = 10) -> list[dict]:
        rows = []
        for user_id, captures in self.captures.items():
            user = next((u for u in self.users.values() if u.id == user_id), None)
            rows.append(
                {
                    "user_id": user_id,
                    "display_name": user.display_name if user else f"Player {user_id}",
                    "username": user.username if user else None,
                    "total_points": sum(c.points for c in captures),
                }
            )
        rows.sort(key=lambda row: (-row["total_points"], row["user_id"]))
        return rows[:limit]

    def get_user_rank(self, user_id: int) -> int | None:
        rows = []
        for user in self.users.values():
            captures = self.captures.get(user.id, [])
            rows.append((user.id, sum(c.points for c in captures)))
        rows.sort(key=lambda row: (-row[1], row[0]))
        return next(
            (
                place
                for place, (candidate_id, _points) in enumerate(rows, start=1)
                if candidate_id == user_id
            ),
            None,
        )


@pytest.fixture
def fake_repository() -> FakeRepository:
    return FakeRepository()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        telegram_bot_token=BOT_TOKEN,
        mini_app_url="https://car-hunt.example",
        bot_username="car_hunt_test_bot",
        init_data_max_age_seconds=3600,
        db_path=":memory:",
        log_level="CRITICAL",
    )
