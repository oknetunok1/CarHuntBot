import asyncio

from aio_pika import DeliveryMode, Message
from aio_pika.exceptions import AMQPException

from messaging.connection import JSON_CONTENT_TYPE, QUEUE_NAME, connect_broker
from shared.schemas import RecognitionTaskV1


class PublishError(Exception):
    """RabbitMQ did not confirm delivery to the task queue."""


async def publish_task(task: RecognitionTaskV1) -> None:
    message = Message(
        body=task.model_dump_json().encode("utf-8"),
        content_type=JSON_CONTENT_TYPE,
        delivery_mode=DeliveryMode.PERSISTENT,
        message_id=str(task.task_id),
    )
    try:
        async with asyncio.timeout(10):
            async with await connect_broker() as connection:
                channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
                queue = await channel.declare_queue(QUEUE_NAME, durable=True)
                confirmation = await channel.default_exchange.publish(
                    message, routing_key=queue.name, mandatory=True
                )
                if confirmation is None:
                    raise PublishError("RabbitMQ did not confirm delivery")
    except (AMQPException, OSError, ValueError) as error:
        raise PublishError("Could not publish the recognition task") from error
