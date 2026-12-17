"""Нормализация названий и сопоставление ответа LLM с каталогом.

Алгоритм: раздел 7 ТЗ. Все функции чистые (кроме разовой загрузки файла
алиасов), SQL здесь нет: кандидатов отдаёт репозиторий №3.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz

from shared.schemas import Car, MatchResult, Recognition

FUZZY_THRESHOLD = 90.0
MIN_SCORE_GAP = 5.0
DEFAULT_ALIASES_PATH = Path(__file__).with_name("aliases.json")

# Токены, различающие комплектации. Разница в них блокирует нечёткое
# совпадение: за «911 Turbo» нельзя засчитать «911 Turbo S». Лучше потерять
# находку, чем начислить очки за другую модель. Исправляется алиасом.
DISTINGUISHING_TOKENS = frozenset(
    {
        "s", "cs", "gt", "gts", "gtr", "rs", "amg", "m", "turbo", "sport",
        "sports", "coupe", "convertible", "cabrio", "cabriolet", "spider",
        "spyder", "roadster", "touring", "avant", "estate", "wagon", "hybrid",
        "electric", "ev", "phev", "type", "r", "competition", "performance",
        "performante", "pista", "superleggera", "svj", "sv", "ss", "trd",
        "nismo", "base", "limited", "premium", "luxury", "platinum", "lwb",
    }
)  # fmt: skip


def normalize_car_name(value: str) -> str:
    """NFKC, casefold, пунктуация и дефисы в пробелы, схлопывание пробелов.

    Буквы, цифры и отличающие токены (S, CS, AMG) сохраняются.
    """
    if not isinstance(value, str):
        raise TypeError("value must be str")
    text = unicodedata.normalize("NFKC", value)
    text = unicodedata.normalize("NFKC", text.casefold())
    chars = [ch if unicodedata.category(ch)[0] in "LNM" else " " for ch in text]
    return " ".join("".join(chars).split())


# --- алиасы ----------------------------------------------------------------


@dataclass(frozen=True)
class ModelAlias:
    model: str  # нормализованная целевая модель
    generation: str | None  # подставляется, только если LLM не дал поколение
    when_generation: str | None  # применять, только если поколение совпадает


@dataclass(frozen=True)
class AliasTable:
    brands: Mapping[str, str]  # нормализованный алиас -> канонический brand_key
    models: Mapping[tuple[str, str], tuple[ModelAlias, ...]]
    names_by_brand: Mapping[str, frozenset[str]]  # brand_key -> все его написания


EMPTY_ALIASES = AliasTable({}, {}, {})


def load_aliases(path: Path | str) -> AliasTable:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    brands: dict[str, str] = {}
    for raw_alias, raw_target in data.get("brands", {}).items():
        alias, target = normalize_car_name(raw_alias), normalize_car_name(raw_target)
        if not alias or not target:
            raise ValueError(f"empty brand alias: {raw_alias!r} -> {raw_target!r}")
        if alias != target:
            brands[alias] = target
    chained = set(brands) & set(brands.values())
    if chained:
        raise ValueError(f"brand alias chains are not allowed: {sorted(chained)}")

    names: dict[str, set[str]] = {}
    for alias, target in brands.items():
        names.setdefault(target, {target}).add(alias)

    models: dict[tuple[str, str], list[ModelAlias]] = {}
    for entry in data.get("models", []):
        brand_norm = normalize_car_name(entry["brand"])
        brand_key = brands.get(brand_norm, brand_norm)
        alias = normalize_car_name(entry["alias"])
        model = normalize_car_name(entry["model"])
        if not alias or not model:
            raise ValueError(f"empty model alias: {entry!r}")
        generation = (
            normalize_car_name(entry["generation"]) if entry.get("generation") else None
        )
        when = (
            normalize_car_name(entry["when_generation"])
            if entry.get("when_generation")
            else None
        )
        models.setdefault((brand_key, alias), []).append(
            ModelAlias(model, generation, when)
        )

    return AliasTable(
        brands,
        {k: tuple(v) for k, v in models.items()},
        {k: frozenset(v) for k, v in names.items()},
    )


@lru_cache(maxsize=1)
def get_default_aliases() -> AliasTable:
    return load_aliases(DEFAULT_ALIASES_PATH)


# --- ключи ----------------------------------------------------------------


def canonical_brand_key(brand: str, aliases: AliasTable | None = None) -> str:
    table = aliases if aliases is not None else get_default_aliases()
    normalized = normalize_car_name(brand)
    return table.brands.get(normalized, normalized)


def _strip_brand_prefix(model_norm: str, brand_names: Iterable[str]) -> str:
    for name in sorted(set(brand_names), key=len, reverse=True):
        if name and model_norm.startswith(name + " "):
            rest = model_norm[len(name) :].strip()
            if rest:
                return rest
    return model_norm


def make_keys(
    brand: str,
    model: str,
    generation: str | None = None,
    *,
    aliases: AliasTable | None = None,
) -> tuple[str, str, str]:
    """(brand_key, model_key, generation_key) для строки каталога.

    Используется prepare_dataset и import_dataset (№3), чтобы ключи каталога
    и ответа LLM считались одинаково. Алиасы моделей в каталоге не применяются.
    """
    table = aliases if aliases is not None else get_default_aliases()
    brand_norm = normalize_car_name(brand)
    brand_key = table.brands.get(brand_norm, brand_norm)
    names = {brand_norm, brand_key} | set(table.names_by_brand.get(brand_key, ()))
    model_key = _strip_brand_prefix(normalize_car_name(model), names)
    generation_key = normalize_car_name(generation) if generation else ""
    return brand_key, model_key, generation_key


@dataclass(frozen=True)
class CarQuery:
    brand_key: str
    model_key: str
    generation_key: str  # "" = поколение неизвестно


def build_query(
    recognition: Recognition, aliases: AliasTable | None = None
) -> CarQuery | None:
    """Ключи ответа LLM. None, если марки или модели нет (даже после очистки)."""
    if not recognition.is_car or not recognition.brand or not recognition.model:
        return None
    table = aliases if aliases is not None else get_default_aliases()
    brand_key, model_key, generation_key = make_keys(
        recognition.brand, recognition.model, recognition.generation, aliases=table
    )
    if not brand_key or not model_key:
        return None

    candidates = table.models.get((brand_key, model_key), ())
    chosen = next(
        (
            a
            for a in candidates
            if a.when_generation and a.when_generation == generation_key
        ),
        None,
    ) or next((a for a in candidates if a.when_generation is None), None)
    if chosen is not None:
        model_key = chosen.model
        if not generation_key and chosen.generation:
            generation_key = chosen.generation
    return CarQuery(brand_key, model_key, generation_key)


# --- сопоставление ---------------------------------------------------------

_NOT_IN_CATALOG = MatchResult(code="not_in_catalog", car=None)
_AMBIGUOUS = MatchResult(code="ambiguous", car=None)


def find_matching_car(
    recognition: Recognition,
    candidates: Sequence[Car],
    *,
    aliases: AliasTable | None = None,
    threshold: float = FUZZY_THRESHOLD,
    min_gap: float = MIN_SCORE_GAP,
) -> MatchResult:
    query = build_query(recognition, aliases)
    if query is None:
        raise ValueError("recognition has no usable brand and model")

    pool = [c for c in candidates if c.brand_key == query.brand_key]
    pool = _filter_generation(pool, query.generation_key)
    if not pool:
        return _NOT_IN_CATALOG

    exact = [c for c in pool if c.model_key == query.model_key]
    if len(exact) == 1:
        return MatchResult(code="matched", car=exact[0])
    if len(exact) > 1:
        return _AMBIGUOUS

    scored = sorted(
        (
            (fuzz.ratio(query.model_key, c.model_key), c)
            for c in pool
            if not _blocked(query.model_key, c.model_key)
        ),
        key=lambda pair: (-pair[0], pair[1].id),
    )
    if not scored or scored[0][0] < threshold:
        return _NOT_IN_CATALOG
    if len(scored) > 1 and scored[0][0] - scored[1][0] < min_gap:
        return _AMBIGUOUS
    return MatchResult(code="matched", car=scored[0][1])


def _filter_generation(pool: list[Car], generation_key: str) -> list[Car]:
    if not generation_key:
        return pool
    same = [c for c in pool if c.generation_key == generation_key]
    if same:
        return same
    return [c for c in pool if c.generation_key == ""]


def _blocked(query_model: str, candidate_model: str) -> bool:
    """Числовые токены и отличители комплектации должны совпадать полностью."""
    q, c = set(query_model.split()), set(candidate_model.split())
    if {t for t in q if any(ch.isdigit() for ch in t)} != {
        t for t in c if any(ch.isdigit() for ch in t)
    }:
        return True
    return (q & DISTINGUISHING_TOKENS) != (c & DISTINGUISHING_TOKENS)
