import asyncio
import os
from contextlib import suppress
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import aio_pika
import pytest
from conftest import make_init_data
from httpx import ASGITransport, AsyncClient
from PIL import Image

from api import create_app
from bot.handlers import BotService
from integration import load_repository
from messaging import consumer, producer
from recognition.client import HttpResponse, StubRecognitionClient
from recognition.errors import TemporaryRecognitionError
from scripts.import_dataset import import_catalog
from worker import Worker, recognition_client_from_env


def test_worker_routes_openrouter_request(monkeypatch):
    endpoint = "https://openrouter.ai/api/v1/chat/completions"
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "openrouter/free")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        recognition_client_from_env()

    monkeypatch.setenv("LLM_BASE_URL", endpoint)
    post = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr("recognition.client.AiohttpTransport.post_json", post)
    client = recognition_client_from_env()

    with pytest.raises(TemporaryRecognitionError):
        asyncio.run(client.recognize_car(b"photo"))
    assert post.await_args.args == (endpoint,)
    assert post.await_args.kwargs["payload"]["model"] == "openrouter/free"


def test_worker_yandex_uses_its_own_credentials_and_vision_request(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_PROVIDER", "yandex")
    monkeypatch.setenv("LLM_API_KEY", "openrouter-test-key")
    monkeypatch.setenv("LLM_PROXY_URL", "http://openrouter-proxy.invalid")
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1/chat/completions")
    monkeypatch.setenv("YANDEX_FOLDER_ID", "test-folder")
    monkeypatch.delenv("YANDEX_VISION_MODEL", raising=False)
    monkeypatch.delenv("YANDEX_API_KEY", raising=False)
    with pytest.raises(ValueError, match="YANDEX_API_KEY"):
        recognition_client_from_env()

    monkeypatch.setenv("YANDEX_API_KEY", "yandex-test-key")
    body = (
        b'{"choices":[{"message":{"content":"{\\"is_car\\":false,\\"brand\\":null,'
        b'\\"model\\":null,\\"generation\\":null,\\"color\\":null}"}}]}'
    )
    post = AsyncMock(return_value=HttpResponse(200, {}, body))
    monkeypatch.setattr("recognition.client.AiohttpTransport.post_json", post)
    client = recognition_client_from_env()
    assert asyncio.run(client.recognize_car(b"photo")).is_car is False
    assert post.await_args.args == ("https://ai.api.cloud.yandex.net/v1/chat/completions",)
    request = post.await_args.kwargs
    assert request["headers"]["authorization"] == "Api-Key yandex-test-key"
    assert request["headers"]["OpenAI-Project"] == "test-folder"
    assert request["payload"]["model"] == "gpt://test-folder/qwen3.6-35b-a3b"
    assert request["payload"]["reasoning_effort"] == "none"
    assert request["payload"]["messages"][1]["content"][1]["type"] == "image_url"
    assert request["payload"]["response_format"]["type"] == "json_schema"


@pytest.mark.integration
def test_bot_photo_reaches_mini_app_even_when_worker_stops_before_ack(
    tmp_path, monkeypatch, settings
):
    broker_url = os.getenv("TEST_RABBITMQ_URL")
    if not broker_url:
        pytest.skip("Set TEST_RABBITMQ_URL to run against a real RabbitMQ broker")

    queue_name = f"car_recognition_e2e_{uuid4().hex}"
    monkeypatch.setenv("RABBITMQ_URL", broker_url)
    monkeypatch.setattr(consumer, "QUEUE_NAME", queue_name)
    monkeypatch.setattr(producer, "QUEUE_NAME", queue_name)
    settings = replace(settings, db_path=str(tmp_path / "game.db"))
    import_catalog(settings.db_path, Path("data/cars_fixture.csv"))
    repo = load_repository(settings.db_path)

    with BytesIO() as photo_buffer:
        with Image.new("RGB", (4, 4), "red") as image:
            image.save(photo_buffer, format="JPEG")
        photo = photo_buffer.getvalue()
    telegram = SimpleNamespace(
        get_file=AsyncMock(return_value=SimpleNamespace(file_path="photo", file_size=len(photo))),
        send_message=AsyncMock(),
    )

    async def download_file(_path, *, destination, timeout):
        destination.write(photo)

    telegram.download_file = download_file
    worker = Worker(repo, StubRecognitionClient(), telegram, min_interval=0)

    async def check_flow():
        service = BotService(repo, settings)
        accept_photo = next(
            handler.callback
            for handler in service.router.message.handlers
            if handler.callback.__name__ == "photo_handler"
        )
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private", id=101),
            from_user=SimpleNamespace(id=101, first_name="Alice", last_name=None, username="alice"),
            photo=[SimpleNamespace(file_size=len(photo), file_id="photo", file_unique_id="unique")],
            media_group_id=None,
            message_id=1,
            answer=AsyncMock(),
        )
        committed = asyncio.Event()
        acknowledged = asyncio.Event()
        send_ack = aio_pika.IncomingMessage.ack
        processed = []

        async def record_ack(delivery, multiple=False):
            await send_ack(delivery, multiple=multiple)
            acknowledged.set()

        async def stop_after_saving(task):
            await worker.handle(task)
            processed.append(task)
            committed.set()
            await asyncio.Future()

        async def handle_after_restart(task):
            assert task == processed[0]
            restarted_worker = Worker(repo, StubRecognitionClient(), telegram, min_interval=0)
            await restarted_worker.handle(task)

        monkeypatch.setattr(aio_pika.IncomingMessage, "ack", record_ack)

        async with await aio_pika.connect(broker_url, timeout=5) as connection:
            channel = await connection.channel()
            queue = await channel.declare_queue(queue_name, durable=True)
            try:
                # The worker is stopped when the bot accepts the photo.
                await accept_photo(message)
                assert "Фото принято на обработку" in message.answer.await_args.args[0]
                first = asyncio.create_task(consumer.consume_tasks(stop_after_saving))
                try:
                    await asyncio.wait_for(committed.wait(), timeout=12)
                    assert not acknowledged.is_set()
                finally:
                    first.cancel()
                    with suppress(asyncio.CancelledError):
                        await first

                restarted = asyncio.create_task(consumer.consume_tasks(handle_after_restart))
                try:
                    await asyncio.wait_for(acknowledged.wait(), timeout=12)
                finally:
                    restarted.cancel()
                    with suppress(asyncio.CancelledError):
                        await restarted
                assert await queue.get(fail=False, timeout=5) is None
            finally:
                await queue.delete(if_unused=True, if_empty=False)

        telegram.send_message.assert_awaited_once()
        telegram.get_file.assert_awaited_once()
        async with AsyncClient(
            transport=ASGITransport(app=create_app(settings=settings)), base_url="http://test"
        ) as api:
            owner = {"Authorization": f"tma {make_init_data(101)}"}
            other = {"Authorization": f"tma {make_init_data(202)}"}
            profile = (await api.get("/api/profile", headers=owner)).json()
            assert profile["total_points"] == 150
            assert profile["capture_count"] == 1
            collection = (await api.get("/api/collection", headers=owner)).json()
            assert collection["items"][0]["brand"] == "Porsche"
            assert (await api.get("/api/collection", headers=other)).json()["total"] == 0

    asyncio.run(check_flow())
