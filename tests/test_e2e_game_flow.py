"""Сквозной сценарий роли №2 без чужого кода.

process_delivery повторяет шаги worker из раздела 6 ТЗ на моих модулях:
репозиторий (реальная SQLite), заглушка LLM, каталог из фикстуры,
decide / save_capture / finish_task. Скачивание фото и RabbitMQ не участвуют.
"""

import asyncio
import hashlib
from pathlib import Path

import pytest

from database.repository import SqliteRepository
from game.service import catalog_lookup_key, decide
from recognition.client import FIXTURE_RECOGNITION, StubRecognitionClient
from recognition.errors import (
    InvalidLLMResponseError,
    RecognitionConfigError,
    RecognitionError,
    TemporaryRecognitionError,
)
from scripts.import_dataset import import_catalog
from shared.schemas import Recognition

FIXTURE = Path(__file__).parent.parent / "data" / "cars_fixture.csv"
MAX_ATTEMPTS = 3
_msg = iter(range(1, 10_000))


async def process_delivery(repo, llm, task_id: str, photo: bytes):
    state = repo.get_task(task_id)
    if state.outcome_code is not None:  # повторная доставка терминальной задачи
        return repo.get_outcome(task_id)
    photo_hash = hashlib.sha256(photo).hexdigest()
    task = state.task
    while True:
        before = repo.get_task(task_id)
        after = repo.begin_attempt(task_id, MAX_ATTEMPTS)
        if after.attempts == before.attempts:  # попытки исчерпаны до записи итога
            return repo.finish_task(task_id, "internal_error")
        if repo.was_captured(task.user_id, task.photo_unique_id, photo_hash):
            return repo.finish_task(task_id, "duplicate_photo")
        try:
            rec = await llm.recognize_car(photo)
        except RecognitionError as exc:
            if not exc.retryable or after.attempts >= MAX_ATTEMPTS:
                return repo.finish_task(task_id, exc.outcome_code)
            continue
        key = catalog_lookup_key(rec)
        candidates = repo.get_catalog_candidates(key) if key else []
        decision = decide(rec, candidates)
        if decision.code == "found":
            return repo.save_capture(
                task_id, decision.car.id, photo_hash, decision.reward
            )
        return repo.finish_task(task_id, decision.code)


def deliver(repo, llm, task, photo=b"photo-1"):
    return asyncio.run(process_delivery(repo, llm, str(task.task.task_id), photo))


def rec(brand, model, generation=None, is_car=True):
    return Recognition(
        is_car=is_car, brand=brand, model=model, generation=generation, color=None
    )


@pytest.fixture
def repo(tmp_path):
    repository = SqliteRepository(tmp_path / "e2e.db")
    repository.initialize()
    import_catalog(repository._db, FIXTURE)
    return repository


@pytest.fixture
def alice(repo):
    return repo.register_user(1001, "alice", "Alice")


def new_task(repo, user, unique="U1"):
    return repo.create_task(
        user.id, user.telegram_id, next(_msg), f"F-{unique}", unique
    )


def test_found_with_stub_gives_epic_150_and_notification_flow(repo, alice):
    task = new_task(repo, alice)
    llm = StubRecognitionClient()  # фиксированный ответ: Porsche 911 Turbo S 992
    outcome = deliver(repo, llm, task)
    assert outcome.code == "found" and outcome.total_points == 150
    assert (outcome.capture.brand, outcome.capture.rarity, outcome.capture.points) == (
        "Porsche",
        "epic",
        150,
    )
    task_id = str(task.task.task_id)
    assert repo.begin_notification(task_id, 3).notification_attempts == 1
    repo.set_notification_state(task_id, "sent")
    assert repo.get_task(task_id).notification_state == "sent"


def test_redelivery_of_finished_task_costs_nothing(repo, alice):
    task = new_task(repo, alice)
    llm = StubRecognitionClient()
    first = deliver(repo, llm, task)
    again = deliver(repo, llm, task)
    assert first == again and llm.calls == 1  # LLM второй раз не вызывали
    assert repo.get_profile(alice.id).total_points == 150


def test_same_photo_in_new_message_is_duplicate_without_llm_call(repo, alice):
    llm = StubRecognitionClient()
    assert deliver(repo, llm, new_task(repo, alice, "U1")).code == "found"
    same_unique = deliver(repo, llm, new_task(repo, alice, "U1"))
    same_bytes = deliver(
        repo, llm, new_task(repo, alice, "U2")
    )  # то же фото, другой unique_id
    assert (same_unique.code, same_bytes.code) == ("duplicate_photo", "duplicate_photo")
    assert llm.calls == 1
    assert repo.get_collection(alice.id).total == 1


def test_different_photos_of_same_model_accumulate(repo, alice):
    llm = StubRecognitionClient()
    totals = [
        deliver(
            repo, llm, new_task(repo, alice, f"U{i}"), f"photo-{i}".encode()
        ).total_points
        for i in range(3)
    ]
    assert totals == [150, 300, 450]
    profile = repo.get_profile(alice.id)
    assert (profile.capture_count, profile.distinct_models) == (3, 1)


@pytest.mark.parametrize(
    ("recognition", "code"),
    [
        (rec(None, None, is_car=False), "not_car"),
        (
            rec(None, None),
            "unrecognized",
        ),  # машина есть, марку и модель определить нельзя
        (rec("Porsche", None), "unrecognized"),
        (rec("Porsche", "Panamera"), "not_in_catalog"),
        (rec("Unknownbrand", "X1"), "not_in_catalog"),
        # в каталоге 991 и 992, поколение неизвестно
        (rec("Porsche", "911 Turbo S"), "ambiguous"),
    ],
)
def test_outcomes_without_capture(repo, alice, recognition, code):
    outcome = deliver(repo, StubRecognitionClient(recognition), new_task(repo, alice))
    assert (outcome.code, outcome.capture, outcome.total_points) == (code, None, None)
    assert repo.get_profile(alice.id).total_points == 0


def test_trim_not_confused_in_catalog_flow(repo, alice):
    s = deliver(
        repo,
        StubRecognitionClient(rec("Porsche", "911 Turbo S", "992")),
        new_task(repo, alice, "A"),
        b"a",
    )
    t = deliver(
        repo,
        StubRecognitionClient(rec("Porsche", "911 Turbo", "992")),
        new_task(repo, alice, "B"),
        b"b",
    )
    assert (s.capture.model, s.capture.price_usd) == ("911 Turbo S", 230_000)
    assert (t.capture.model, t.capture.price_usd) == ("911 Turbo", 175_000)  # не «S»


def test_alias_and_brand_alias_reach_the_catalog(repo, alice):
    by_alias = deliver(
        repo,
        StubRecognitionClient(rec("Porsche", "992 Turbo S")),
        new_task(repo, alice, "A"),
        b"a",
    )
    vw = deliver(
        repo,
        StubRecognitionClient(rec("VW", "Golf GTI")),
        new_task(repo, alice, "B"),
        b"b",
    )
    assert (by_alias.code, by_alias.capture.generation) == ("found", "992")
    assert (vw.code, vw.capture.brand) == ("found", "Volkswagen")


def test_legendary_reward_from_catalog_price(repo, alice):
    outcome = deliver(
        repo, StubRecognitionClient(rec("Bugatti", "Veyron")), new_task(repo, alice)
    )
    assert (outcome.capture.rarity, outcome.total_points) == ("legendary", 300)


# --- временные ошибки и перезапуск worker ------------------------------------


def test_temporary_errors_then_success_within_one_delivery(repo, alice):
    timeout = TemporaryRecognitionError("llm_timeout")
    llm = StubRecognitionClient(timeout, timeout, FIXTURE_RECOGNITION)
    task = new_task(repo, alice)
    assert deliver(repo, llm, task).code == "found"
    assert (repo.get_task(str(task.task.task_id)).attempts, llm.calls) == (3, 3)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TemporaryRecognitionError("llm_server_error"), "recognition_unavailable"),
        (InvalidLLMResponseError("llm_invalid_json"), "invalid_llm_response"),
    ],
)
def test_three_failures_close_the_task_as_failed(repo, alice, error, code):
    llm = StubRecognitionClient(error)  # последний ответ повторяется
    task = new_task(repo, alice)
    outcome = deliver(repo, llm, task)
    state = repo.get_task(str(task.task.task_id))
    assert (outcome.code, state.status, state.attempts, llm.calls) == (
        code,
        "failed",
        3,
        3,
    )
    assert repo.get_profile(alice.id).capture_count == 0


def test_config_error_is_not_retried(repo, alice):
    llm = StubRecognitionClient(RecognitionConfigError("llm_auth_error"))
    task = new_task(repo, alice)
    outcome = deliver(repo, llm, task)
    assert (outcome.code, llm.calls) == ("recognition_unavailable", 1)
    assert repo.get_task(str(task.task.task_id)).attempts == 1


def test_worker_crash_keeps_attempt_counter_across_redelivery(repo, alice):
    task = new_task(repo, alice)
    task_id = str(task.task.task_id)
    repo.begin_attempt(
        task_id, MAX_ATTEMPTS
    )  # первая доставка: попытку взяли и процесс упал
    assert repo.get_task(task_id).status == "processing"
    llm = StubRecognitionClient()
    assert deliver(repo, llm, task).code == "found"
    assert repo.get_task(task_id).attempts == 2  # счётчик сохранился


def test_crash_on_last_attempt_closes_task_as_internal_error(repo, alice):
    task = new_task(repo, alice)
    task_id = str(task.task.task_id)
    for _ in range(MAX_ATTEMPTS):
        repo.begin_attempt(task_id, MAX_ATTEMPTS)
    llm = StubRecognitionClient()
    outcome = deliver(repo, llm, task)
    state = repo.get_task(task_id)
    assert (outcome.code, state.status, llm.calls) == ("internal_error", "failed", 0)


# --- игроки и рейтинг -------------------------------------------------------


def test_two_players_independent_scores_and_leaderboard(repo, alice):
    bob = repo.register_user(2002, None, "Bob")
    zero = repo.register_user(3003, "carol", "Carol")
    deliver(
        repo,
        StubRecognitionClient(rec("Bugatti", "Veyron")),
        new_task(repo, bob),
        b"same",
    )
    deliver(
        repo, StubRecognitionClient(), new_task(repo, alice), b"same"
    )  # то же фото у другого игрока зачтётся
    board = repo.get_leaderboard()
    assert [(r.display_name, r.total_points) for r in board] == [
        ("Bob", 300),
        ("Alice", 150),
        ("Carol", 0),
    ]
    assert zero.id == board[-1].user_id


def test_bot_side_flow_before_the_worker(repo, alice):
    """Путь бота: задача pending, сбой публикации, повторная публикация с тем же task_id."""
    task = repo.create_task(alice.id, 77, 5, "F", "U")
    again = repo.create_task(alice.id, 77, 5, "F", "U")  # тот же апдейт Telegram
    assert again.task.task_id == task.task.task_id
    assert [t.task.task_id for t in repo.list_unpublished_tasks()] == [
        task.task.task_id
    ]
    repo.mark_published(str(task.task.task_id))
    assert repo.list_unpublished_tasks() == []
