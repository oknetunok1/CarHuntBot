"""Shared data exchanged by the bot, worker, repository and game logic."""

from dataclasses import dataclass
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RecognitionTaskV1(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    schema_version: Literal[1]
    task_id: str
    user_id: Annotated[int, Field(gt=0)]
    chat_id: int
    photo_file_id: Annotated[str, Field(min_length=1)]
    photo_unique_id: Annotated[str, Field(min_length=1)]

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @field_validator("task_id")
    @classmethod
    def require_uuid(cls, value: str) -> str:
        UUID(value)
        return value

    @field_validator("chat_id")
    @classmethod
    def require_nonzero_chat(cls, value: int) -> int:
        if value == 0:
            raise ValueError("chat_id must be nonzero")
        return value


class Recognition(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    is_car: bool
    brand: str | None
    model: str | None
    generation: str | None
    color: str | None

    @field_validator("brand", "model", "generation", "color")
    @classmethod
    def clean_attribute(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None

    @model_validator(mode="after")
    def require_empty_attributes_for_non_car(self) -> Self:
        if not self.is_car and any(
            value is not None for value in (self.brand, self.model, self.generation, self.color)
        ):
            raise ValueError("a non-car result requires null attributes")
        return self


@dataclass(frozen=True)
class User:
    id: int
    telegram_id: int
    username: str | None
    display_name: str
    created_at: str


@dataclass(frozen=True)
class Car:
    id: int
    brand: str
    model: str
    generation: str | None
    brand_key: str
    model_key: str
    generation_key: str
    price_usd: int


@dataclass(frozen=True)
class MatchResult:
    code: Literal["matched", "not_in_catalog", "ambiguous"]
    car: Car | None


@dataclass(frozen=True)
class Reward:
    rarity: str
    points: int


@dataclass(frozen=True)
class TaskState:
    task: RecognitionTaskV1
    status: Literal["pending", "processing", "completed", "failed"]
    attempts: int
    published_at: str | None
    outcome_code: str | None
    notification_state: Literal["pending", "sent", "abandoned"]
    notification_attempts: int


@dataclass(frozen=True)
class CaptureView:
    id: int
    car_id: int
    brand: str
    model: str
    generation: str | None
    price_usd: int
    rarity: str
    points: int
    photo_file_id: str
    created_at: str


@dataclass(frozen=True)
class Outcome:
    task_id: str
    code: str
    capture: CaptureView | None
    total_points: int | None


@dataclass(frozen=True)
class CollectionPage:
    items: list[CaptureView]
    total: int
    offset: int
    limit: int


@dataclass(frozen=True)
class Profile:
    user: User
    total_points: int
    capture_count: int
    distinct_models: int


@dataclass(frozen=True)
class LeaderboardRow:
    user_id: int
    display_name: str
    username: str | None
    total_points: int
