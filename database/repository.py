"""Репозиторий SQLite (контракты участника №2, раздел 4 ТЗ v2.0).

Методы синхронные: вызывать через asyncio.to_thread. Каждая операция
открывает своё соединение. Начисление (save_capture) выполняется в одной
write-транзакции BEGIN IMMEDIATE; UNIQUE-ограничения остаются страховкой
от гонки, при конфликте результат перечитывается.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from database.connection import init_db, read_connection, utc_now_iso, write_transaction
from game.scoring import calculate_reward
from shared.schemas import (
    COMPLETED_OUTCOME_CODES,
    FAILED_OUTCOME_CODES,
    CaptureView,
    Car,
    CollectionPage,
    LeaderboardRow,
    Outcome,
    Profile,
    RecognitionTaskV1,
    Reward,
    TaskState,
    User,
)

MAX_PAGE_LIMIT = 50
MAX_LEADERBOARD_LIMIT = 100
MAX_UNPUBLISHED_LIMIT = 100
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_NOTIFICATION_STATES = ("pending", "sent", "abandoned")
_FINISH_CODES = (
    tuple(c for c in COMPLETED_OUTCOME_CODES if c != "found") + FAILED_OUTCOME_CODES
)

_CAPTURE_SELECT = """
    SELECT c.id, c.car_id, cars.brand, cars.model, cars.generation, c.price_usd,
           c.rarity, c.points, c.photo_file_id, c.created_at, c.total_points_after
    FROM captures c JOIN cars ON cars.id = c.car_id
"""


class TaskNotFoundError(LookupError):
    pass


class UserNotFoundError(LookupError):
    pass


class CarNotFoundError(LookupError):
    pass


def _check_int(name: str, value: Any, *, minimum: int | None = None) -> int:
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError(
            f"{name} must be an int" + (f" >= {minimum}" if minimum is not None else "")
        )
    return value


def _check_text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


class SqliteRepository:
    def __init__(self, db_path: str | Path) -> None:
        self._db = str(db_path)

    def initialize(self) -> None:
        init_db(self._db)

    # --- пользователи ------------------------------------------------------

    def register_user(
        self, telegram_id: int, username: str | None, display_name: str
    ) -> User:
        _check_int("telegram_id", telegram_id)
        name = _check_text("display_name", display_name).strip()
        uname = (
            username.strip() if isinstance(username, str) and username.strip() else None
        )
        with write_transaction(self._db) as conn:
            conn.execute(
                """INSERT INTO users (telegram_id, username, display_name, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (telegram_id) DO UPDATE
                   SET username = excluded.username, display_name = excluded.display_name""",
                (telegram_id, uname, name, utc_now_iso()),
            )
            row = conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
        return _user(row)

    def was_captured(
        self,
        user_id: int,
        photo_unique_id: str | None = None,
        photo_hash: str | None = None,
    ) -> bool:
        _check_int("user_id", user_id, minimum=1)
        if photo_unique_id is None and photo_hash is None:
            raise ValueError("photo_unique_id or photo_hash is required")
        with read_connection(self._db) as conn:
            return _capture_exists(conn, user_id, photo_unique_id, photo_hash)

    # --- задачи ------------------------------------------------------------

    def create_task(
        self,
        user_id: int,
        chat_id: int,
        telegram_message_id: int,
        photo_file_id: str,
        photo_unique_id: str,
    ) -> TaskState:
        _check_int("user_id", user_id, minimum=1)
        _check_int("chat_id", chat_id)
        _check_int("telegram_message_id", telegram_message_id)
        if chat_id == 0:
            raise ValueError("chat_id must be non-zero")
        _check_text("photo_file_id", photo_file_id)
        _check_text("photo_unique_id", photo_unique_id)
        with write_transaction(self._db) as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE chat_id = ? AND telegram_message_id = ?",
                (chat_id, telegram_message_id),
            ).fetchone()
            if row is None:
                now = utc_now_iso()
                task_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO tasks (task_id, user_id, chat_id, telegram_message_id,
                           photo_file_id, photo_unique_id, status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                    (task_id, user_id, chat_id, telegram_message_id,
                     photo_file_id, photo_unique_id, now, now),
                )  # fmt: skip
                row = _task_row(conn, task_id)
        return _task_state(row)

    def get_task(self, task_id: str) -> TaskState | None:
        with read_connection(self._db) as conn:
            row = _task_row(conn, task_id, required=False)
        return _task_state(row) if row is not None else None

    def mark_published(self, task_id: str) -> None:
        with write_transaction(self._db) as conn:
            _task_row(conn, task_id)
            now = utc_now_iso()
            conn.execute(
                """UPDATE tasks SET published_at = COALESCE(published_at, ?), updated_at = ?
                   WHERE task_id = ?""",
                (now, now, task_id),
            )

    def list_unpublished_tasks(self, limit: int = 20) -> list[TaskState]:
        _check_int("limit", limit, minimum=1)
        limit = min(limit, MAX_UNPUBLISHED_LIMIT)
        with read_connection(self._db) as conn:
            rows = conn.execute(
                """SELECT * FROM tasks WHERE status = 'pending' AND published_at IS NULL
                   ORDER BY created_at ASC, rowid ASC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [_task_state(r) for r in rows]

    def begin_attempt(self, task_id: str, max_attempts: int) -> TaskState:
        _check_int("max_attempts", max_attempts, minimum=1)
        with write_transaction(self._db) as conn:
            row = _task_row(conn, task_id)
            if (
                row["status"] in ("pending", "processing")
                and row["attempts"] < max_attempts
            ):
                conn.execute(
                    """UPDATE tasks SET status = 'processing', attempts = attempts + 1,
                           updated_at = ? WHERE task_id = ?""",
                    (utc_now_iso(), task_id),
                )
                row = _task_row(conn, task_id)
        return _task_state(row)

    # --- каталог и итоги ---------------------------------------------------

    def get_catalog_candidates(self, brand_key: str) -> list[Car]:
        with read_connection(self._db) as conn:
            rows = conn.execute(
                "SELECT * FROM cars WHERE brand_key = ? ORDER BY id", (brand_key,)
            ).fetchall()
        return [_car(r) for r in rows]

    def save_capture(
        self, task_id: str, car_id: int, photo_hash: str, reward: Reward
    ) -> Outcome:
        _check_int("car_id", car_id, minimum=1)
        if not isinstance(photo_hash, str) or not _HASH_RE.match(photo_hash):
            raise ValueError("photo_hash must be 64 lowercase hex characters")
        if not isinstance(reward, Reward):
            raise TypeError("reward must be a Reward")
        try:
            with write_transaction(self._db) as conn:
                return self._save_capture(conn, task_id, car_id, photo_hash, reward)
        except sqlite3.IntegrityError:
            # гонка, пропущенная проверками: перечитать результат (ТЗ, раздел 5)
            with write_transaction(self._db) as conn:
                return self._resolve_conflict(conn, task_id, photo_hash)

    def _save_capture(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        car_id: int,
        photo_hash: str,
        reward: Reward,
    ) -> Outcome:
        task = _task_row(conn, task_id)
        if task["outcome_code"] is not None:
            return _outcome(conn, task)  # повтор: прежний итог, очки не удваиваются
        car = conn.execute("SELECT * FROM cars WHERE id = ?", (car_id,)).fetchone()
        if car is None:
            raise CarNotFoundError(f"car {car_id} not found")
        if reward != calculate_reward(car["price_usd"]):
            raise ValueError("reward does not match the catalog price")
        if _capture_exists(conn, task["user_id"], task["photo_unique_id"], photo_hash):
            return self._finish(conn, task, "duplicate_photo")

        total = _total_points(conn, task["user_id"]) + reward.points
        now = utc_now_iso()
        conn.execute(
            """INSERT INTO captures (task_id, user_id, car_id, photo_file_id, photo_unique_id,
                   photo_hash, price_usd, rarity, points, total_points_after, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (task_id, task["user_id"], car_id, task["photo_file_id"], task["photo_unique_id"],
             photo_hash, car["price_usd"], reward.rarity, reward.points, total, now),
        )  # fmt: skip
        return self._finish(conn, task, "found")

    def _resolve_conflict(
        self, conn: sqlite3.Connection, task_id: str, photo_hash: str
    ) -> Outcome:
        task = _task_row(conn, task_id)
        if task["outcome_code"] is not None:
            return _outcome(conn, task)
        if _capture_exists(conn, task["user_id"], task["photo_unique_id"], photo_hash):
            return self._finish(conn, task, "duplicate_photo")
        raise RuntimeError("unexpected constraint violation while saving a capture")

    def finish_task(self, task_id: str, code: str) -> Outcome:
        if code not in _FINISH_CODES:
            raise ValueError(f"code must be one of {_FINISH_CODES}")
        with write_transaction(self._db) as conn:
            task = _task_row(conn, task_id)
            if task["outcome_code"] is not None:
                return _outcome(conn, task)
            return self._finish(conn, task, code)

    @staticmethod
    def _finish(conn: sqlite3.Connection, task: sqlite3.Row, code: str) -> Outcome:
        status = "failed" if code in FAILED_OUTCOME_CODES else "completed"
        conn.execute(
            """UPDATE tasks SET status = ?, outcome_code = ?, error_detail = ?, updated_at = ?
               WHERE task_id = ?""",
            (
                status,
                code,
                code if status == "failed" else None,
                utc_now_iso(),
                task["task_id"],
            ),
        )
        return _outcome(conn, _task_row(conn, task["task_id"]))

    def get_outcome(self, task_id: str) -> Outcome | None:
        with read_connection(self._db) as conn:
            row = _task_row(conn, task_id, required=False)
            if row is None or row["outcome_code"] is None:
                return None
            return _outcome(conn, row)

    # --- уведомления -------------------------------------------------------

    def begin_notification(self, task_id: str, max_attempts: int) -> TaskState:
        _check_int("max_attempts", max_attempts, minimum=1)
        with write_transaction(self._db) as conn:
            row = _task_row(conn, task_id)
            if (
                row["outcome_code"] is not None
                and row["notification_state"] == "pending"
                and row["notification_attempts"] < max_attempts
            ):
                conn.execute(
                    """UPDATE tasks SET notification_attempts = notification_attempts + 1,
                           updated_at = ? WHERE task_id = ?""",
                    (utc_now_iso(), task_id),
                )
                row = _task_row(conn, task_id)
        return _task_state(row)

    def set_notification_state(self, task_id: str, state: str) -> None:
        if state not in _NOTIFICATION_STATES:
            raise ValueError(f"state must be one of {_NOTIFICATION_STATES}")
        with write_transaction(self._db) as conn:
            row = _task_row(conn, task_id)
            if row["notification_state"] == state:
                return
            if row["notification_state"] != "pending":
                raise ValueError("notification state is already final")
            conn.execute(
                "UPDATE tasks SET notification_state = ?, updated_at = ? WHERE task_id = ?",
                (state, utc_now_iso(), task_id),
            )

    # --- коллекция, профиль, рейтинг ---------------------------------------

    def get_collection(
        self, user_id: int, limit: int = 1, offset: int = 0
    ) -> CollectionPage:
        _check_int("user_id", user_id, minimum=1)
        _check_int("limit", limit, minimum=1)
        _check_int("offset", offset, minimum=0)
        limit = min(limit, MAX_PAGE_LIMIT)
        with read_connection(self._db) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM captures WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
            rows = conn.execute(
                _CAPTURE_SELECT
                + " WHERE c.user_id = ? ORDER BY c.created_at DESC, c.id DESC LIMIT ? OFFSET ?",
                (user_id, limit, offset),
            ).fetchall()
        return CollectionPage(
            items=[_capture_view(r) for r in rows],
            total=total,
            offset=offset,
            limit=limit,
        )

    def get_capture(self, user_id: int, capture_id: int) -> CaptureView | None:
        """Return one capture only when it belongs to the requested user."""
        _check_int("user_id", user_id, minimum=1)
        _check_int("capture_id", capture_id, minimum=1)
        with read_connection(self._db) as conn:
            row = conn.execute(
                _CAPTURE_SELECT + " WHERE c.user_id = ? AND c.id = ?",
                (user_id, capture_id),
            ).fetchone()
        return _capture_view(row) if row is not None else None

    def get_profile(self, user_id: int) -> Profile:
        _check_int("user_id", user_id, minimum=1)
        with read_connection(self._db) as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if user is None:
                raise UserNotFoundError(f"user {user_id} not found")
            stats = conn.execute(
                """SELECT COALESCE(SUM(points), 0), COUNT(*), COUNT(DISTINCT car_id)
                   FROM captures WHERE user_id = ?""",
                (user_id,),
            ).fetchone()
        return Profile(
            user=_user(user),
            total_points=stats[0],
            capture_count=stats[1],
            distinct_models=stats[2],
        )

    def get_leaderboard(self, limit: int = 10) -> list[LeaderboardRow]:
        _check_int("limit", limit, minimum=1)
        limit = min(limit, MAX_LEADERBOARD_LIMIT)
        with read_connection(self._db) as conn:
            rows = conn.execute(
                """SELECT u.id AS user_id, u.display_name, u.username,
                          COALESCE(SUM(c.points), 0) AS total_points
                   FROM users u LEFT JOIN captures c ON c.user_id = u.id
                   GROUP BY u.id ORDER BY total_points DESC, u.id ASC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [LeaderboardRow(**dict(r)) for r in rows]

    def get_user_rank(self, user_id: int) -> int | None:
        """Return the exact 1-based rank without loading the whole leaderboard.

        Tie-breaking matches the game contract: points descending, then internal
        users.id ascending. This keeps a player's rank correct even after the
        public leaderboard has many more than MAX_LEADERBOARD_LIMIT users.
        """
        _check_int("user_id", user_id, minimum=1)
        with read_connection(self._db) as conn:
            row = conn.execute(
                """WITH totals AS (
                       SELECT u.id AS user_id,
                              COALESCE(SUM(c.points), 0) AS total_points
                       FROM users AS u
                       LEFT JOIN captures AS c ON c.user_id = u.id
                       GROUP BY u.id
                   )
                   SELECT CASE
                       WHEN NOT EXISTS (
                           SELECT 1 FROM totals WHERE user_id = ?
                       ) THEN NULL
                       ELSE 1 + (
                           SELECT COUNT(*)
                           FROM totals AS other
                           WHERE other.total_points > (
                               SELECT total_points FROM totals WHERE user_id = ?
                           )
                           OR (
                               other.total_points = (
                                   SELECT total_points FROM totals WHERE user_id = ?
                               )
                               AND other.user_id < ?
                           )
                       )
                   END AS rank""",
                (user_id, user_id, user_id, user_id),
            ).fetchone()
        return int(row["rank"]) if row is not None and row["rank"] is not None else None


# --- вспомогательные функции -------------------------------------------------


def _task_row(conn: sqlite3.Connection, task_id: str, *, required: bool = True) -> Any:
    row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    if row is None and required:
        raise TaskNotFoundError(f"task {task_id} not found")
    return row


def _capture_exists(
    conn: sqlite3.Connection,
    user_id: int,
    unique_id: str | None,
    photo_hash: str | None,
) -> bool:
    conditions, params = [], [user_id]
    if unique_id is not None:
        conditions.append("photo_unique_id = ?")
        params.append(unique_id)
    if photo_hash is not None:
        conditions.append("photo_hash = ?")
        params.append(photo_hash)
    sql = f"SELECT 1 FROM captures WHERE user_id = ? AND ({' OR '.join(conditions)}) LIMIT 1"
    return conn.execute(sql, params).fetchone() is not None


def _total_points(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute(
        "SELECT COALESCE(SUM(points), 0) FROM captures WHERE user_id = ?", (user_id,)
    ).fetchone()[0]


def _user(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        telegram_id=row["telegram_id"],
        username=row["username"],
        display_name=row["display_name"],
        created_at=row["created_at"],
    )


def _car(row: sqlite3.Row) -> Car:
    return Car(**{k: row[k] for k in row.keys()})  # noqa: SIM118 - sqlite3.Row


def _task_state(row: sqlite3.Row) -> TaskState:
    return TaskState(
        task=RecognitionTaskV1(
            schema_version=1,
            task_id=row["task_id"],
            user_id=row["user_id"],
            chat_id=row["chat_id"],
            photo_file_id=row["photo_file_id"],
            photo_unique_id=row["photo_unique_id"],
        ),
        status=row["status"],
        attempts=row["attempts"],
        published_at=row["published_at"],
        outcome_code=row["outcome_code"],
        notification_state=row["notification_state"],
        notification_attempts=row["notification_attempts"],
    )


def _capture_view(row: sqlite3.Row) -> CaptureView:
    return CaptureView(
        id=row["id"],
        car_id=row["car_id"],
        brand=row["brand"],
        model=row["model"],
        generation=row["generation"],
        price_usd=row["price_usd"],
        rarity=row["rarity"],
        points=row["points"],
        photo_file_id=row["photo_file_id"],
        created_at=row["created_at"],
    )


def _outcome(conn: sqlite3.Connection, task: sqlite3.Row) -> Outcome:
    code = task["outcome_code"]
    if code != "found":
        return Outcome(task_id=task["task_id"], code=code)
    row = conn.execute(
        _CAPTURE_SELECT + " WHERE c.task_id = ?", (task["task_id"],)
    ).fetchone()
    return Outcome(
        task_id=task["task_id"],
        code=code,
        capture=_capture_view(row),
        total_points=row["total_points_after"],
    )
