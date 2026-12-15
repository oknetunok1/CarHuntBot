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
