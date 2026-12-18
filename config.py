"""Configuration shared by the Telegram bot and FastAPI process."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class Settings:
    telegram_bot_token: str
    mini_app_url: str
    bot_username: str
    init_data_max_age_seconds: int
    db_path: str
    log_level: str
    app_mode: str = "production"
    telegram_proxy_url: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        try:
            max_age = int(os.getenv("INIT_DATA_MAX_AGE_SECONDS", "3600"))
        except ValueError as exc:
            raise ValueError("INIT_DATA_MAX_AGE_SECONDS must be an integer") from exc
        if max_age <= 0:
            raise ValueError("INIT_DATA_MAX_AGE_SECONDS must be positive")

        mode = os.getenv("APP_MODE", "production").strip().lower()
        if mode not in {"demo", "production"}:
            raise ValueError("APP_MODE must be either 'demo' or 'production'")

        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            mini_app_url=os.getenv("MINI_APP_URL", "").strip().rstrip("/"),
            bot_username=os.getenv("BOT_USERNAME", "CarHuntGameBot").strip().removeprefix("@"),
            init_data_max_age_seconds=max_age,
            db_path=os.getenv("DB_PATH", "./state/game.db").strip(),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            app_mode=mode,
            telegram_proxy_url=os.getenv("TELEGRAM_PROXY_URL", "").strip(),
        )

    @property
    def mini_app_enabled(self) -> bool:
        parsed = urlparse(self.mini_app_url)
        return parsed.scheme == "https" and bool(parsed.netloc)

    @property
    def demo_mode(self) -> bool:
        return self.app_mode == "demo"


def validate_bot_token(settings: Settings) -> None:
    token = settings.telegram_bot_token
    if not token or not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{20,}", token):
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is missing or malformed. Copy .env.example to .env "
            "and enter the NEW token from BotFather. Never commit .env."
        )


def create_telegram_bot(settings: Settings) -> Bot:
    session = AiohttpSession(proxy=settings.telegram_proxy_url or None)
    return Bot(token=settings.telegram_bot_token, session=session)
