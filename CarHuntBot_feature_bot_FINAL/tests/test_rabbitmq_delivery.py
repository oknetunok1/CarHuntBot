import asyncio
import os
from contextlib import suppress
from uuid import uuid4

import aio_pika
import pytest

from messaging import consumer, producer
from shared.schemas import RecognitionTaskV1


@pytest.mark.integration
def test_task_waits_for_consumer_and_is_removed_after_ack(monkeypatch):
    broker_url = os.environ.get("TEST_RABBITMQ_URL")
    if not broker_url:
        pytest.skip("Set TEST_RABBITMQ_URL to run against a real RabbitMQ broker")

    queue_name = f"car_recognition_test_{uuid4().hex}"
    monkeypatch.setenv("RABBITMQ_URL", broker_url)
    monkeypatch.setattr(consumer, "QUEUE_NAME", queue_name)
    monkeypatch.setattr(producer, "QUEUE_NAME", queue_name)

    task = RecognitionTaskV1(
        schema_version=1,
        task_id=str(uuid4()),
        user_id=42,
        chat_id=123,
        photo_file_id="photo-42",
        photo_unique_id="unique-42",
    )

    async def check_delivery():
        acknowledged = asyncio.Event()
        received = []
        send_ack = aio_pika.IncomingMessage.ack

        async def record_ack(message, multiple=False):
            await send_ack(message, multiple=multiple)
            if message.message_id == str(task.task_id):
                acknowledged.set()

        async def handle_task(delivered_task):
            received.append(delivered_task)

        monkeypatch.setattr(aio_pika.IncomingMessage, "ack", record_ack)

        async with await aio_pika.connect(broker_url, timeout=5) as connection:
            channel = await connection.channel()
            queue = await channel.declare_queue(queue_name, durable=True)
            try:
                await producer.publish_task(task)
                consumer_task = asyncio.create_task(consumer.consume_tasks(handle_task))
                try:
                    await asyncio.wait_for(acknowledged.wait(), timeout=10)
                finally:
                    consumer_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await consumer_task

                assert received == [task]
                assert await queue.get(fail=False, timeout=5) is None
            finally:
                await queue.delete(if_unused=True, if_empty=False)

    asyncio.run(check_delivery())
