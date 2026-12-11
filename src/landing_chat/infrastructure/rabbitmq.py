from contextlib import asynccontextmanager

import aiormq
from aiormq import spec

QUEUE = "landing.messages"


class RabbitQueue:
    def __init__(self, channel):
        self.channel = channel

    async def publish(self, mid):
        confirm = await self.channel.basic_publish(
            str(mid).encode(),
            routing_key=QUEUE,
            mandatory=True,
            properties=spec.Basic.Properties(delivery_mode=2),
        )
        if isinstance(confirm, spec.Basic.Ack):
            return
        raise RuntimeError("publication unconfirmed")

    async def take(self):
        job = await self.channel.basic_get(QUEUE, no_ack=False)
        if isinstance(job.delivery, spec.Basic.GetOk):
            return int(job.body), job.delivery.delivery_tag

    async def ack(self, tag):
        await self.channel.basic_ack(tag)


@asynccontextmanager
async def connect(url):
    connection = await aiormq.connect(url)
    try:
        channel = await connection.channel(
            publisher_confirms=True, on_return_raises=True
        )
        await channel.queue_declare(QUEUE, durable=True)
        yield RabbitQueue(channel)
    finally:
        await connection.close()
