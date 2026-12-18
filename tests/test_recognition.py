import asyncio
import json
import logging

import pytest
from aiohttp import web

from recognition.client import (
    FIXTURE_RECOGNITION,
    AiohttpTransport,
    HttpResponse,
    LLMRecognitionClient,
    StubRecognitionClient,
    TransportError,
    TransportTimeout,
    build_client,
)
from recognition.errors import (
    InvalidLLMResponseError,
    RecognitionConfigError,
    TemporaryRecognitionError,
)
from recognition.schemas import RECOGNITION_JSON_SCHEMA, parse_recognition

VALID = {
    "is_car": True, "brand": "Porsche", "model": "911 Turbo S",
    "generation": "992", "color": "black",
}  # fmt: skip
NOT_CAR = {
    "is_car": False,
    "brand": None,
    "model": None,
    "generation": None,
    "color": None,
}
JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
SECRET_KEY = "sk-test-secret-key"


# --- parse_recognition -----------------------------------------------------


def test_valid_json_string_and_mapping():
    expected = parse_recognition(json.dumps(VALID))
    assert expected.brand == "Porsche" and expected.is_car is True
    assert parse_recognition(VALID) == expected
    assert parse_recognition(json.dumps(VALID).encode()) == expected


def test_blank_strings_become_null_and_values_are_trimmed():
    data = dict(VALID, brand="  Porsche ", generation="   ", color="")
    result = parse_recognition(data)
    assert (result.brand, result.generation, result.color) == ("Porsche", None, None)


def test_car_with_unknown_brand_and_model_is_valid():
    data = dict(VALID, brand=None, model="  ", generation=None, color=None)
    result = parse_recognition(data)
    assert result.is_car and result.brand is None and result.model is None


def test_not_a_car_is_valid():
    assert parse_recognition(NOT_CAR).is_car is False


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ("{not json", "llm_invalid_json"),
        ("", "llm_invalid_json"),
        ('```json\n{"is_car": false}\n```', "llm_invalid_json"),
        ("[1, 2]", "llm_wrong_types"),
        ('"text"', "llm_wrong_types"),
        ({k: v for k, v in VALID.items() if k != "color"}, "llm_schema_mismatch"),
        (dict(VALID, extra="x"), "llm_schema_mismatch"),
        (dict(VALID, is_car="true"), "llm_wrong_types"),
        (dict(VALID, is_car=1), "llm_wrong_types"),
        (dict(VALID, is_car=None), "llm_wrong_types"),
        (dict(VALID, brand=123), "llm_wrong_types"),
        (dict(VALID, model=["911"]), "llm_wrong_types"),
        (dict(NOT_CAR, brand="Porsche"), "llm_inconsistent_fields"),
        (dict(VALID, model="x" * 101), "llm_field_too_long"),
        ("x" * 20_001, "llm_response_too_large"),
    ],
)
def test_invalid_responses(payload, code):
    with pytest.raises(InvalidLLMResponseError) as info:
        parse_recognition(payload)
    assert info.value.safe_code == code
    assert info.value.outcome_code == "invalid_llm_response" and info.value.retryable


def test_error_message_has_no_raw_response():
    with pytest.raises(InvalidLLMResponseError) as info:
        parse_recognition(dict(VALID, brand=SECRET_KEY, is_car="no"))
    assert SECRET_KEY not in str(info.value)


def test_schema_lists_all_five_keys():
    assert RECOGNITION_JSON_SCHEMA["required"] == [
        "is_car", "brand", "model", "generation", "color",
    ]  # fmt: skip
    assert RECOGNITION_JSON_SCHEMA["additionalProperties"] is False


# --- HTTP-подмена ----------------------------------------------------------


class FakeTransport:
    def __init__(self, *items):
        self.items = list(items)
        self.requests = []

    async def post_json(self, url, *, headers, payload, timeout):
        self.requests.append({"url": url, "headers": headers, "payload": payload})
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def ok(body, status=200, headers=None):
    return HttpResponse(status, headers or {}, json.dumps(body).encode())


def anthropic_tool(data):
    return {"content": [{"type": "tool_use", "name": "report_car", "input": data}]}


def openai_text(text):
    return {"choices": [{"message": {"content": text}}]}


def anthropic_client(*items):
    transport = FakeTransport(*items)
    return LLMRecognitionClient(
        "anthropic", "m-1", SECRET_KEY, transport=transport
    ), transport


def openai_client(*items):
    transport = FakeTransport(*items)
    return LLMRecognitionClient(
        "openai", "m-1", SECRET_KEY, transport=transport
    ), transport


def run(coro):
    return asyncio.run(coro)


def test_anthropic_request_shape_and_valid_result():
    client, transport = anthropic_client(ok(anthropic_tool(VALID)))
    result = run(client.recognize_car(JPEG))
    assert result.model == "911 Turbo S"
    sent = transport.requests[0]
    assert sent["url"] == "https://api.anthropic.com/v1/messages"
    assert sent["headers"]["x-api-key"] == SECRET_KEY
    payload = sent["payload"]
    assert payload["tool_choice"] == {"type": "tool", "name": "report_car"}
    assert payload["tools"][0]["input_schema"] == RECOGNITION_JSON_SCHEMA
    image = payload["messages"][0]["content"][0]["source"]
    assert image["media_type"] == "image/jpeg" and image["data"]  # base64 без префикса


def test_anthropic_text_json_fallback():
    client, _ = anthropic_client(
        ok({"content": [{"type": "text", "text": json.dumps(NOT_CAR)}]})
    )
    assert run(client.recognize_car(JPEG)).is_car is False


def test_openai_request_shape_and_valid_result():
    client, transport = openai_client(ok(openai_text(json.dumps(VALID))))
    assert run(client.recognize_car(JPEG)).brand == "Porsche"
    sent = transport.requests[0]
    assert sent["headers"]["authorization"] == f"Bearer {SECRET_KEY}"
    fmt = sent["payload"]["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    url = sent["payload"]["messages"][1]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")


def test_custom_base_url():
    transport = FakeTransport(ok(openai_text(json.dumps(NOT_CAR))))
    client = LLMRecognitionClient(
        "openai", "m", "k", transport=transport, base_url="https://llm.example/v1/chat"
    )
    run(client.recognize_car(JPEG))
    assert transport.requests[0]["url"] == "https://llm.example/v1/chat"


@pytest.mark.parametrize(
    "body",
    [
        anthropic_tool({"is_car": "yes"}),  # неверные типы
        {"content": []},
        {"content": "oops"},
        {"unexpected": True},
    ],
)
def test_invalid_anthropic_responses(body):
    client, _ = anthropic_client(ok(body))
    with pytest.raises(InvalidLLMResponseError):
        run(client.recognize_car(JPEG))


@pytest.mark.parametrize(
    "body",
    [
        openai_text("{broken"),  # битый JSON
        openai_text(json.dumps(dict(VALID, is_car="true"))),
        openai_text(""),
        {"choices": []},
        {"choices": [{"message": {"refusal": "no", "content": None}}]},
    ],
)
def test_invalid_openai_responses(body):
    client, _ = openai_client(ok(body))
    with pytest.raises(InvalidLLMResponseError):
        run(client.recognize_car(JPEG))


def test_non_json_http_body():
    client, _ = anthropic_client(HttpResponse(200, {}, b"<html>oops</html>"))
    with pytest.raises(InvalidLLMResponseError) as info:
        run(client.recognize_car(JPEG))
    assert info.value.safe_code == "llm_bad_http_body"


@pytest.mark.parametrize(
    ("status", "headers", "code", "retry_after"),
    [
        (429, {"retry-after": "7"}, "llm_rate_limited", 7.0),
        (
            429,
            {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"},
            "llm_rate_limited",
            None,
        ),
        (429, {}, "llm_rate_limited", None),
        (500, {}, "llm_server_error", None),
        (503, {"retry-after": "3.5"}, "llm_server_error", 3.5),
        (529, {}, "llm_server_error", None),
        (408, {}, "llm_server_error", None),
    ],
)
def test_temporary_http_errors(status, headers, code, retry_after):
    client, _ = anthropic_client(HttpResponse(status, headers, b"{}"))
    with pytest.raises(TemporaryRecognitionError) as info:
        run(client.recognize_car(JPEG))
    err = info.value
    assert (err.safe_code, err.retry_after) == (code, retry_after)
    assert err.retryable and err.outcome_code == "recognition_unavailable"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "llm_auth_error"), (403, "llm_auth_error"), (400, "llm_request_rejected"),
     (404, "llm_request_rejected"), (302, "llm_request_rejected")],
)  # fmt: skip
def test_config_errors_are_not_retryable(status, code):
    client, _ = anthropic_client(
        HttpResponse(status, {}, b'{"error": "secret detail"}')
    )
    with pytest.raises(RecognitionConfigError) as info:
        run(client.recognize_car(JPEG))
    err = info.value
    assert err.safe_code == code and not err.retryable
    assert err.outcome_code == "recognition_unavailable"
    assert "secret detail" not in str(err)


def test_timeout_and_network_errors_are_temporary():
    for failure, code in [
        (TransportTimeout(), "llm_timeout"),
        (TransportError(), "llm_network_error"),
    ]:
        client, _ = anthropic_client(failure)
        with pytest.raises(TemporaryRecognitionError) as info:
            run(client.recognize_car(JPEG))
        assert info.value.safe_code == code and info.value.__cause__ is None


def test_hard_timeout_even_if_transport_hangs():
    class Hanging:
        async def post_json(self, *a, **k):
            await asyncio.sleep(10)

    client = LLMRecognitionClient(
        "anthropic", "m", "k", transport=Hanging(), timeout=0.05
    )
    with pytest.raises(TemporaryRecognitionError) as info:
        run(client.recognize_car(JPEG))
    assert info.value.safe_code == "llm_timeout"


def test_logs_do_not_contain_key_url_or_response(caplog):
    client, _ = anthropic_client(HttpResponse(500, {}, b'{"error": "RAW-LLM-BODY"}'))
    with (
        caplog.at_level(logging.DEBUG, logger="car_hunt.recognition"),
        pytest.raises(TemporaryRecognitionError),
    ):
        run(client.recognize_car(JPEG))
    text = caplog.text
    assert "llm_server_error" in text and "duration_ms=" in text
    for forbidden in (SECRET_KEY, "RAW-LLM-BODY", "api.anthropic.com"):
        assert forbidden not in text


@pytest.mark.parametrize("bad", [b"", None, "str", 123])
def test_rejects_bad_image_input(bad):
    client, _ = anthropic_client()
    with pytest.raises(ValueError):
        run(client.recognize_car(bad))


def test_constructor_validation():
    with pytest.raises(ValueError):
        LLMRecognitionClient("unknown", "m", "k")
    with pytest.raises(ValueError):
        LLMRecognitionClient("openai", "", "k")
    with pytest.raises(ValueError):
        LLMRecognitionClient("openai", "m", " ")


# --- заглушка и фабрика ----------------------------------------------------


def test_stub_default_is_fixture_scenario():
    stub = StubRecognitionClient()
    assert run(stub.recognize_car(JPEG)) == FIXTURE_RECOGNITION
    assert run(stub.recognize_car(JPEG)) == FIXTURE_RECOGNITION and stub.calls == 2


def test_stub_scripted_sequence_for_worker_tests():
    boom = TemporaryRecognitionError("llm_timeout")
    stub = StubRecognitionClient(boom, boom, FIXTURE_RECOGNITION)
    for _ in range(2):
        with pytest.raises(TemporaryRecognitionError):
            run(stub.recognize_car(JPEG))
    assert run(stub.recognize_car(JPEG)) == FIXTURE_RECOGNITION
    assert run(stub.recognize_car(JPEG)) == FIXTURE_RECOGNITION  # последний повторяется


def test_build_client():
    assert isinstance(build_client("stub"), StubRecognitionClient)
    assert isinstance(
        build_client("LIVE", provider="openai", model="m", api_key="k"),
        LLMRecognitionClient,
    )
    with pytest.raises(ValueError):
        build_client("live", provider="openai")
    with pytest.raises(ValueError):
        build_client("other")


# --- настоящий aiohttp-транспорт на локальном сервере ----------------------


def test_aiohttp_transport_against_local_server():
    async def scenario():
        seen = {}

        async def ok_handler(request):
            seen["auth"] = request.headers.get("x-api-key")
            seen["body"] = await request.json()
            return web.json_response({"hello": "world"}, headers={"Retry-After": "4"})

        async def slow(request):
            await asyncio.sleep(2)
            return web.json_response({})

        app = web.Application()
        app.router.add_post("/ok", ok_handler)
        app.router.add_post("/slow", slow)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        transport = AiohttpTransport()
        try:
            response = await transport.post_json(
                f"http://127.0.0.1:{port}/ok",
                headers={"x-api-key": "k"},
                payload={"a": 1},
                timeout=5,
            )
            assert response.status == 200 and response.headers["retry-after"] == "4"
            assert json.loads(response.body) == {"hello": "world"}
            assert seen == {"auth": "k", "body": {"a": 1}}
            with pytest.raises(TransportTimeout):
                await transport.post_json(
                    f"http://127.0.0.1:{port}/slow", headers={}, payload={}, timeout=0.1
                )
            with pytest.raises(TransportError):
                await transport.post_json(
                    "http://127.0.0.1:1/x", headers={}, payload={}, timeout=2
                )
        finally:
            await transport.aclose()
            await runner.cleanup()

    run(scenario())
