"""Решение игры по ответу LLM: что считать находкой и сколько она стоит.

Три разные вещи (раздел 3, защита):
  1. ответ LLM (Recognition) — только заявление модели, без цены;
  2. совпадение в каталоге (MatchResult) — единственный источник цены;
  3. награда (Reward) — считается из цены каталога и записывается
     репозиторием №3 в транзакции save_capture.
Модуль чистый: SQL и сеть вызывает worker.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from game.matching import AliasTable, build_query, find_matching_car
from game.scoring import calculate_reward
from shared.schemas import Car, Recognition, Reward

DecisionCode = Literal[
    "found", "not_car", "unrecognized", "not_in_catalog", "ambiguous"
]


@dataclass(frozen=True)
class GameDecision:
    code: DecisionCode  # совпадает с outcome_code из раздела 4
    car: Car | None = None  # только при found
    reward: Reward | None = None  # только при found


def catalog_lookup_key(
    recognition: Recognition, aliases: AliasTable | None = None
) -> str | None:
    """brand_key для repository.get_catalog_candidates; None, если искать нечего."""
    query = build_query(recognition, aliases)
    return query.brand_key if query is not None else None


def decide(
    recognition: Recognition,
    candidates: Sequence[Car],
    *,
    aliases: AliasTable | None = None,
) -> GameDecision:
    """Итог игры. candidates = get_catalog_candidates(catalog_lookup_key(...)).

    InvalidPriceError при битой цене каталога не перехватывается: для worker
    это internal_error, а не ответ игроку.
    """
    if not recognition.is_car:
        return GameDecision("not_car")
    if build_query(recognition, aliases) is None:
        return GameDecision("unrecognized")

    match = find_matching_car(recognition, candidates, aliases=aliases)
    if match.code != "matched" or match.car is None:
        return GameDecision(match.code)  # type: ignore[arg-type]
    return GameDecision("found", match.car, calculate_reward(match.car.price_usd))
