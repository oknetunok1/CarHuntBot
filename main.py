"""Long-polling entry point for the Car Hunt Telegram bot."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo

from bot.handlers import BotService
from config import Settings, create_telegram_bot, validate_bot_token
from integration import load_repository


def _load_active_repository(settings: Settings):
    if settings.demo_mode:
        from dev_support import DemoRepository

        logging.getLogger(__name__).warning(
            "APP_MODE=demo: in-memory data only; photo processing is disabled"
        )
        return DemoRepository()
    return load_repository(settings.db_path)


async def main() -> None:
    settings = Settings.from_env()
    validate_bot_token(settings)
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    repository = _load_active_repository(settings)
    bot = create_telegram_bot(settings)
    dispatcher = Dispatcher()
    service = BotService(repository, settings)
    dispatcher.include_router(service.router)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Запустить Car Hunt"),
            BotCommand(command="help", description="Как играть"),
            BotCommand(command="collection", description="Моя коллекция"),
            BotCommand(command="profile", description="Мой профиль"),
            BotCommand(command="leaderboard", description="Общий рейтинг"),
        ]
    )
    if settings.mini_app_enabled:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="Car Hunt",
                    web_app=WebAppInfo(url=settings.mini_app_url),
                )
            )
        except TelegramAPIError as exc:
            logging.getLogger(__name__).warning(
                "Could not configure Mini App menu button: %s", type(exc).__name__
            )

    if not settings.demo_mode:
        await service.recover_pending_tasks()
        recovery_task = asyncio.create_task(service.publisher_recovery_loop())
    else:
        recovery_task = None

    try:
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        if recovery_task is not None:
            recovery_task.cancel()
            try:
                await recovery_task
            except asyncio.CancelledError:
                pass
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
