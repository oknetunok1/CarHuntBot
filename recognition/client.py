"""Адаптер мультимодальной LLM: recognize_car(image) -> Recognition.

Одна попытка на вызов. Повторы, паузы 2 и 5 секунд и учёт Retry-After
выполняет worker (№3) по полям retryable / retry_after у ошибок.
HTTP спрятан за HttpTransport, поэтому в тестах подменяется целиком.
Поддержаны провайдеры "anthropic" и "openai" (OpenAI-совместимые API
через base_url). Ключ, URL и сырой ответ не попадают в логи и исключения.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import aiohttp

from recognition.errors import (
    InvalidLLMResponseError,
    RecognitionConfigError,
    RecognitionError,
    TemporaryRecognitionError,
)
from recognition.prompts import (
    SYSTEM_PROMPT,
    TOOL_DESCRIPTION,
    TOOL_NAME,
    USER_PROMPT,
)
from recognition.schemas import RECOGNITION_JSON_SCHEMA, parse_recognition
from shared.schemas import Recognition

logger = logging.getLogger("car_hunt.recognition")

LLM_REQUEST_TIMEOUT_SECONDS = 30.0
MAX_OUTPUT_TOKENS = 2000

# --- HTTP-слой -------------------------------------------------------------


class TransportError(Exception):
    """Сетевая ошибка транспорта (без деталей: в них может быть URL)."""


class TransportTimeout(TransportError):
    pass


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]  # ключи в нижнем регистре
    body: bytes


class HttpTransport(Protocol):
    async def post_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        payload: Mapping[str, Any],
        timeout: float,
    ) -> HttpResponse: ...


class AiohttpTransport:
    """Транспорт по умолчанию. aiohttp уже приходит вместе с aiogram."""

    def __init__(self, *, proxy: str | None = None) -> None:
        self._proxy = proxy
        self._session: aiohttp.ClientSession | None = None

    async def post_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        payload: Mapping[str, Any],
        timeout: float,
    ) -> HttpResponse:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        try:
            async with self._session.post(
                url,
                headers=dict(headers),
                json=payload,
                proxy=self._proxy,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                body = await resp.read()
                lowered = {k.lower(): v for k, v in resp.headers.items()}
                return HttpResponse(resp.status, lowered, body)
        except TimeoutError:  # в 3.11+ это же asyncio.TimeoutError
            raise TransportTimeout from None
        except (aiohttp.ClientError, OSError):
            raise TransportError from None

    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()


# --- провайдеры ------------------------------------------------------------


class _Provider(Protocol):
    default_url: str

    def headers(self, api_key: str) -> dict[str, str]: ...

    def payload(self, model: str, image_b64: str) -> dict[str, Any]: ...

    def extract(self, body: Mapping[str, Any]) -> str | Mapping[str, Any]: ...


class _AnthropicProvider:
    default_url = "https://api.anthropic.com/v1/messages"

    def headers(self, api_key: str) -> dict[str, str]:
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def payload(self, model: str, image_b64: str) -> dict[str, Any]:
        return {
            "model": model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": SYSTEM_PROMPT,
            "tools": [
                {
                    "name": TOOL_NAME,
                    "description": TOOL_DESCRIPTION,
                    "input_schema": RECOGNITION_JSON_SCHEMA,
                }
            ],
            "tool_choice": {"type": "tool", "name": TOOL_NAME},
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": image_b64,
                            },
                        },
                        {"type": "text", "text": USER_PROMPT},
                    ],
                }
            ],
        }

    def extract(self, body: Mapping[str, Any]) -> str | Mapping[str, Any]:
        content = body.get("content")
        if not isinstance(content, list):
            raise InvalidLLMResponseError("llm_empty_response")
        texts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == TOOL_NAME:
                tool_input = block.get("input")
                if isinstance(tool_input, dict):
                    return tool_input
            elif block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
        if texts:
            return "".join(texts)
        raise InvalidLLMResponseError("llm_empty_response")


class _OpenAIProvider:
    default_url = "https://api.openai.com/v1/chat/completions"

    def headers(self, api_key: str) -> dict[str, str]:
        return {
            "authorization": f"Bearer {api_key}",
            "content-type": "application/json",
        }

    def payload(self, model: str, image_b64: str) -> dict[str, Any]:
        return {
            "model": model,
            "max_completion_tokens": MAX_OUTPUT_TOKENS,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": USER_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                        },
                    ],
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "car_recognition",
                    "strict": True,
                    "schema": RECOGNITION_JSON_SCHEMA,
                },
            },
        }

    def extract(self, body: Mapping[str, Any]) -> str | Mapping[str, Any]:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise InvalidLLMResponseError("llm_empty_response")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise InvalidLLMResponseError("llm_empty_response")
        if message.get("refusal"):
            raise InvalidLLMResponseError("llm_refusal")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise InvalidLLMResponseError("llm_empty_response")
        return content


class _YandexProvider(_OpenAIProvider):
    default_url = "https://ai.api.cloud.yandex.net/v1/chat/completions"

    def __init__(self, folder_id: str) -> None:
        self._folder_id = folder_id

    def headers(self, api_key: str) -> dict[str, str]:
        return {
            "authorization": f"Api-Key {api_key}",
            "content-type": "application/json",
            "OpenAI-Project": self._folder_id,
        }

    def payload(self, model: str, image_b64: str) -> dict[str, Any]:
        payload = super().payload(f"gpt://{self._folder_id}/{model}", image_b64)
        payload["max_tokens"] = payload.pop("max_completion_tokens")
        if model == "qwen3.6-35b-a3b":
            payload["reasoning_effort"] = "none"
        return payload


_PROVIDERS: dict[str, _Provider] = {
    "anthropic": _AnthropicProvider(),
    "openai": _OpenAIProvider(),
}

# --- клиенты ---------------------------------------------------------------


class RecognitionClient(Protocol):
    async def recognize_car(self, image: bytes) -> Recognition: ...


class LLMRecognitionClient:
    def __init__(
        self,
        provider: str,
        model: str,
        api_key: str,
        *,
        base_url: str | None = None,
        transport: HttpTransport | None = None,
        timeout: float = LLM_REQUEST_TIMEOUT_SECONDS,
        yandex_folder_id: str | None = None,
    ) -> None:
        self._provider_name = provider.strip().lower()
        if self._provider_name == "yandex":
            folder_id = (yandex_folder_id or "").strip()
            if not folder_id:
                raise ValueError("Set YANDEX_FOLDER_ID for the yandex provider")
            spec = _YandexProvider(folder_id)
            if base_url and base_url != spec.default_url:
                raise ValueError("The yandex provider requires the official AI Studio endpoint")
        else:
            spec = _PROVIDERS.get(self._provider_name)
        if spec is None:
            raise ValueError("unsupported LLM provider, expected anthropic, openai or yandex")
        if not model.strip() or not api_key.strip():
            raise ValueError("LLM model and api key must be non-empty")
        self._spec = spec
        self._model = model.strip()
        self._api_key = api_key
        self._url = base_url or spec.default_url
        self._transport: HttpTransport = transport or AiohttpTransport()
        self._timeout = timeout

    async def aclose(self) -> None:
        closer = getattr(self._transport, "aclose", None)
        if closer is not None:
            await closer()

    async def recognize_car(self, image: bytes) -> Recognition:
        if not isinstance(image, (bytes, bytearray)) or not image:
            raise ValueError("image must be non-empty bytes")
        started = time.monotonic()
        try:
            return await self._recognize(bytes(image))
        except RecognitionError as exc:
            logger.warning(
                "recognition_failed provider=%s code=%s retryable=%s duration_ms=%d",
                self._provider_name,
                exc.safe_code,
                exc.retryable,
                int((time.monotonic() - started) * 1000),
            )
            raise

    async def _recognize(self, image: bytes) -> Recognition:
        payload = self._spec.payload(self._model, base64.b64encode(image).decode())
        try:
            async with asyncio.timeout(self._timeout):
                response = await self._transport.post_json(
                    self._url,
                    headers=self._spec.headers(self._api_key),
                    payload=payload,
                    timeout=self._timeout,
                )
        except (TransportTimeout, TimeoutError):
            raise TemporaryRecognitionError("llm_timeout") from None
        except TransportError:
            raise TemporaryRecognitionError("llm_network_error") from None

        self._raise_for_status(response)

        try:
            body = json.loads(response.body)
        except (ValueError, RecursionError):
            raise InvalidLLMResponseError("llm_bad_http_body") from None
        if not isinstance(body, dict):
            raise InvalidLLMResponseError("llm_bad_http_body")
        return parse_recognition(self._spec.extract(body))

    @staticmethod
    def _raise_for_status(response: HttpResponse) -> None:
        status = response.status
        if status == 200:
            return
        retry_after = _parse_retry_after(response.headers.get("retry-after"))
        if status == 429:
            raise TemporaryRecognitionError("llm_rate_limited", retry_after=retry_after)
        if status == 408 or 500 <= status <= 599:
            raise TemporaryRecognitionError("llm_server_error", retry_after=retry_after)
        if status in (401, 403):
            raise RecognitionConfigError("llm_auth_error")
        raise RecognitionConfigError("llm_request_rejected")


def _parse_retry_after(value: str | None) -> float | None:
    """Retry-After в секундах; HTTP-дату не разбираем (вернём None)."""
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


# --- заглушка и фабрика ----------------------------------------------------

FIXTURE_RECOGNITION = Recognition(
    is_car=True,
    brand="Porsche",
    model="911 Turbo S",
    generation="992",
    color="black",
)


class StubRecognitionClient:
    """Заглушка для LLM_MODE=stub и тестов worker.

    Без аргументов всегда возвращает FIXTURE_RECOGNITION: Porsche 911 Turbo S
    992, он есть в data/cars_fixture.csv. Можно передать последовательность
    ответов или исключений: они выдаются по очереди, последний повторяется.
    """

    def __init__(self, *responses: Recognition | Exception) -> None:
        self._responses = list(responses) or [FIXTURE_RECOGNITION]
        self.calls = 0

    async def recognize_car(self, image: bytes) -> Recognition:
        index = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        item = self._responses[index]
        if isinstance(item, Exception):
            raise item
        return item


def build_client(
    mode: str,
    *,
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    transport: HttpTransport | None = None,
    yandex_folder_id: str | None = None,
) -> RecognitionClient:
    """Собрать клиента по LLM_MODE / LLM_PROVIDER / LLM_MODEL / LLM_API_KEY."""
    normalized = mode.strip().lower()
    if normalized == "stub":
        return StubRecognitionClient()
    if normalized == "live":
        if not (provider and model and api_key):
            raise ValueError("live mode needs LLM_PROVIDER, LLM_MODEL, LLM_API_KEY")
        return LLMRecognitionClient(
            provider,
            model,
            api_key,
            base_url=base_url,
            transport=transport,
            yandex_folder_id=yandex_folder_id,
        )
    raise ValueError("LLM_MODE must be 'live' or 'stub'")
