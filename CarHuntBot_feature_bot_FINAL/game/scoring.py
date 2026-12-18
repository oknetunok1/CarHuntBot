"""Редкость и очки по цене из каталога (раздел 7 ТЗ)."""

from __future__ import annotations

from shared.schemas import Reward

# (нижняя граница цены включительно, rarity, очки), от высшей редкости к низшей
RARITY_TIERS: tuple[tuple[int, str, int], ...] = (
    (500_000, "legendary", 300),
    (200_000, "epic", 150),
    (80_000, "rare", 50),
    (40_000, "uncommon", 25),
    (1, "common", 10),
)

RARITY_TITLES: dict[str, str] = {
    "common": "Обычная",
    "uncommon": "Необычная",
    "rare": "Редкая",
    "epic": "Эпическая",
    "legendary": "Легендарная",
}


class InvalidPriceError(ValueError):
    """Цена в каталоге невалидна: ошибка данных, награду не считаем."""


def calculate_reward(price_usd: int) -> Reward:
    if type(price_usd) is not int or price_usd <= 0:
        raise InvalidPriceError("price_usd must be a positive integer")
    for lower_bound, rarity, points in RARITY_TIERS:
        if price_usd >= lower_bound:
            return Reward(rarity=rarity, points=points)  # type: ignore[arg-type]
    raise AssertionError("unreachable: lowest tier starts at 1")
