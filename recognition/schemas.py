"""Схема ответа LLM и локальная проверка (раздел 4 и 7 ТЗ).

Провайдеру отправляется RECOGNITION_JSON_SCHEMA, но ответ всегда проверяется
здесь: адаптер не доверяет провайдеру.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from recognition.errors import InvalidLLMResponseError
from shared.schemas import Recognition

FIELDS = ("is_car", "brand", "model", "generation", "color")
MAX_RAW_CHARS = 20_000
MAX_FIELD_CHARS = 100

_NULLABLE_STRING: dict[str, Any] = {"type": ["string", "null"]}

RECOGNITION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_car": {"type": "boolean"},
        "brand": _NULLABLE_STRING,
        "model": _NULLABLE_STRING,
        "generation": _NULLABLE_STRING,
        "color": _NULLABLE_STRING,
    },
    "required": list(FIELDS),
    "additionalProperties": False,
}


def parse_recognition(payload: str | bytes | Mapping[str, Any]) -> Recognition:
    """Проверить ответ LLM и вернуть Recognition.

    Нарушения дают InvalidLLMResponseError с безопасным кодом. Исходный
    ответ в исключение и логи не попадает.
    """
    data = _load(payload)

    if set(data) != set(FIELDS):
        raise InvalidLLMResponseError("llm_schema_mismatch")

    is_car = data["is_car"]
    if type(is_car) is not bool:
        raise InvalidLLMResponseError("llm_wrong_types")

    values: dict[str, str | None] = {}
    for name in FIELDS[1:]:
        values[name] = _clean_string(data[name])

    if not is_car and any(v is not None for v in values.values()):
        raise InvalidLLMResponseError("llm_inconsistent_fields")

    return Recognition(is_car=is_car, **values)


def _load(payload: str | bytes | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(payload, (str, bytes)):
        if len(payload) > MAX_RAW_CHARS:
            raise InvalidLLMResponseError("llm_response_too_large")
        try:
            payload = json.loads(payload)
        except (ValueError, RecursionError):
            raise InvalidLLMResponseError("llm_invalid_json") from None
    if not isinstance(payload, Mapping):
        raise InvalidLLMResponseError("llm_wrong_types")
    return payload


def _clean_string(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidLLMResponseError("llm_wrong_types")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_FIELD_CHARS:
        raise InvalidLLMResponseError("llm_field_too_long")
    return cleaned
