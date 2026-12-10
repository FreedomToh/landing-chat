import asyncio
import logging

logger = logging.getLogger(__name__)


async def process_queue(connect, delivery, lock):
    logger.info("Connecting to RabbitMQ")
    async with connect() as queue:
        logger.info("RabbitMQ delivery queue ready")
        while True:
            published = await delivery.publish_next(queue)
            job = await queue.take()
            if job:
                mid, tag = job
                logger.info("Received delivery job message_id=%s", mid)
                async with lock:
                    await delivery.deliver(mid)
                await queue.ack(tag)
                logger.info("Acknowledged delivery job message_id=%s", mid)
            elif not published:
                await asyncio.sleep(0.25)
