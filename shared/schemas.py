"""Shared DTOs agreed for the Car Hunt v2.0 queue contract."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)


class RecognitionTaskV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    task_id: UUID
    user_id: StrictInt = Field(gt=0)
    chat_id: StrictInt
    photo_file_id: StrictStr = Field(min_length=1)
    photo_unique_id: StrictStr = Field(min_length=1)

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @model_validator(mode="after")
    def validate_chat_id(self) -> "RecognitionTaskV1":
        if self.chat_id == 0:
            raise ValueError("chat_id must be non-zero")
        return self


class Recognition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    is_car: StrictBool
    brand: StrictStr | None
    model: StrictStr | None
    generation: StrictStr | None
    color: StrictStr | None

    @model_validator(mode="after")
    def validate_non_car(self) -> "Recognition":
        if not self.is_car and any((self.brand, self.model, self.generation, self.color)):
            raise ValueError("When is_car is false, all vehicle fields must be null")
        return self

class Car(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: StrictInt = Field(gt=0)
    brand: StrictStr = Field(min_length=1)
    model: StrictStr = Field(min_length=1)
    generation: StrictStr | None
    brand_key: StrictStr = Field(min_length=1)
    model_key: StrictStr = Field(min_length=1)
    generation_key: StrictStr  # пустая строка = поколение неизвестно
    price_usd: StrictInt = Field(gt=0)


class MatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: Literal["matched", "not_in_catalog", "ambiguous"]
    car: Car | None = None

    @model_validator(mode="after")
    def validate_car_only_when_matched(self) -> MatchResult:
        if (self.code == "matched") != (self.car is not None):
            raise ValueError("car must be set if and only if code is matched")
        return self


class Reward(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rarity: Literal["common", "uncommon", "rare", "epic", "legendary"]
    points: StrictInt = Field(gt=0)


TaskStatus = Literal["pending", "processing", "completed", "failed"]
NotificationState = Literal["pending", "sent", "abandoned"]

COMPLETED_OUTCOME_CODES = (
    "found",
    "duplicate_photo",
    "not_car",
    "unrecognized",
    "not_in_catalog",
    "ambiguous",
)
FAILED_OUTCOME_CODES = (
    "photo_invalid",
    "photo_unavailable",
    "recognition_unavailable",
    "invalid_llm_response",
    "internal_error",
)


class User(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: StrictInt = Field(gt=0)
    telegram_id: StrictInt
    username: StrictStr | None
    display_name: StrictStr = Field(min_length=1)
    created_at: StrictStr


class TaskState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task: RecognitionTaskV1
    status: TaskStatus
    attempts: StrictInt = Field(ge=0)
    published_at: StrictStr | None
    outcome_code: StrictStr | None
    notification_state: NotificationState
    notification_attempts: StrictInt = Field(ge=0)


class CaptureView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: StrictInt = Field(gt=0)
    car_id: StrictInt = Field(gt=0)
    brand: StrictStr = Field(min_length=1)
    model: StrictStr = Field(min_length=1)
    generation: StrictStr | None
    price_usd: StrictInt = Field(gt=0)
    rarity: Literal["common", "uncommon", "rare", "epic", "legendary"]
    points: StrictInt = Field(gt=0)
    photo_file_id: StrictStr = Field(min_length=1)
    created_at: StrictStr


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: StrictStr = Field(min_length=1)
    code: StrictStr
    capture: CaptureView | None = None
    total_points: StrictInt | None = None

    @model_validator(mode="after")
    def validate_found_fields(self) -> Outcome:
        is_found = self.code == "found"
        if is_found != (self.capture is not None and self.total_points is not None):
            raise ValueError("capture and total_points must be set if and only if code is found")
        if not is_found and (self.capture is not None or self.total_points is not None):
            raise ValueError("capture and total_points must be null unless code is found")
        return self


class CollectionPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[CaptureView]
    total: StrictInt = Field(ge=0)
    offset: StrictInt = Field(ge=0)
    limit: StrictInt = Field(ge=1)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user: User
    total_points: StrictInt = Field(ge=0)
    capture_count: StrictInt = Field(ge=0)
    distinct_models: StrictInt = Field(ge=0)


class LeaderboardRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: StrictInt = Field(gt=0)
    display_name: StrictStr
    username: StrictStr | None
    total_points: StrictInt = Field(ge=0)
