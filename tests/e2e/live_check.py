"""Run explicitly against a dedicated Compose stack and a test Telegram forum."""

import asyncio
import os
import subprocess
from contextlib import AsyncExitStack
from uuid import uuid4

import httpx2
import pytest
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.messages import SendMessageRequest
from telethon.tl.types import InputReplyToMessage, User


def compose(*args: str) -> None:
    subprocess.run(
        ["docker", "compose", *args],
        check=True,
        env=os.environ | {"COMPOSE_DISABLE_ENV_FILE": "1"},
    )


@pytest.mark.asyncio
async def test_roundtrip_and_recovery() -> None:
    async with AsyncExitStack() as stack:
        owner = TelegramClient(
            StringSession(os.environ["CHAT_TEST_SESSION"]),
            int(os.environ["CHAT_TEST_API_ID"]),
            os.environ["CHAT_TEST_API_HASH"],
        )

        async def disconnect() -> None:
            pending = owner.disconnect()
            if pending is not None:
                await pending

        stack.push_async_callback(disconnect)
        await owner.connect()
        assert await owner.is_user_authorized()
        me = await owner.get_me()
        assert isinstance(me, User), (
            "The Telegram session did not return its authenticated user"
        )
        assert me.id == int(os.environ["CHAT_OWNER_ID"])
        group = int(os.environ["CHAT_GROUP_ID"])
        # Populate the access-hash cache from this account's dialogs.
        await owner.get_dialogs()
        api = await stack.enter_async_context(
            httpx2.AsyncClient(
                base_url=os.getenv("CHAT_TEST_URL", "http://localhost:8000")
            )
        )
        (await api.get("/api/messages")).raise_for_status()
        marker = uuid4().hex

        async def locate(text: str):
            for _ in range(60):
                async for message in owner.iter_messages(group, limit=50):
                    if text in (message.raw_text or ""):
                        return message
                await asyncio.sleep(1)
            pytest.fail(f"Telegram delivery timeout for {text!r}")

        async def send(path: str, **fields: str) -> int:
            result = await api.post(path, json=dict(request_id=str(uuid4()), **fields))
            result.raise_for_status()
            message_id = result.json()["id"]
            assert isinstance(message_id, int)
            return message_id

        async def read_history():
            result = await api.get("/api/messages")
            result.raise_for_status()
            return result.json()

        mid = await send("/api/chats", name="Integration", text=marker)
        first = await locate(marker)
        header = first.reply_to
        assert header is not None
        thread = header.reply_to_top_id or header.reply_to_msg_id
        assert thread is not None
        reply = "reply-" + uuid4().hex
        try:
            compose("stop", "rabbitmq")
            second = "queued-" + uuid4().hex
            queued = await send("/api/messages", text=second)
            # MTProto uses a reply to the topic root to post an ordinary message.
            await owner.send_message(group, "note-" + uuid4().hex, reply_to=thread)
            await owner(
                SendMessageRequest(
                    peer=await owner.get_input_entity(group),
                    message=reply,
                    reply_to=InputReplyToMessage(
                        reply_to_msg_id=first.id, top_msg_id=thread
                    ),
                )
            )
            try:
                async with asyncio.timeout(5):
                    while True:
                        history = await read_history()
                        if any(message["text"] == reply for message in history):
                            assert [m["text"] for m in history] == [
                                marker,
                                second,
                                reply,
                            ]
                            assert history[1]["status"] == "pending"
                            break
                        await asyncio.sleep(0.2)
            except TimeoutError:
                pytest.fail(
                    "Timed out waiting for the owner's reply while RabbitMQ was stopped"
                )
        finally:
            compose("start", "rabbitmq")
        delivered = await locate(second)
        header = delivered.reply_to
        assert header is not None
        assert (header.reply_to_top_id or header.reply_to_msg_id) == thread
        compose("up", "-d", "--force-recreate")
        await locate(second)
        for _ in range(60):
            try:
                history = await read_history()
            except httpx2.HTTPError:
                pass
            else:
                if len(history) > 1 and history[1]["status"] == "delivered":
                    assert history[1]["text"] == second
                    break
            await asyncio.sleep(1)
        else:
            pytest.fail(
                "Queued message did not reach delivered status after stack recovery"
            )

        def duplicate(message_id: int) -> None:
            script = """import asyncio,os,sys,aiormq
async def publish():
    c=await aiormq.connect(os.environ['CHAT_AMQP_URL'])
    ch=await c.channel()
    await ch.basic_publish(sys.argv[1].encode(),routing_key='landing.messages')
    await c.close()
asyncio.run(publish())"""
            compose("exec", "-T", "worker", "python", "-c", script, str(message_id))

        duplicate(mid)
        await asyncio.sleep(3)
        assert (
            sum(
                [
                    marker in (m.raw_text or "")
                    async for m in owner.iter_messages(group, limit=50)
                ]
            )
            == 1
        )
        await owner.send_message(group, "/delete", reply_to=thread)
        for _ in range(20):
            if not await read_history():
                break
            await asyncio.sleep(0.25)
        assert await read_history() == []
        duplicate(queued)
        await asyncio.sleep(3)
        assert (
            sum(
                [
                    second in (m.raw_text or "")
                    async for m in owner.iter_messages(group, limit=50)
                ]
            )
            == 1
        )
