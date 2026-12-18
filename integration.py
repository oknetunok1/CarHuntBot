"""Small compatibility layer for the modules owned by participants 2 and 3.

Repository methods in the specification are synchronous. They are always run
in a worker thread so sqlite3 never blocks the asyncio event loop.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
from dataclasses import asdict, is_dataclass
from typing import Any


class IntegrationError(RuntimeError):
    """Raised when a teammate-owned integration module is unavailable."""


def load_repository(db_path: str) -> Any:
    try:
        module = importlib.import_module("database.repository")
    except ImportError as exc:
        raise IntegrationError(
            "Не найден database/repository.py участника №2. "
            "Добавьте модуль в общий проект и повторите запуск."
        ) from exc
    return module.SqliteRepository(db_path)


async def repo_call(repository: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
    method = getattr(repository, method_name, None)
    if method is None:
        raise IntegrationError(
            f"В database/repository.py отсутствует функция {method_name}(). "
            "Сверьте интерфейс с integration_contract.md."
        )
    if inspect.iscoroutinefunction(method):
        return await method(*args, **kwargs)
    result = await asyncio.to_thread(method, *args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def get_field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def to_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="python")
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "_asdict"):
        return value._asdict()
    fields = (
        "schema_version",
        "id",
        "task_id",
        "user_id",
        "telegram_id",
        "username",
        "display_name",
        "brand",
        "model",
        "generation",
        "price_usd",
        "rarity",
        "points",
        "photo_file_id",
        "photo_unique_id",
        "created_at",
        "total_points",
        "capture_count",
        "distinct_models",
        "total",
        "offset",
        "limit",
        "status",
        "attempts",
        "published_at",
        "outcome_code",
        "notification_state",
        "notification_attempts",
        "chat_id",
        "telegram_message_id",
    )
    return {field: getattr(value, field) for field in fields if hasattr(value, field)}


def recognition_task_payload(task_state: Any) -> Any:
    """Extract the shared DTO and validate it when shared.schemas is available."""
    task = get_field(task_state, "task")
    if task is None:
        task = task_state
    if hasattr(task, "model_dump"):
        payload = task.model_dump(mode="python")
    elif is_dataclass(task):
        payload = asdict(task)
    elif isinstance(task, dict):
        payload = dict(task)
    else:
        payload = to_mapping(task)

    try:
        schemas = importlib.import_module("shared.schemas")
        dto_type = getattr(schemas, "RecognitionTaskV1", None)
        if dto_type is not None:
            if hasattr(dto_type, "model_validate"):
                return dto_type.model_validate(payload)
            return dto_type(**payload)
    except ImportError:
        # The contract permits dict-like DTOs while the shared module is being
        # merged. Participant 3 should validate the exact schema at the queue edge.
        pass
    return payload


def task_id_from_state(task_state: Any) -> str | None:
    task = get_field(task_state, "task")
    task_id = get_field(task, "task_id") if task is not None else None
    task_id = task_id or get_field(task_state, "task_id")
    return str(task_id) if task_id else None
