from __future__ import annotations

import asyncio
import sys
import types
from dataclasses import dataclass


def install_aiogram_test_doubles() -> None:
    """Load BotService without network-installed aiogram in this offline test image."""
    if "aiogram" in sys.modules:
        return

    class Filter:
        def __getattr__(self, _name):
            return self

        def __call__(self, *_args, **_kwargs):
            return self

        def startswith(self, *_args, **_kwargs):
            return self

        def __or__(self, _other):
            return self

        def __and__(self, _other):
            return self

        def __invert__(self):
            return self

    class Router:
        def __init__(self, **_kwargs):
            self.handlers = []

        def message(self, *_args, **_kwargs):
            return lambda handler: self._add(handler)

        def callback_query(self, *_args, **_kwargs):
            return lambda handler: self._add(handler)

        def _add(self, handler):
            self.handlers.append(handler)
            return handler

    class DummyType:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    class TelegramAPIError(Exception):
        pass

    aiogram = types.ModuleType("aiogram")
    aiogram.F = Filter()
    aiogram.Router = Router
    exceptions = types.ModuleType("aiogram.exceptions")
    exceptions.TelegramAPIError = TelegramAPIError
    exceptions.TelegramBadRequest = TelegramAPIError
    filters = types.ModuleType("aiogram.filters")
    filters.Command = DummyType
    filters.CommandStart = DummyType
    telegram_types = types.ModuleType("aiogram.types")
    for name in (
        "InlineKeyboardButton",
        "InlineKeyboardMarkup",
        "KeyboardButton",
        "ReplyKeyboardMarkup",
        "WebAppInfo",
        "CallbackQuery",
        "Message",
    ):
        setattr(telegram_types, name, DummyType)
    sys.modules.update(
        {
            "aiogram": aiogram,
            "aiogram.exceptions": exceptions,
            "aiogram.filters": filters,
            "aiogram.types": telegram_types,
        }
    )


install_aiogram_test_doubles()

from bot.handlers import BotService  # noqa: E402
from config import Settings  # noqa: E402


@dataclass
class TaskDTO:
    schema_version: int
    task_id: str
    user_id: int
    chat_id: int
    photo_file_id: str
    photo_unique_id: str


@dataclass
class TaskState:
    task: TaskDTO
    status: str = "pending"
    published_at: str | None = None


class PublisherRepository:
    def __init__(self):
        self.state = TaskState(
            TaskDTO(1, "8c2f71d4-8e32-4eab-86d4-c2151fee72b1", 7, 77, "telegram-file", "telegram-unique")
        )
        self.mark_count = 0

    def get_task(self, task_id: str):
        assert task_id == "8c2f71d4-8e32-4eab-86d4-c2151fee72b1"
        return self.state

    def mark_published(self, task_id: str):
        assert task_id == "8c2f71d4-8e32-4eab-86d4-c2151fee72b1"
        self.mark_count += 1
        self.state.published_at = "2026-12-15T12:00:00.000Z"

    def list_unpublished_tasks(self, limit: int = 20):
        assert limit == 20
        return [self.state] if self.state.published_at is None else []


def test_publish_is_confirmed_and_not_repeated() -> None:
    async def run():
        repo = PublisherRepository()
        published = []

        async def publisher(payload):
            await asyncio.sleep(0)
            published.append(payload)

        settings = Settings("123:test", "https://example.test", "bot", 3600, ":memory:", "CRITICAL")
        service = BotService(repo, settings, publisher)
        first = await service.publish_if_needed(repo.state)
        second = await service.publish_if_needed(repo.state)

        assert first is True
        assert second is True
        assert len(published) == 1
        assert published[0].schema_version == 1
        assert str(published[0].task_id) == "8c2f71d4-8e32-4eab-86d4-c2151fee72b1"
        assert repo.mark_count == 1

    asyncio.run(run())


def test_failed_publish_is_not_marked_and_recovery_can_retry() -> None:
    async def run():
        repo = PublisherRepository()
        attempts = 0

        async def failing_publisher(_payload):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("broker unavailable")

        settings = Settings("123:test", "https://example.test", "bot", 3600, ":memory:", "CRITICAL")
        service = BotService(repo, settings, failing_publisher)
        assert await service.publish_if_needed(repo.state) is False
        assert repo.state.published_at is None
        assert repo.mark_count == 0

        async def working_publisher(_payload):
            nonlocal attempts
            attempts += 1

        service.publisher = working_publisher
        await service.recover_pending_tasks()
        assert attempts == 2
        assert repo.mark_count == 1
        assert repo.state.published_at is not None

    asyncio.run(run())


def test_parallel_publication_of_same_task_is_serialized() -> None:
    async def run():
        repo = PublisherRepository()
        published = 0

        async def publisher(_payload):
            nonlocal published
            await asyncio.sleep(0.01)
            published += 1

        settings = Settings("123:test", "https://example.test", "bot", 3600, ":memory:", "CRITICAL")
        service = BotService(repo, settings, publisher)
        results = await asyncio.gather(
            service.publish_if_needed(repo.state),
            service.publish_if_needed(repo.state),
        )
        assert results == [True, True]
        assert published == 1
        assert repo.mark_count == 1

    asyncio.run(run())


def test_start_handler_greets_player_in_demo_mode() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from dev_support import DemoRepository

    async def run() -> None:
        settings = Settings(
            "123:test", "", "CarHuntGameBot", 3600, ":memory:", "CRITICAL", "demo"
        )
        service = BotService(DemoRepository(), settings)
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            from_user=SimpleNamespace(id=9001, first_name="Test", last_name=None, username="test"),
            answer=AsyncMock(),
        )

        await service.router.handlers[0](message)

        sent_text = message.answer.await_args.args[0]
        assert "Добро пожаловать в Car Hunt" in sent_text
        assert "демонстрационный режим" in sent_text
        assert message.answer.await_args.kwargs["reply_markup"] is None

    asyncio.run(run())


def test_demo_photo_handler_does_not_claim_that_image_was_queued() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from dev_support import DemoRepository

    async def run() -> None:
        settings = Settings(
            "123:test", "", "CarHuntGameBot", 3600, ":memory:", "CRITICAL", "demo"
        )
        service = BotService(DemoRepository(), settings)
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private", id=9001),
            from_user=SimpleNamespace(id=9001, first_name="Test", last_name=None, username="test"),
            photo=[SimpleNamespace(file_size=1024, file_id="file", file_unique_id="unique")],
            media_group_id=None,
            message_id=77,
            answer=AsyncMock(),
        )

        await service.router.handlers[6](message)

        replies = [call.args[0] for call in message.answer.await_args_list]
        assert any("внешним сервисом" in reply for reply in replies)
        assert any("обработка пока отключена" in reply for reply in replies)
        assert not any("Фото принято на обработку" in reply for reply in replies)

    asyncio.run(run())
