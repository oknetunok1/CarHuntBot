import re
import sqlite3
import threading
from pathlib import Path

import pytest

from database.connection import connect, init_db, utc_now_iso
from database.repository import (
    CarNotFoundError,
    SqliteRepository,
    TaskNotFoundError,
    UserNotFoundError,
)
from game.matching import make_keys
from game.scoring import calculate_reward

H1, H2, H3 = "a" * 64, "b" * 64, "c" * 64
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
_msg = iter(range(1, 10_000))


@pytest.fixture
def repo(tmp_path: Path) -> SqliteRepository:
    repository = SqliteRepository(tmp_path / "car_hunt.db")
    repository.initialize()
    return repository


def add_car(repo, brand, model, generation, price) -> int:
    b, m, g = make_keys(brand, model, generation)
    with sqlite3.connect(repo._db) as conn:
        cur = conn.execute(
            "INSERT INTO cars (brand, model, generation, brand_key, model_key,"
            " generation_key, price_usd) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (brand, model, generation, b, m, g, price),
        )
        return cur.lastrowid


def new_task(repo, user, unique="U1", chat=None):
    return repo.create_task(
        user.id, chat or user.telegram_id, next(_msg), f"F-{unique}", unique
    )


@pytest.fixture
def user(repo):
    return repo.register_user(1001, "alice", "Alice")


@pytest.fixture
def porsche(repo):
    return add_car(repo, "Porsche", "911 Turbo S", "992", 230_000)  # epic, 150


@pytest.fixture
def veyron(repo):
    return add_car(repo, "Bugatti", "Veyron", None, 1_900_000)  # legendary, 300


def capture(repo, user, car_id, price, unique, photo_hash):
    task = new_task(repo, user, unique)
    return repo.save_capture(
        str(task.task.task_id), car_id, photo_hash, calculate_reward(price)
    ), task


# --- соединение и схема ------------------------------------------------------




def test_get_capture_is_scoped_to_owner(repo, user, porsche):
    outcome, _ = capture(repo, user, porsche, 230_000, "OWNER", H1)
    capture_id = outcome.capture.id
    assert repo.get_capture(user.id, capture_id).id == capture_id
    other = repo.register_user(9002, "other", "Other")
    assert repo.get_capture(other.id, capture_id) is None
    assert repo.get_capture(user.id, 999999) is None


def test_get_user_rank_uses_points_then_internal_id_and_works_past_top_100(repo):
    users = [repo.register_user(5000 + index, None, f"Player {index}") for index in range(125)]
    # All accounts have zero points; internal ID is the deterministic tie-breaker.
    assert repo.get_user_rank(users[0].id) == 1
    assert repo.get_user_rank(users[-1].id) == 125
    assert repo.get_user_rank(999999) is None


def test_get_user_rank_updates_after_capture(repo, porsche):
    alice = repo.register_user(7001, "alice", "Alice")
    bob = repo.register_user(7002, "bob", "Bob")
    capture(repo, bob, porsche, 230_000, "BOB-1", H1)
    assert repo.get_user_rank(bob.id) == 1
    assert repo.get_user_rank(alice.id) == 2
    capture(repo, alice, porsche, 230_000, "ALICE-1", H2)
    assert repo.get_user_rank(alice.id) == 1
    assert repo.get_user_rank(bob.id) == 2


def test_connection_pragmas(repo):
    conn = connect(repo._db)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_init_db_is_idempotent(repo, user):
    init_db(repo._db)
    init_db(repo._db)
    assert repo.get_profile(user.id).user.id == user.id


def test_utc_now_format():
    assert ISO.match(utc_now_iso())


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE tasks SET status = 'bogus'",
        "UPDATE tasks SET status = 'completed', outcome_code = 'internal_error'",
        "UPDATE tasks SET status = 'pending', outcome_code = 'found'",
        "UPDATE tasks SET attempts = -1",
        "UPDATE tasks SET notification_state = 'bogus'",
        "UPDATE tasks SET chat_id = 0",
        "UPDATE cars SET price_usd = 0",
        "UPDATE cars SET price_usd = -5",
    ],
)
def test_schema_check_constraints(repo, user, porsche, sql):
    new_task(repo, user)
    with pytest.raises(sqlite3.IntegrityError), sqlite3.connect(repo._db) as conn:
        conn.execute(sql)


def test_schema_rejects_bad_hash_and_duplicates(repo, user, porsche):
    task = new_task(repo, user)
    task_id = str(task.task.task_id)
    insert = (
        "INSERT INTO captures (task_id, user_id, car_id, photo_file_id, photo_unique_id,"
        " photo_hash, price_usd, rarity, points, total_points_after, created_at)"
        " VALUES (?, ?, ?, 'f', ?, ?, 230000, 'epic', 150, 150, 'x')"
    )
    conn = connect(repo._db)
    for bad_hash in ("A" * 64, "a" * 63, "g" * 64):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, (task_id, user.id, porsche, "U1", bad_hash))
    conn.execute(insert, (task_id, user.id, porsche, "U1", H1))
    with pytest.raises(sqlite3.IntegrityError):  # тот же task_id
        conn.execute(insert, (task_id, user.id, porsche, "U9", H2))


def test_foreign_keys_enforced(repo):
    with pytest.raises(sqlite3.IntegrityError):
        repo.create_task(999, 5, 1, "f", "u")


# --- пользователи ------------------------------------------------------------


def test_register_user_updates_name_and_keeps_id_and_progress(repo, porsche):
    first = repo.register_user(7, None, "Bob")
    assert first.username is None and ISO.match(first.created_at)
    capture(repo, first, porsche, 230_000, "U1", H1)
    second = repo.register_user(7, "bobby", "Robert")
    assert (second.id, second.created_at) == (first.id, first.created_at)
    assert (second.username, second.display_name) == ("bobby", "Robert")
    assert repo.get_profile(first.id).total_points == 150


@pytest.mark.parametrize("bad", [("x", None, "A"), (1, None, "  "), (True, None, "A")])
def test_register_user_validation(repo, bad):
    with pytest.raises(ValueError):
        repo.register_user(*bad)


# --- задачи ------------------------------------------------------------------


def test_create_task_is_idempotent_per_message(repo, user):
    first = repo.create_task(user.id, 55, 10, "F1", "U1")
    again = repo.create_task(user.id, 55, 10, "OTHER", "OTHER")
    other = repo.create_task(user.id, 55, 11, "F2", "U2")
    assert again.task.task_id == first.task.task_id and again.task.photo_file_id == "F1"
    assert other.task.task_id != first.task.task_id
    assert (first.status, first.attempts, first.published_at) == ("pending", 0, None)
    assert (first.notification_state, first.notification_attempts) == ("pending", 0)
    assert first.task.schema_version == 1 and first.task.chat_id == 55


@pytest.mark.parametrize(
    "args",
    [(0, 5, 1, "f", "u"), (1, 0, 1, "f", "u"), (1, 5, 1, "", "u"), (1, 5, 1, "f", " ")],
)
def test_create_task_validation(repo, user, args):
    with pytest.raises(ValueError):
        repo.create_task(*args)


def test_get_task_unknown_is_none(repo):
    assert repo.get_task("no-such-task") is None


def test_unpublished_listing_and_mark_published(repo, user):
    a, b, c = (new_task(repo, user, f"U{i}") for i in range(3))
    ids = [str(t.task.task_id) for t in (a, b, c)]
    assert [
        str(t.task.task_id) for t in repo.list_unpublished_tasks()
    ] == ids  # старые первыми
    assert len(repo.list_unpublished_tasks(limit=2)) == 2
    repo.mark_published(ids[0])
    repo.begin_attempt(ids[1], 3)  # processing не берём
    assert [str(t.task.task_id) for t in repo.list_unpublished_tasks()] == [ids[2]]
    first_stamp = repo.get_task(ids[0]).published_at
    assert ISO.match(first_stamp)
    repo.mark_published(ids[0])
    assert repo.get_task(ids[0]).published_at == first_stamp  # отметка не затирается


def test_mark_published_unknown_task(repo):
    with pytest.raises(TaskNotFoundError):
        repo.mark_published("nope")


def test_begin_attempt_reserves_up_to_limit(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    seen = []
    for _ in range(5):
        before = repo.get_task(task_id)
        after = repo.begin_attempt(task_id, 3)
        seen.append((after.status, after.attempts, after.attempts > before.attempts))
    assert seen == [
        ("processing", 1, True), ("processing", 2, True), ("processing", 3, True),
        ("processing", 3, False), ("processing", 3, False),
    ]  # fmt: skip


def test_begin_attempt_terminal_and_unknown(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    repo.finish_task(task_id, "not_car")
    state = repo.begin_attempt(task_id, 3)
    assert (state.status, state.attempts) == ("completed", 0)
    with pytest.raises(TaskNotFoundError):
        repo.begin_attempt("nope", 3)
    with pytest.raises(ValueError):
        repo.begin_attempt(task_id, 0)


# --- каталог -----------------------------------------------------------------


def test_catalog_candidates_by_brand_key(repo, porsche, veyron):
    add_car(repo, "Porsche", "Cayenne", None, 90_000)
    cars = repo.get_catalog_candidates("porsche")
    assert [c.model_key for c in cars] == ["911 turbo s", "cayenne"]
    assert cars[1].generation is None and cars[1].generation_key == ""
    assert repo.get_catalog_candidates("unknown") == []


# --- save_capture ------------------------------------------------------------


def test_save_capture_found(repo, user, porsche):
    outcome, task = capture(repo, user, porsche, 230_000, "U1", H1)
    assert outcome.code == "found" and outcome.total_points == 150
    view = outcome.capture
    assert (view.car_id, view.brand, view.model, view.generation) == (
        porsche,
        "Porsche",
        "911 Turbo S",
        "992",
    )
    assert (view.price_usd, view.rarity, view.points) == (230_000, "epic", 150)
    assert view.photo_file_id == "F-U1" and ISO.match(view.created_at)
    state = repo.get_task(str(task.task.task_id))
    assert (state.status, state.outcome_code) == ("completed", "found")
    assert repo.get_outcome(str(task.task.task_id)) == outcome


def test_save_capture_is_idempotent_for_same_task(repo, user, porsche):
    task_id = str(new_task(repo, user).task.task_id)
    reward = calculate_reward(230_000)
    first = repo.save_capture(task_id, porsche, H1, reward)
    again = repo.save_capture(task_id, porsche, H1, reward)
    redelivered_with_other_hash = repo.save_capture(task_id, porsche, H2, reward)
    assert first == again == redelivered_with_other_hash
    assert repo.get_profile(user.id).total_points == 150  # очки начислены один раз
    assert repo.get_collection(user.id).total == 1


def test_two_different_photos_of_same_model_both_count(repo, user, porsche):
    first, _ = capture(repo, user, porsche, 230_000, "U1", H1)
    second, _ = capture(repo, user, porsche, 230_000, "U2", H2)
    assert (first.total_points, second.total_points) == (150, 300)
    profile = repo.get_profile(user.id)
    assert (profile.total_points, profile.capture_count, profile.distinct_models) == (
        300,
        2,
        1,
    )


def test_total_points_after_is_snapshot_not_current_sum(repo, user, porsche, veyron):
    capture(repo, user, porsche, 230_000, "U1", H1)
    second, _ = capture(repo, user, veyron, 1_900_000, "U2", H2)
    assert second.total_points == 450


def test_duplicate_by_unique_id_or_by_hash(repo, user, porsche):
    capture(repo, user, porsche, 230_000, "U1", H1)
    same_unique, _ = capture(repo, user, porsche, 230_000, "U1", H2)
    same_hash, _ = capture(repo, user, porsche, 230_000, "U9", H1)
    for outcome in (same_unique, same_hash):
        assert (outcome.code, outcome.capture, outcome.total_points) == (
            "duplicate_photo",
            None,
            None,
        )
    assert repo.get_profile(user.id).capture_count == 1


def test_same_photo_counts_for_two_players(repo, user, porsche):
    other = repo.register_user(2002, None, "Bob")
    first, _ = capture(repo, user, porsche, 230_000, "U1", H1)
    second, _ = capture(repo, other, porsche, 230_000, "U1", H1)
    assert first.code == second.code == "found"
    assert repo.get_profile(other.id).total_points == 150


def test_capture_snapshot_survives_catalog_price_change(repo, user, porsche):
    capture(repo, user, porsche, 230_000, "U1", H1)
    with sqlite3.connect(repo._db) as conn:
        conn.execute("UPDATE cars SET price_usd = 10 WHERE id = ?", (porsche,))
    item = repo.get_collection(user.id).items[0]
    assert (item.price_usd, item.rarity, item.points) == (230_000, "epic", 150)
    assert repo.get_profile(user.id).total_points == 150


def test_reward_must_match_catalog_price_and_nothing_is_written(repo, user, porsche):
    task_id = str(new_task(repo, user).task.task_id)
    with pytest.raises(ValueError):
        repo.save_capture(task_id, porsche, H1, calculate_reward(1_900_000))
    state = repo.get_task(task_id)
    assert (state.status, state.outcome_code) == ("pending", None)
    assert repo.get_collection(user.id).total == 0


def test_save_capture_errors_roll_back(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    reward = calculate_reward(1000)
    with pytest.raises(CarNotFoundError):
        repo.save_capture(task_id, 999, H1, reward)
    with pytest.raises(TaskNotFoundError):
        repo.save_capture("nope", 1, H1, reward)
    for bad_hash in ("short", "A" * 64, None):
        with pytest.raises(ValueError):
            repo.save_capture(task_id, 1, bad_hash, reward)
    with pytest.raises(TypeError):
        repo.save_capture(task_id, 1, H1, {"rarity": "common", "points": 10})
    assert repo.get_task(task_id).outcome_code is None


def test_save_after_finish_keeps_old_outcome(repo, user, porsche):
    task_id = str(new_task(repo, user).task.task_id)
    repo.finish_task(task_id, "not_in_catalog")
    outcome = repo.save_capture(task_id, porsche, H1, calculate_reward(230_000))
    assert outcome.code == "not_in_catalog" and repo.get_collection(user.id).total == 0


# --- finish_task / get_outcome ----------------------------------------------


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("duplicate_photo", "completed"), ("not_car", "completed"),
        ("unrecognized", "completed"), ("not_in_catalog", "completed"),
        ("ambiguous", "completed"), ("photo_invalid", "failed"),
        ("photo_unavailable", "failed"), ("recognition_unavailable", "failed"),
        ("invalid_llm_response", "failed"), ("internal_error", "failed"),
    ],
)  # fmt: skip
def test_finish_task_sets_status_by_code(repo, user, code, status):
    task_id = str(new_task(repo, user).task.task_id)
    outcome = repo.finish_task(task_id, code)
    state = repo.get_task(task_id)
    assert (outcome.code, outcome.capture, state.status, state.outcome_code) == (
        code,
        None,
        status,
        code,
    )
    with sqlite3.connect(repo._db) as conn:
        detail = conn.execute(
            "SELECT error_detail FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()[0]
    assert detail == (code if status == "failed" else None)


def test_finish_task_repeat_returns_first_outcome(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    first = repo.finish_task(task_id, "not_car")
    assert repo.finish_task(task_id, "internal_error") == first
    assert repo.get_task(task_id).status == "completed"


@pytest.mark.parametrize("bad", ["found", "bogus", "", None])
def test_finish_task_rejects_found_and_unknown_codes(repo, user, bad):
    task_id = str(new_task(repo, user).task.task_id)
    with pytest.raises(ValueError):
        repo.finish_task(task_id, bad)


def test_get_outcome_none_until_finished(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    assert repo.get_outcome(task_id) is None
    assert repo.get_outcome("unknown") is None
    repo.begin_attempt(task_id, 3)
    assert repo.get_outcome(task_id) is None


# --- уведомления -------------------------------------------------------------


def test_notification_attempts_and_states(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    assert (
        repo.begin_notification(task_id, 3).notification_attempts == 0
    )  # итога ещё нет
    repo.finish_task(task_id, "not_car")
    assert [
        repo.begin_notification(task_id, 3).notification_attempts for _ in range(4)
    ] == [1, 2, 3, 3]
    repo.set_notification_state(task_id, "sent")
    repo.set_notification_state(task_id, "sent")  # идемпотентно
    state = repo.begin_notification(task_id, 3)
    assert (state.notification_state, state.notification_attempts) == ("sent", 3)
    with pytest.raises(ValueError):
        repo.set_notification_state(task_id, "abandoned")  # финальное состояние
    with pytest.raises(ValueError):
        repo.set_notification_state(task_id, "bogus")


def test_notification_abandoned(repo, user):
    task_id = str(new_task(repo, user).task.task_id)
    repo.finish_task(task_id, "internal_error")
    repo.set_notification_state(task_id, "abandoned")
    assert repo.get_task(task_id).notification_state == "abandoned"
    with pytest.raises(TaskNotFoundError):
        repo.set_notification_state("nope", "sent")


# --- коллекция, профиль, рейтинг ----------------------------------------------


def test_collection_order_paging_and_owner_scope(repo, user, porsche, veyron):
    other = repo.register_user(2002, None, "Bob")
    capture(repo, user, porsche, 230_000, "U1", H1)
    capture(repo, other, veyron, 1_900_000, "O1", H3)
    capture(repo, user, veyron, 1_900_000, "U2", H2)
    page = repo.get_collection(user.id, limit=10)
    assert [i.model for i in page.items] == ["Veyron", "911 Turbo S"]  # новые первыми
    assert (page.total, page.offset, page.limit) == (2, 0, 10)
    one = repo.get_collection(user.id)  # limit=1 по умолчанию
    assert (len(one.items), one.limit) == (1, 1)
    second = repo.get_collection(user.id, limit=1, offset=1)
    assert second.items[0].model == "911 Turbo S"
    assert repo.get_collection(user.id, limit=1, offset=5).items == []
    assert repo.get_collection(other.id, limit=10).total == 1  # чужие записи не видны


def test_collection_ties_broken_by_id_desc(repo, user, porsche):
    for n, h in enumerate((H1, H2, H3)):
        capture(repo, user, porsche, 230_000, f"U{n}", h)
    with sqlite3.connect(repo._db) as conn:
        conn.execute("UPDATE captures SET created_at = '2026-12-16T10:00:00.000Z'")
    ids = [i.id for i in repo.get_collection(user.id, limit=10).items]
    assert ids == sorted(ids, reverse=True)


def test_collection_validation_and_cap(repo, user):
    assert repo.get_collection(user.id, limit=10_000).limit == 50
    for bad in ({"limit": 0}, {"offset": -1}):
        with pytest.raises(ValueError):
            repo.get_collection(user.id, **bad)


def test_profile_distinct_models_counts_generations_separately(repo, user, porsche):
    older = add_car(repo, "Porsche", "911 Turbo S", "991", 190_000)
    capture(repo, user, porsche, 230_000, "U1", H1)
    capture(repo, user, older, 190_000, "U2", H2)
    capture(repo, user, porsche, 230_000, "U3", H3)
    profile = repo.get_profile(user.id)
    assert (profile.capture_count, profile.distinct_models) == (3, 2)
    assert profile.total_points == 150 + 50 + 150  # 991 за 190 000 редкая: 50


def test_profile_empty_and_unknown(repo, user):
    profile = repo.get_profile(user.id)
    assert (profile.total_points, profile.capture_count, profile.distinct_models) == (
        0,
        0,
        0,
    )
    with pytest.raises(UserNotFoundError):
        repo.get_profile(999)


def test_leaderboard_all_users_sorted_with_id_tiebreak(repo, porsche, veyron):
    users = [repo.register_user(100 + i, None, f"P{i}") for i in range(12)]
    capture(repo, users[5], veyron, 1_900_000, "A", H1)  # 300
    capture(repo, users[7], porsche, 230_000, "B", H2)  # 150
    capture(repo, users[3], porsche, 230_000, "C", H3)  # 150
    board = repo.get_leaderboard()
    assert len(board) == 10  # по умолчанию топ-10
    assert [r.user_id for r in board[:3]] == [users[5].id, users[3].id, users[7].id]
    assert [r.total_points for r in board[:4]] == [300, 150, 150, 0]
    assert [r.user_id for r in board[3:]] == sorted(
        r.user_id for r in board[3:]
    )  # нули по id
    assert (
        len(repo.get_leaderboard(limit=100)) == 12
    )  # зарегистрированные без очков тоже есть
    with pytest.raises(ValueError):
        repo.get_leaderboard(limit=0)


# --- was_captured ------------------------------------------------------------


def test_was_captured_or_semantics(repo, user, porsche):
    other = repo.register_user(2002, None, "Bob")
    capture(repo, user, porsche, 230_000, "U1", H1)
    assert repo.was_captured(user.id, photo_unique_id="U1")
    assert repo.was_captured(user.id, photo_hash=H1)
    assert repo.was_captured(user.id, photo_unique_id="nope", photo_hash=H1)  # ИЛИ
    assert not repo.was_captured(user.id, photo_unique_id="nope", photo_hash=H2)
    assert not repo.was_captured(other.id, photo_unique_id="U1")  # только свои фото
    with pytest.raises(ValueError):
        repo.was_captured(user.id)


# --- конкурентность ----------------------------------------------------------


def run_threads(targets):
    barrier = threading.Barrier(len(targets))
    results, errors = [None] * len(targets), []

    def runner(index, fn):
        barrier.wait()
        try:
            results[index] = fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=runner, args=(i, fn)) for i, fn in enumerate(targets)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    return results


def test_concurrent_redelivery_of_same_task_pays_once(repo, user, porsche):
    task_id = str(new_task(repo, user).task.task_id)
    reward = calculate_reward(230_000)
    results = run_threads([lambda: repo.save_capture(task_id, porsche, H1, reward)] * 6)
    assert all(r == results[0] for r in results) and results[0].code == "found"
    assert repo.get_profile(user.id).total_points == 150
    assert repo.get_collection(user.id).total == 1


def test_concurrent_tasks_with_same_photo_give_one_capture(repo, user, porsche):
    tasks = [str(new_task(repo, user, "SAME").task.task_id) for _ in range(5)]
    reward = calculate_reward(230_000)
    results = run_threads(
        [lambda t=t: repo.save_capture(t, porsche, H1, reward) for t in tasks]
    )
    assert sorted(r.code for r in results) == ["duplicate_photo"] * 4 + ["found"]
    assert repo.get_profile(user.id).total_points == 150


def test_concurrent_different_photos_total_points_stay_consistent(repo, user, porsche):
    hashes = [f"{i:064x}" for i in range(1, 7)]
    tasks = [str(new_task(repo, user, f"U{i}").task.task_id) for i in range(6)]
    reward = calculate_reward(230_000)
    results = run_threads(
        [
            lambda t=t, h=h: repo.save_capture(t, porsche, h, reward)
            for t, h in zip(tasks, hashes, strict=True)
        ]
    )
    assert sorted(r.total_points for r in results) == [150, 300, 450, 600, 750, 900]
    assert repo.get_profile(user.id).total_points == 900
