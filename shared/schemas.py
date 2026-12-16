"""Shared DTOs agreed for the Car Hunt v2.0 queue contract."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator


class RecognitionTaskV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    task_id: UUID
    user_id: StrictInt = Field(gt=0)
    chat_id: StrictInt
    photo_file_id: StrictStr = Field(min_length=1)
    photo_unique_id: StrictStr = Field(min_length=1)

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