"""Ephemeral repository used only to preview participant 1 before team modules exist.

This is deliberately not a substitute for database/repository.py. It stores no
persistent data and never pretends that an image was recognised or queued.
Set APP_MODE=production as soon as participant 2's repository is available.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any


@dataclass(slots=True)
class DemoUser:
    id: int
    telegram_id: int
    username: str | None
    display_name: str
    created_at: str = ""


@dataclass(slots=True)
class DemoProfile:
    user: DemoUser
    total_points: int = 0
    capture_count: int = 0
    distinct_models: int = 0


@dataclass(slots=True)
class DemoPage:
    items: list[Any]
    total: int
    offset: int
    limit: int


class DemoRepository:
    """In-memory no-data repository for UI/bot smoke checks only."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._users_by_telegram: dict[int, DemoUser] = {}
        self._captures: dict[int, list[Any]] = {}

    def register_user(self, telegram_id: int, username: str | None, display_name: str) -> DemoUser:
        with self._lock:
            user = self._users_by_telegram.get(telegram_id)
            if user is None:
                user = DemoUser(
                    id=len(self._users_by_telegram) + 1,
                    telegram_id=telegram_id,
                    username=username,
                    display_name=display_name,
                )
                self._users_by_telegram[telegram_id] = user
                self._captures[user.id] = []
            else:
                user.username = username
                user.display_name = display_name
            return user

    def was_captured(
        self,
        user_id: int,
        photo_unique_id: str | None = None,
        photo_hash: str | None = None,
    ) -> bool:
        # There are no captures in demo mode; the arguments are accepted to
        # retain the exact repository contract.
        if not photo_unique_id and not photo_hash:
            raise ValueError("At least one photo identifier is required")
        return False

    def get_collection(self, user_id: int, limit: int = 1, offset: int = 0) -> DemoPage:
        rows = self._captures.get(user_id, [])
        return DemoPage(rows[offset : offset + limit], len(rows), offset, limit)

    def get_capture(self, user_id: int, capture_id: int) -> Any | None:
        return next(
            (
                item
                for item in self._captures.get(user_id, [])
                if getattr(item, "id", None) == capture_id
            ),
            None,
        )

    def get_profile(self, user_id: int) -> DemoProfile:
        user = next(
            (item for item in self._users_by_telegram.values() if item.id == user_id),
            DemoUser(user_id, user_id, None, "Игрок"),
        )
        rows = self._captures.get(user_id, [])
        return DemoProfile(
            user=user,
            total_points=sum(int(getattr(item, "points", 0)) for item in rows),
            capture_count=len(rows),
            distinct_models=len({getattr(item, "car_id", None) for item in rows}),
        )

    def get_leaderboard(self, limit: int = 10) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for user in self._users_by_telegram.values():
            captures = self._captures.get(user.id, [])
            rows.append(
                {
                    "user_id": user.id,
                    "display_name": user.display_name,
                    "username": user.username,
                    "total_points": sum(int(getattr(item, "points", 0)) for item in captures),
                }
            )
        rows.sort(key=lambda row: (-row["total_points"], row["user_id"]))
        return rows[:limit]

    def get_user_rank(self, user_id: int) -> int | None:
        rows = self.get_leaderboard(limit=max(1, len(self._users_by_telegram)))
        return next(
            (place for place, row in enumerate(rows, start=1) if row["user_id"] == user_id),
            None,
        )
