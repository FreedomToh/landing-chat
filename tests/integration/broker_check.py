"""Run inside the application image against a dedicated RabbitMQ instance."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from landing_chat.application.conversations import Conversations, OwnerUpdates
from landing_chat.application.delivery import Delivery
from landing_chat.domain.conversation import VisitorContact
from landing_chat.infrastructure.rabbitmq import connect
from landing_chat.infrastructure.sqlite import SQLiteStore


class QueueTest(unittest.IsolatedAsyncioTestCase):
    async def test_confirm_ack_and_stale_jobs(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = SQLiteStore(str(Path(directory.name) / "chat.sqlite"))
        store.initialize()
        visitor = Conversations(store, AsyncMock())
        telegram = AsyncMock()
        telegram.create_topic.return_value = 42
        delivery = Delivery(store, telegram, -100)
        owner = OwnerUpdates(store, 1, -100)
        first = await visitor.submit(
            "s", "localhost", "a", "hello", VisitorContact("Alice"), None
        )
        async with connect(os.environ["CHAT_AMQP_URL"]) as queue:

            async def consume(expected):
                mid, tag = await queue.take()
                self.assertEqual(mid, expected)
                await delivery.deliver(mid)
                await queue.ack(tag)

            self.assertTrue(await delivery.publish_next(queue))
            await consume(first.id)
            await queue.publish(first.id)
            await consume(first.id)
            second = await visitor.submit("s", "localhost", "b", "later", None, None)
            await delivery.publish_next(queue)
            owner.receive(1, 1, -100, 42, "/delete")
            await consume(second.id)
            telegram.send.assert_awaited_once()
            self.assertIsNone(await queue.take())


if __name__ == "__main__":
    unittest.main()
