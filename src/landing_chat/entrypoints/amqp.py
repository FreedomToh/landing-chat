import asyncio


async def process_queue(connect, delivery, lock):
    async with connect() as queue:
        while True:
            published = await delivery.publish_next(queue)
            job = await queue.take()
            if job:
                mid, tag = job
                async with lock:
                    await delivery.deliver(mid)
                await queue.ack(tag)
            elif not published:
                await asyncio.sleep(0.25)
