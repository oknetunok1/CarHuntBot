"""Inline and reply keyboards used by the bot."""

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from config import Settings


def start_keyboard(settings: Settings) -> ReplyKeyboardMarkup | None:
    if not settings.mini_app_enabled:
        return None
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="Открыть Car Hunt",
                    web_app=WebAppInfo(url=settings.mini_app_url),
                )
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def collection_keyboard(offset: int, total: int) -> InlineKeyboardMarkup:
    buttons: list[InlineKeyboardButton] = []
    if offset > 0:
        buttons.append(
            InlineKeyboardButton(text="← Назад", callback_data=f"collection:{offset - 1}")
        )
    if offset + 1 < total:
        buttons.append(
            InlineKeyboardButton(text="Вперёд →", callback_data=f"collection:{offset + 1}")
        )
    rows = [buttons] if buttons else []
    return InlineKeyboardMarkup(inline_keyboard=rows)
