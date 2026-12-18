import os

import aio_pika
from aio_pika.abc import AbstractRobustConnection
from dotenv import dotenv_values

QUEUE_NAME = "car_recognition"
JSON_CONTENT_TYPE = "application/json"


async def connect_broker() -> AbstractRobustConnection:
    url = os.environ.get("RABBITMQ_URL") or dotenv_values(".env").get("RABBITMQ_URL")
    if not url:
        raise ValueError("Set RABBITMQ_URL in the environment or .env")
    return await aio_pika.connect_robust(url, timeout=5)
