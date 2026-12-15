"""Telegram-facing text and the shared worker outcome formatter."""

from __future__ import annotations

from typing import Any

from integration import get_field


OUTCOME_MESSAGES = {
    "duplicate_photo": "Этот снимок уже есть в твоей коллекции.",
    "not_car": "На фото не найден автомобиль. Попробуй другой снимок.",
    "unrecognized": "Не удалось определить марку и модель. Попробуй фото с другого ракурса.",
    "not_in_catalog": "Не нашли подходящую модель в каталоге.",
    "ambiguous": "Нашли несколько похожих моделей. Попробуй другой снимок.",
    "photo_invalid": "Не удалось открыть фото. Отправь его заново.",
    "photo_unavailable": "Не удалось открыть фото. Отправь его заново.",
    "recognition_unavailable": "Сейчас не удалось обработать фото. Попробуй позже.",
    "invalid_llm_response": "Сейчас не удалось обработать фото. Попробуй позже.",
    "internal_error": "Сейчас не удалось обработать фото. Попробуй позже.",
}

RARITY_LABELS = {
    "common": "Обычная",
    "uncommon": "Необычная",
    "rare": "Редкая",
    "epic": "Эпическая",
    "legendary": "Легендарная",
}


def format_outcome(outcome: Any) -> str:
    """Format the worker result according to section 4 of the technical brief."""
    code = str(get_field(outcome, "code", "internal_error"))
    if code == "found":
        capture = get_field(outcome, "capture")
        if capture is None:
            return OUTCOME_MESSAGES["internal_error"]
        brand = get_field(capture, "brand", "") or "Неизвестная марка"
        model = get_field(capture, "model", "") or "Неизвестная модель"
        generation = get_field(capture, "generation")
        title = f"{brand} {model}" + (f" · {generation}" if generation else "")
        price = get_field(capture, "price_usd", 0)
        rarity = get_field(capture, "rarity", "common")
        points = get_field(capture, "points", 0)
        total = get_field(outcome, "total_points")
        return (
            "Новая находка!\n\n"
            f"🚘 {title}\n"
            f"💵 Цена по каталогу: ${int(price):,}\n"
            f"💎 Редкость: {RARITY_LABELS.get(str(rarity), str(rarity))}\n"
            f"⭐ Награда: +{int(points)} очков\n"
            f"🏆 Всего очков: {int(total or 0)}"
        )
    return OUTCOME_MESSAGES.get(code, OUTCOME_MESSAGES["internal_error"])


def format_profile(profile: Any) -> str:
    user = get_field(profile, "user")
    name = get_field(user, "display_name", "Игрок") or "Игрок"
    points = int(get_field(profile, "total_points", 0) or 0)
    captures = int(get_field(profile, "capture_count", 0) or 0)
    models = int(get_field(profile, "distinct_models", 0) or 0)
    return (
        f"Профиль: {name}\n\n"
        f"⭐ Очки: {points}\n"
        f"🚘 Находок: {captures}\n"
        f"🏷 Разных моделей: {models}"
    )


def format_leaderboard(rows: list[Any]) -> str:
    if not rows:
        return "Пока рейтинг пуст. Отправь первое фото и стань первым!"
    lines = ["🏆 Общий рейтинг Car Hunt", ""]
    for place, row in enumerate(rows, start=1):
        name = get_field(row, "display_name") or get_field(row, "username") or "Игрок"
        points = int(get_field(row, "total_points", 0) or 0)
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(place, f"{place}.")
        lines.append(f"{medal} {name} — {points} очков")
    return "\n".join(lines)
