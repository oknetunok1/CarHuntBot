"""Типизированные ошибки адаптера LLM с безопасными кодами.

Сообщения исключений содержат только safe_code: без ответа LLM, ключа и URL.
Worker (№3) решает, повторять ли попытку, по полям retryable / retry_after
и сохраняет итог по outcome_code.
"""

from __future__ import annotations


class RecognitionError(Exception):
    outcome_code: str = "recognition_unavailable"
    retryable: bool = False

    def __init__(self, safe_code: str, *, retry_after: float | None = None) -> None:
        super().__init__(safe_code)
        self.safe_code = safe_code
        self.retry_after = retry_after


class TemporaryRecognitionError(RecognitionError):
    """Тайм-аут, сеть, 429, 5xx: можно повторять в пределах общего лимита."""

    outcome_code = "recognition_unavailable"
    retryable = True


class RecognitionConfigError(RecognitionError):
    """Авторизация, модель, формат запроса: не повторять."""

    outcome_code = "recognition_unavailable"
    retryable = False


class InvalidLLMResponseError(RecognitionError):
    """Ответ не прошёл локальную проверку: повтор в пределах общего лимита."""

    outcome_code = "invalid_llm_response"
    retryable = True
