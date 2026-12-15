import logging
from collections.abc import Awaitable, Callable

from messaging.connection import JSON_CONTENT_TYPE, QUEUE_NAME, connect_broker
from shared.schemas import RecognitionTaskV1

logger = logging.getLogger(__name__)


async def consume_tasks(handle_task: Callable[[RecognitionTaskV1], Awaitable[None]]) -> None:
    """Call the handler for each valid task and ACK when it returns successfully."""
    async with await connect_broker() as connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=1)
        queue = await channel.declare_queue(QUEUE_NAME, durable=True)

        async with queue.iterator(no_ack=False) as deliveries:
            async for message in deliveries:
                try:
                    task = RecognitionTaskV1.model_validate_json(message.body)
                    if (
                        message.content_type != JSON_CONTENT_TYPE
                        or message.message_id != task.task_id
                    ):
                        raise ValueError("Task metadata does not match the payload")
                except ValueError:
                    logger.warning("Rejected invalid recognition task")
                    await message.reject(requeue=False)
                    continue

                async with message.process(requeue=True):
                    await handle_task(task)
