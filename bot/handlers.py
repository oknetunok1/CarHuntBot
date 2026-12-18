"""Handlers for the Car Hunt Telegram bot."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from bot.keyboards import collection_keyboard, start_keyboard
from bot.messages import format_leaderboard, format_profile
from config import Settings
from integration import (
    IntegrationError,
    get_field,
    recognition_task_payload,
    repo_call,
    task_id_from_state,
)

logger = logging.getLogger(__name__)
MAX_PHOTO_BYTES = 5 * 1024 * 1024
RECOVERY_INTERVAL_SECONDS = 15


class BotService:
    def __init__(
        self,
        repository: Any,
        settings: Settings,
        publisher: Callable[[Any], Any] | None = None,
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.publisher = publisher
        self.router = Router(name="car_hunt")
        self._task_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._notice_sent: set[int] = set()
        self._register_handlers()

    @staticmethod
    def _display_name(user: Any) -> str:
        parts = [getattr(user, "first_name", None), getattr(user, "last_name", None)]
        name = " ".join(part.strip() for part in parts if isinstance(part, str) and part.strip())
        return name or getattr(user, "username", None) or f"Игрок {user.id}"

    async def _user_id(self, telegram_user: Any) -> int:
        user = await repo_call(
            self.repository,
            "register_user",
            telegram_id=int(telegram_user.id),
            username=getattr(telegram_user, "username", None),
            display_name=self._display_name(telegram_user),
        )
        return int(get_field(user, "id"))

    async def _get_publisher(self) -> Callable[[Any], Any]:
        if self.publisher is not None:
            return self.publisher
        try:
            module = importlib.import_module("messaging.producer")
            publish = module.publish_task
        except (ImportError, AttributeError) as exc:
            raise IntegrationError(
                "Не найден messaging/producer.py участника №3 с async publish_task(task)."
            ) from exc
        self.publisher = publish
        return publish

    async def publish_if_needed(self, task_state: Any) -> bool:
        task_id = task_id_from_state(task_state)
        if not task_id:
            logger.error("Created task has no task_id; publication skipped")
            return False

        async with self._task_locks[task_id]:
            latest = await repo_call(self.repository, "get_task", task_id)
            if latest is None:
                return False
            if get_field(latest, "published_at") is not None:
                return True
            status = get_field(latest, "status", "pending")
            if status not in {"pending", "processing"}:
                return False

            try:
                publish = await self._get_publisher()
                payload = recognition_task_payload(latest)
                result = publish(payload)
                if inspect.isawaitable(result):
                    await result
                await repo_call(self.repository, "mark_published", task_id)
                logger.info("task_id=%s publication=confirmed", task_id)
                return True
            except Exception as exc:  # noqa: BLE001 - Leave failed publications pending for retry.
                logger.warning(
                    "task_id=%s publication=unconfirmed error_type=%s",
                    task_id,
                    type(exc).__name__,
                )
                return False

    async def recover_pending_tasks(self) -> None:
        try:
            tasks = await repo_call(self.repository, "list_unpublished_tasks", limit=20)
        except Exception as exc:  # noqa: BLE001 - Retry the repository scan on the next interval.
            logger.error("Pending-task scan failed: %s", type(exc).__name__)
            return
        for task in tasks or []:
            await self.publish_if_needed(task)

    async def publisher_recovery_loop(self) -> None:
        while True:
            await asyncio.sleep(RECOVERY_INTERVAL_SECONDS)
            await self.recover_pending_tasks()

    async def _show_collection(self, message: Message, user_id: int, offset: int) -> None:
        page = await repo_call(self.repository, "get_collection", user_id, limit=1, offset=offset)
        total = int(get_field(page, "total", 0) or 0)
        items = get_field(page, "items", []) or []
        if total <= 0 or not items:
            await message.answer("Пока нет находок. Отправь фото автомобиля.")
            return

        capture = items[0]
        brand = get_field(capture, "brand", "") or "Неизвестная марка"
        model = get_field(capture, "model", "") or "Неизвестная модель"
        generation = get_field(capture, "generation")
        price = int(get_field(capture, "price_usd", 0) or 0)
        rarity = get_field(capture, "rarity", "common")
        points = int(get_field(capture, "points", 0) or 0)
        created_at = get_field(capture, "created_at", "") or ""
        title = f"{brand} {model}" + (f" · {generation}" if generation else "")
        caption = (
            f"🚘 {title}\n"
            f"💵 ${price:,}\n"
            f"💎 {rarity}\n"
            f"⭐ {points} очков\n"
            f"Находка {offset + 1} из {total}\n"
            f"{created_at}"
        )
        keyboard = collection_keyboard(offset, total)
        photo_file_id = get_field(capture, "photo_file_id")
        if photo_file_id:
            try:
                await message.answer_photo(
                    photo=photo_file_id,
                    caption=caption[:1024],
                    reply_markup=keyboard,
                )
                return
            except TelegramAPIError:
                logger.info("Capture photo unavailable in Telegram; text fallback used")
        await message.answer(caption + "\n\nФото сейчас недоступно.", reply_markup=keyboard)

    def _register_handlers(self) -> None:
        @self.router.message(CommandStart())
        async def start_handler(message: Message) -> None:
            if message.chat.type != "private":
                await message.answer("Car Hunt работает в личном чате с ботом.")
                return
            await self._user_id(message.from_user)
            self._notice_sent.add(message.from_user.id)
            text = (
                "Добро пожаловать в Car Hunt! 🚘\n\n"
                "Фотографируй автомобили из безопасных общедоступных мест и отправляй "
                "одиночный снимок сюда обычным фото (до 5 МиБ). После обработки "
                "удачные находки попадут в твою коллекцию, а очки — в общий рейтинг.\n\n"
                "Важно: снимок будет передан внешнему сервису распознавания автомобилей. "
                "Номера и геолокация не собираются.\n\n"
                "Команды: /collection, /profile, /leaderboard, /help."
            )
            if self.settings.demo_mode:
                text += (
                    "\n\nСейчас включён демонстрационный режим: меню и экраны доступны, "
                    "но сохранение находок и распознавание подключатся после интеграции "
                    "модулей базы данных и RabbitMQ."
                )
            await message.answer(text, reply_markup=start_keyboard(self.settings))

        @self.router.message(Command("help"))
        async def help_handler(message: Message) -> None:
            await message.answer(
                "Как играть в Car Hunt:\n"
                "1. Найди автомобиль и сфотографируй его из безопасного общедоступного места.\n"
                "2. Отправь один снимок в этот личный чат как обычное фото (до 5 МиБ).\n"
                "3. Дождись результата распознавания. За модель из каталога начисляются очки.\n"
                "4. Открой /collection, /profile или /leaderboard.\n\n"
                "Снимки обрабатываются внешним сервисом распознавания. Альбомы, "
                "документы и видео пока не поддерживаются."
            )

        @self.router.message(Command("collection"))
        async def collection_handler(message: Message) -> None:
            if message.chat.type != "private":
                await message.answer("Открой коллекцию в личном чате с ботом.")
                return
            try:
                user_id = await self._user_id(message.from_user)
                await self._show_collection(message, user_id, 0)
            except Exception as exc:
                logger.exception("Collection command failed: %s", type(exc).__name__)
                await message.answer("Не удалось загрузить коллекцию. Попробуй позже.")

        @self.router.callback_query(F.data.startswith("collection:"))
        async def collection_callback(callback: CallbackQuery) -> None:
            if callback.message is None or callback.message.chat.type != "private":
                await callback.answer("Открой коллекцию в личном чате.", show_alert=True)
                return
            if callback.message.chat.id != callback.from_user.id:
                await callback.answer("Эта кнопка доступна только её владельцу.", show_alert=True)
                return
            try:
                offset = int(callback.data.split(":", 1)[1])
            except (ValueError, IndexError):
                await callback.answer("Некорректная страница.", show_alert=True)
                return
            user_id = await self._user_id(callback.from_user)
            page = await repo_call(
                self.repository, "get_collection", user_id, limit=1, offset=max(0, offset)
            )
            total = int(get_field(page, "total", 0) or 0)
            if offset < 0 or offset >= total:
                await callback.answer("Такой страницы нет.", show_alert=True)
                return
            await callback.answer()
            try:
                await callback.message.delete()
            except TelegramAPIError:
                pass
            await self._show_collection(callback.message, user_id, offset)

        @self.router.message(Command("profile"))
        async def profile_handler(message: Message) -> None:
            if message.chat.type != "private":
                await message.answer("Открой профиль в личном чате с ботом.")
                return
            try:
                user_id = await self._user_id(message.from_user)
                profile = await repo_call(self.repository, "get_profile", user_id)
                await message.answer(format_profile(profile))
            except Exception as exc:
                logger.exception("Profile command failed: %s", type(exc).__name__)
                await message.answer("Не удалось загрузить профиль. Попробуй позже.")

        @self.router.message(Command("leaderboard"))
        async def leaderboard_handler(message: Message) -> None:
            try:
                rows = await repo_call(self.repository, "get_leaderboard", limit=10)
                await message.answer(format_leaderboard(rows or []))
            except Exception as exc:
                logger.exception("Leaderboard command failed: %s", type(exc).__name__)
                await message.answer("Не удалось загрузить рейтинг. Попробуй позже.")

        @self.router.message(F.photo)
        async def photo_handler(message: Message) -> None:
            if message.chat.type != "private":
                await message.answer("Отправляй фото Car Hunt в личный чат с ботом.")
                return
            if message.media_group_id:
                await message.answer(
                    "Альбомы пока не поддерживаются. Отправь один снимок автомобиля отдельно."
                )
                return
            if message.from_user.id not in self._notice_sent:
                await message.answer(
                    "Важно: снимок будет обработан внешним сервисом распознавания автомобилей."
                )
                self._notice_sent.add(message.from_user.id)

            photo = message.photo[-1]
            file_size = photo.file_size
            if file_size is None:
                try:
                    telegram_file = await message.bot.get_file(photo.file_id)
                    file_size = telegram_file.file_size
                except TelegramAPIError:
                    await message.answer("Не удалось проверить размер фото. Отправь его ещё раз.")
                    return
            if file_size is None:
                await message.answer(
                    "Не удалось определить размер фотографии. Отправь снимок ещё раз."
                )
                return
            if file_size > MAX_PHOTO_BYTES:
                await message.answer(
                    "Отправь один снимок автомобиля обычным фото, размером до 5 МиБ."
                )
                return
            if self.settings.demo_mode:
                await message.answer(
                    "Фото получено, но обработка пока отключена в демонстрационном режиме. "
                    "После подключения database/repository.py и messaging/producer.py "
                    "можно будет отправлять снимки на распознавание."
                )
                return

            try:
                user_id = await self._user_id(message.from_user)
                duplicate = await repo_call(
                    self.repository,
                    "was_captured",
                    user_id,
                    photo_unique_id=photo.file_unique_id,
                )
                if duplicate:
                    await message.answer("Этот снимок уже есть в твоей коллекции.")
                    return

                # Check the producer before writing a pending task. This avoids
                # accumulating unrecoverable tasks while participant 3's module
                # is not yet present.
                await self._get_publisher()
                task_state = await repo_call(
                    self.repository,
                    "create_task",
                    user_id,
                    int(message.chat.id),
                    int(message.message_id),
                    photo.file_id,
                    photo.file_unique_id,
                )
            except IntegrationError as exc:
                logger.warning("Photo intake is not integrated: %s", type(exc).__name__)
                await message.answer(
                    "Приём фотографий пока не подключён: ожидается модуль очереди RabbitMQ. "
                    "Остальные команды бота доступны."
                )
                return
            except Exception as exc:
                logger.exception("Photo intake failed: %s", type(exc).__name__)
                await message.answer("Не удалось принять фото. Попробуй отправить его ещё раз.")
                return

            published = await self.publish_if_needed(task_state)
            if published:
                await message.answer(
                    "Фото принято на обработку. Результат придёт отдельным сообщением."
                )
            else:
                await message.answer(
                    "Приём пока не подтверждён. Попробуем поставить фото в очередь снова."
                )

        @self.router.message(
            F.document | F.video | F.animation | F.audio | F.voice | F.video_note | F.sticker
        )
        async def unsupported_attachment_handler(message: Message) -> None:
            await message.answer(
                "Отправь один снимок автомобиля обычным фото, размером до 5 МиБ. "
                "Документы, видео и альбомы пока не поддерживаются."
            )

        @self.router.message(F.text & ~F.text.startswith("/"))
        async def text_handler(message: Message) -> None:
            await message.answer(
                "Чтобы добавить автомобиль, отправь его фотографию. Список команд: /help."
            )
