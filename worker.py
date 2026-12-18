"""Consume recognition tasks and persist the result before acknowledging delivery."""

import asyncio
import hashlib
import logging
import os
import sqlite3
from io import BytesIO
from time import monotonic

from aio_pika.exceptions import AMQPException
from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramEntityTooLarge,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiohttp import ClientError, ClientResponseError
from PIL import Image

from bot.messages import format_outcome
from config import Settings, create_telegram_bot, validate_bot_token
from database.repository import SqliteRepository
from game.service import catalog_lookup_key, decide
from messaging.consumer import RejectTask, consume_tasks
from recognition.client import AiohttpTransport, RecognitionClient, build_client
from recognition.errors import RecognitionError, TemporaryRecognitionError
from shared.schemas import Outcome, RecognitionTaskV1, TaskState

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTO_PIXELS = 20_000_000
RETRY_DELAYS = (2, 5)


class InvalidPhoto(ValueError):
    pass


class LimitedPhotoBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_PHOTO_BYTES:
            raise InvalidPhoto("photo exceeds the size limit")
        return super().write(data)


def validate_jpeg(data: bytes) -> None:
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            if image.width * image.height > MAX_PHOTO_PIXELS:
                raise InvalidPhoto("photo exceeds the pixel limit")
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise InvalidPhoto("invalid JPEG") from error


def retry_delay(attempt: int, retry_after: float | None = None) -> float | None:
    if attempt >= MAX_ATTEMPTS or (retry_after is not None and retry_after > 30):
        return None
    return max(RETRY_DELAYS[attempt - 1], retry_after or 0)


class Worker:
    def __init__(
        self, repo: SqliteRepository, client: RecognitionClient, bot: Bot, min_interval: float
    ) -> None:
        self.repo = repo
        self.client = client
        self.bot = bot
        self.min_interval = min_interval
        self.next_llm_call = 0.0

    async def handle(self, task: RecognitionTaskV1) -> None:
        task_id = str(task.task_id)
        state = await asyncio.to_thread(self.repo.get_task, task_id)
        if state is None or state.task != task:
            raise RejectTask

        started = monotonic()
        if state.published_at is None:
            await asyncio.to_thread(self.repo.mark_published, task_id)
        if state.outcome_code is not None:
            outcome = await asyncio.to_thread(self.repo.get_outcome, task_id)
            if outcome is None:
                raise RuntimeError("Terminal task is missing its outcome")
        else:
            outcome = await self.process(state)
        await self.notify(task, outcome)
        logger.info(
            "task_id=%s outcome=%s elapsed_seconds=%.3f",
            task_id,
            outcome.code,
            monotonic() - started,
        )

    async def process(self, state: TaskState) -> Outcome:
        task = state.task
        task_id = str(task.task_id)
        while True:
            attempt = await asyncio.to_thread(self.repo.begin_attempt, task_id, MAX_ATTEMPTS)
            if attempt.attempts == state.attempts:
                return await asyncio.to_thread(self.repo.finish_task, task_id, "internal_error")
            state = attempt
            logger.info("task_id=%s attempt=%s", task_id, attempt.attempts)
            try:
                return await self.recognize_and_save(task)
            except InvalidPhoto:
                code, delay = "photo_invalid", None
            except RecognitionError as error:
                code = error.outcome_code
                delay = (
                    retry_delay(attempt.attempts, error.retry_after) if error.retryable else None
                )
            except TelegramEntityTooLarge:
                code, delay = "photo_invalid", None
            except TelegramRetryAfter as error:
                code, delay = "photo_unavailable", retry_delay(attempt.attempts, error.retry_after)
            except ClientResponseError as error:
                retryable = error.status == 429 or error.status >= 500
                retry_after = (error.headers or {}).get("Retry-After", "")
                retry_seconds = int(retry_after) if retry_after.isdecimal() else None
                code = "photo_unavailable"
                delay = retry_delay(attempt.attempts, retry_seconds) if retryable else None
            except (TimeoutError, TelegramNetworkError, TelegramServerError, ClientError):
                code, delay = "photo_unavailable", retry_delay(attempt.attempts)
            except TelegramAPIError:
                code, delay = "photo_unavailable", None
            except sqlite3.Error:
                raise
            except Exception as error:  # noqa: BLE001 - close the task with a safe diagnostic
                logger.error("task_id=%s processing_error=%s", task_id, type(error).__name__)
                code, delay = "internal_error", None

            if delay is None:
                return await asyncio.to_thread(self.repo.finish_task, task_id, code)
            await asyncio.sleep(delay)

    async def recognize_and_save(self, task: RecognitionTaskV1) -> Outcome:
        task_id = str(task.task_id)
        identity = (task.user_id, task.photo_unique_id)
        if await asyncio.to_thread(self.repo.was_captured, *identity):
            return await asyncio.to_thread(self.repo.finish_task, task_id, "duplicate_photo")

        async with asyncio.timeout(15):
            file = await self.bot.get_file(task.photo_file_id)
            if file.file_size is not None and file.file_size > MAX_PHOTO_BYTES:
                raise InvalidPhoto("photo exceeds the size limit")
            if not file.file_path:
                raise InvalidPhoto("Telegram returned no file path")
            with LimitedPhotoBuffer() as buffer:
                await self.bot.download_file(file.file_path, destination=buffer, timeout=15)
                data = buffer.getvalue()

        await asyncio.to_thread(validate_jpeg, data)
        photo_hash = hashlib.sha256(data).hexdigest()
        if await asyncio.to_thread(self.repo.was_captured, *identity, photo_hash):
            return await asyncio.to_thread(self.repo.finish_task, task_id, "duplicate_photo")

        await asyncio.sleep(max(0, self.next_llm_call - monotonic()))
        self.next_llm_call = monotonic() + self.min_interval
        try:
            async with asyncio.timeout(30):
                recognition = await self.client.recognize_car(data)
        except TimeoutError as error:
            raise TemporaryRecognitionError("llm_timeout") from error
        key = catalog_lookup_key(recognition)
        candidates = await asyncio.to_thread(self.repo.get_catalog_candidates, key) if key else []
        decision = decide(recognition, candidates)
        if decision.car is not None and decision.reward is not None:
            return await asyncio.to_thread(
                self.repo.save_capture, task_id, decision.car.id, photo_hash, decision.reward
            )
        return await asyncio.to_thread(self.repo.finish_task, task_id, decision.code)

    async def notify(self, task: RecognitionTaskV1, outcome: Outcome) -> None:
        task_id = str(task.task_id)
        state = await asyncio.to_thread(self.repo.get_task, task_id)
        if state is None:
            raise RuntimeError("Task vanished before notification")
        while state.notification_state == "pending":
            attempt = await asyncio.to_thread(self.repo.begin_notification, task_id, MAX_ATTEMPTS)
            if attempt.notification_attempts == state.notification_attempts:
                break
            state = attempt
            try:
                async with asyncio.timeout(10):
                    await self.bot.send_message(task.chat_id, format_outcome(outcome))
            except TelegramRetryAfter as error:
                delay = retry_delay(attempt.notification_attempts, error.retry_after)
            except (TimeoutError, TelegramNetworkError, TelegramServerError):
                delay = retry_delay(attempt.notification_attempts)
            except TelegramAPIError:
                delay = None
            else:
                await asyncio.to_thread(self.repo.set_notification_state, task_id, "sent")
                return
            if delay is None:
                break
            await asyncio.sleep(delay)
        if state.notification_state == "pending":
            await asyncio.to_thread(self.repo.set_notification_state, task_id, "abandoned")


def recognition_client_from_env() -> RecognitionClient:
    mode = os.getenv("LLM_MODE", "stub")
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if mode.strip().lower() == "live" and provider == "yandex":
        if not os.getenv("YANDEX_API_KEY", "").strip():
            raise ValueError("Set YANDEX_API_KEY for the yandex provider")
        return build_client(
            mode,
            provider=provider,
            model=os.getenv("YANDEX_VISION_MODEL", "qwen3.6-35b-a3b"),
            api_key=os.getenv("YANDEX_API_KEY"),
            yandex_folder_id=os.getenv("YANDEX_FOLDER_ID"),
        )
    model = os.getenv("LLM_MODEL", "").strip()
    base_url = os.getenv("LLM_BASE_URL", "").strip() or None
    if (
        mode.strip().lower() == "live"
        and model == "openrouter/free"
        and base_url != "https://openrouter.ai/api/v1/chat/completions"
    ):
        raise ValueError("Set LLM_BASE_URL=https://openrouter.ai/api/v1/chat/completions")
    proxy = os.getenv("LLM_PROXY_URL", "").strip()
    return build_client(
        mode,
        provider=provider,
        model=model,
        api_key=os.getenv("LLM_API_KEY"),
        base_url=base_url,
        transport=AiohttpTransport(proxy=proxy) if proxy else None,
    )


async def main() -> None:
    settings = Settings.from_env()
    validate_bot_token(settings)
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    client = recognition_client_from_env()
    min_interval = float(os.getenv("LLM_MIN_INTERVAL_SECONDS", "1"))
    if not 0 <= min_interval < float("inf"):
        raise ValueError("LLM_MIN_INTERVAL_SECONDS must be finite and non-negative")
    try:
        async with create_telegram_bot(settings).context() as bot:
            worker = Worker(SqliteRepository(settings.db_path), client, bot, min_interval)
            while True:
                try:
                    await consume_tasks(worker.handle)
                except (sqlite3.Error, AMQPException, OSError) as error:
                    logger.warning("consumer reconnecting after %s", type(error).__name__)
                await asyncio.sleep(5)
    finally:
        if hasattr(client, "aclose"):
            await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
