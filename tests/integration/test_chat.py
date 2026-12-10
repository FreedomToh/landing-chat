import os
import unittest
from urllib.parse import urlsplit
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient
from landing_chat.bootstrap import create_app, WorkerSettings
from landing_chat.application.delivery import Delivery
from landing_chat.application.conversations import OwnerUpdates
from landing_chat.infrastructure.mongodb import MongoStore
from landing_chat.infrastructure.telegram import TelegramGateway


@unittest.skipUnless(
    os.getenv("CHAT_TEST_MONGO_URI"), "requires a test MongoDB replica set"
)
class ChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        name = "test_chat_" + uuid4().hex
        uri = (
            urlsplit(os.environ["CHAT_TEST_MONGO_URI"])
            ._replace(path="/" + name)
            .geturl()
        )
        cfg = WorkerSettings(
            mongo_uri=uri,
            secure_cookie=False,
            bot_token="test",
            amqp_url="amqp://localhost",
            owner_id=1,
            group_id=-100,
        )
        self.api = self.enterContext(TestClient(create_app(cfg)))
        self.bot = AsyncMock()
        store = MongoStore(uri)
        self.addCleanup(store.client.close)
        self.addCleanup(store.client.drop_database, name)
        self.delivery = Delivery(store, TelegramGateway(self.bot, -100), -100)
        self.owner = OwnerUpdates(store, 1, -100)
        self.api.get("/api/messages")
        self.data = dict(
            request_id=str(uuid4()), name="Alice", text="Hello", email="a@example.org"
        )

    def start(self):
        response = self.api.post("/api/chats", json=self.data)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    async def test_delivery_retry_and_delete(self):
        mid = self.start()
        self.assertEqual(self.start(), mid)
        bot = self.bot
        bot.create_forum_topic.return_value.message_thread_id = 41
        bot.send_message.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            await self.delivery.deliver(mid)
        await self.delivery.deliver(mid)
        await self.delivery.deliver(mid)
        self.assertEqual(bot.send_message.await_count, 2)
        bot.create_forum_topic.assert_awaited_once()
        self.owner.receive(7, 2, -100, 41, "/delete")
        self.owner.receive(8, 1, -101, 41, "other group")
        self.owner.receive(9, 1, -100, 42, "other topic")
        for _ in range(2):
            self.owner.receive(10, 1, -100, 41, "Reply")
        history = self.api.get("/api/messages").json()
        self.assertEqual([m["text"] for m in history], ["Hello", "Reply"])
        self.assertEqual(history[0]["status"], "delivered")
        pending = self.api.post(
            "/api/messages", json=dict(request_id=str(uuid4()), text="more")
        ).json()
        self.owner.receive(11, 1, -100, 41, "/delete")
        self.owner.receive(12, 1, -100, 41, "late")
        await self.delivery.deliver(pending["id"])
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(self.api.get("/api/messages").json(), [])

    def test_validation_rate_and_isolation(self):
        for patch in [dict(email="bad"), dict(text=" "), dict(name="")]:
            self.assertEqual(
                self.api.post("/api/chats", json=self.data | patch).status_code, 422
            )
        self.start()
        for _ in range(3):
            self.assertEqual(
                self.api.post(
                    "/api/messages", json=dict(request_id=str(uuid4()), text="m")
                ).status_code,
                202,
            )
        self.assertEqual(
            self.api.post(
                "/api/messages", json=dict(request_id=str(uuid4()), text="m")
            ).json()["detail"],
            "captcha_required",
        )
        self.api.cookies.clear()
        self.assertEqual(self.api.get("/api/messages").json(), [])
        self.assertEqual(
            self.api.post(
                "/api/messages", json=dict(request_id=str(uuid4()), text="m")
            ).status_code,
            404,
        )
        self.start()
        self.assertEqual(len(self.api.get("/api/messages").json()), 1)
