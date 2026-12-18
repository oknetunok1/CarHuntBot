from __future__ import annotations

from pydantic import ValidationError
import pytest

from shared.schemas import Recognition, RecognitionTaskV1


def test_recognition_task_v1_accepts_contract_payload() -> None:
    task = RecognitionTaskV1(
        schema_version=1,
        task_id="8c2f71d4-8e32-4eab-86d4-c2151fee72b1",
        user_id=42,
        chat_id=12345678,
        photo_file_id="telegram-file-id",
        photo_unique_id="telegram-unique-id",
    )
    assert task.schema_version == 1
    assert task.user_id == 42


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 2},
        {"schema_version": True},
        {"schema_version": 1.0},
        {"user_id": 0},
        {"chat_id": 0},
        {"photo_file_id": ""},
        {"task_id": "not-a-uuid"},
    ],
)
def test_recognition_task_v1_rejects_invalid_contract_payload(changes: dict) -> None:
    payload = {
        "schema_version": 1,
        "task_id": "8c2f71d4-8e32-4eab-86d4-c2151fee72b1",
        "user_id": 42,
        "chat_id": 12345678,
        "photo_file_id": "telegram-file-id",
        "photo_unique_id": "telegram-unique-id",
    }
    payload.update(changes)
    with pytest.raises(ValidationError):
        RecognitionTaskV1.model_validate(payload)


def test_recognition_requires_null_vehicle_fields_when_not_a_car() -> None:
    result = Recognition(
        is_car=False,
        brand=None,
        model=None,
        generation=None,
        color=None,
    )
    assert result.is_car is False
    with pytest.raises(ValidationError):
        Recognition(
            is_car=False,
            brand="Porsche",
            model=None,
            generation=None,
            color=None,
        )
