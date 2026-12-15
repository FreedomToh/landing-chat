"""Run inside the application image against a dedicated RabbitMQ instance."""

import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from landing_chat.application.conversations import Conversations, OwnerUpdates
from landing_chat.application.delivery import Delivery
from landing_chat.domain.conversation import VisitorContact
from landing_chat.infrastructure.mongodb import MongoStore
from landing_chat.infrastructure.rabbitmq import connect


@pytest.mark.asyncio
async def test_confirm_ack_and_stale_jobs() -> None:
    name = "test_broker_" + uuid4().hex
    store = MongoStore(os.environ["CHAT_MONGO_URI"], name)
    with store.client:
        try:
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

                async def consume(expected: int) -> None:
                    job = await queue.take()
                    assert job is not None, (
                        f"Expected broker job for message {expected}, queue empty"
                    )
                    mid, tag = job
                    assert mid == expected
                    await delivery.deliver(mid)
                    await queue.ack(tag)

                assert await delivery.publish_next(queue)
                assert first.id is not None
                await consume(first.id)
                await queue.publish(first.id)
                await consume(first.id)
                second = await visitor.submit(
                    "s", "localhost", "b", "later", None, None
                )
                await delivery.publish_next(queue)
                owner.receive(1, 1, -100, 42, "/delete", is_reply=False)
                assert second.id is not None
                await consume(second.id)
                telegram.send.assert_awaited_once()
                assert await queue.take() is None
        finally:
            store.client.drop_database(name)
