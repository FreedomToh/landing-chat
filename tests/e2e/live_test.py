"""Run explicitly against a dedicated Compose stack and a test Telegram forum."""

import asyncio
import os
import subprocess
import time
import unittest
from uuid import uuid4

import httpx
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import PeerChannel


def compose(*args):
    subprocess.run(
        ["docker", "compose", *args],
        check=True,
        env=os.environ | {"COMPOSE_DISABLE_ENV_FILE": "1"},
    )


class TelegramIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip_and_recovery(self):
        owner = TelegramClient(
            StringSession(os.environ["CHAT_TEST_SESSION"]),
            int(os.environ["CHAT_TEST_API_ID"]),
            os.environ["CHAT_TEST_API_HASH"],
        )
        await owner.connect()
        self.addAsyncCleanup(owner.disconnect)
        self.assertTrue(await owner.is_user_authorized())
        self.assertEqual((await owner.get_me()).id, int(os.environ["CHAT_OWNER_ID"]))
        group = int(os.environ["CHAT_GROUP_ID"])
        # Populate the access-hash cache from this account's dialogs.
        await owner.get_dialogs()
        api = httpx.AsyncClient(
            base_url=os.getenv("CHAT_TEST_URL", "http://localhost:8000")
        )
        self.addAsyncCleanup(api.aclose)
        (await api.get("/api/messages")).raise_for_status()
        marker = uuid4().hex

        async def locate(text):
            for _ in range(60):
                async for message in owner.iter_messages(group, limit=50):
                    if text in (message.raw_text or ""):
                        return message
                await asyncio.sleep(1)
            self.fail("Telegram delivery timeout")

        async def send(path, **fields):
            result = await api.post(path, json=dict(request_id=str(uuid4()), **fields))
            result.raise_for_status()
            return result.json()["id"]

        mid = await send("/api/chats", name="Integration", text=marker)
        first = await locate(marker)
        thread = first.reply_to.reply_to_top_id or first.reply_to.reply_to_msg_id
        compose("stop", "rabbitmq")
        reply = "reply-" + uuid4().hex
        try:
            second = "queued-" + uuid4().hex
            queued = await send("/api/messages", text=second)
            await owner.send_message(group, reply, reply_to=thread)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                history = (await api.get("/api/messages")).json()
                if len(history) == 3:
                    break
                await asyncio.sleep(0.2)
            self.assertLessEqual(time.monotonic(), deadline)
            self.assertEqual([m["text"] for m in history], [marker, second, reply])
            self.assertEqual(history[1]["status"], "pending")
        finally:
            compose("start", "rabbitmq")
        delivered = await locate(second)
        self.assertEqual(
            delivered.reply_to.reply_to_top_id or delivered.reply_to.reply_to_msg_id,
            thread,
        )
        compose("up", "-d", "--force-recreate")
        await locate(second)
        for _ in range(60):
            try:
                history = (await api.get("/api/messages")).json()
                if history[1]["status"] == "delivered":
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
        self.assertEqual(history[1]["status"], "delivered")

        async def duplicate(message_id):
            script = """import asyncio,os,sys,aiormq
async def publish():
    c=await aiormq.connect(os.environ['CHAT_AMQP_URL'])
    ch=await c.channel()
    await ch.basic_publish(sys.argv[1].encode(),routing_key='landing.messages')
    await c.close()
asyncio.run(publish())"""
            compose("exec", "-T", "worker", "python", "-c", script, str(message_id))

        await duplicate(mid)
        await asyncio.sleep(3)
        self.assertEqual(
            sum(
                [
                    marker in (m.raw_text or "")
                    async for m in owner.iter_messages(group, limit=50)
                ]
            ),
            1,
        )
        await owner.send_message(group, "/delete", reply_to=thread)
        for _ in range(20):
            if not (await api.get("/api/messages")).json():
                break
            await asyncio.sleep(0.25)
        self.assertEqual((await api.get("/api/messages")).json(), [])
        await duplicate(queued)
        await asyncio.sleep(3)
        self.assertEqual(
            sum(
                [
                    second in (m.raw_text or "")
                    async for m in owner.iter_messages(group, limit=50)
                ]
            ),
            1,
        )
