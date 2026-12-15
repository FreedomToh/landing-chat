import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from landing_chat.application.conversations import Conversations, OwnerUpdates
from landing_chat.application.delivery import Delivery
from landing_chat.bootstrap import create_app
from landing_chat.entrypoints.http import http_application
from landing_chat.infrastructure.captcha import Turnstile
from landing_chat.infrastructure.mongodb import MongoStore
from landing_chat.infrastructure.sqlite import SQLiteStore
from landing_chat.infrastructure.telegram import TelegramGateway


@pytest.fixture(params=["sqlite", "mongo"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[MongoStore | SQLiteStore]:
    if request.param == "sqlite":
        sqlite = SQLiteStore(tmp_path / "chat.sqlite")
        sqlite.initialize()
        try:
            yield sqlite
        finally:
            sqlite.close()
        return

    uri = os.getenv("CHAT_TEST_MONGO_URI")
    if not uri:
        pytest.skip("CHAT_TEST_MONGO_URI is required for a test MongoDB replica set")
    name = "test_chat_" + uuid4().hex
    mongo = MongoStore(uri, name)
    with mongo.client:
        try:
            yield mongo
        finally:
            mongo.client.drop_database(name)


@pytest.fixture
def api(
    store: MongoStore | SQLiteStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    if isinstance(store, SQLiteStore):
        # Build a separate API store using the same file as the worker.
        monkeypatch.setenv("CHAT_STORAGE", "sqlite")
        monkeypatch.setenv("CHAT_SQLITE_PATH", str(store.path))
        monkeypatch.setenv("CHAT_MONGO_URI", "not-a-mongodb-uri")
        monkeypatch.setenv("CHAT_SECURE_COOKIE", "false")
        app = create_app()
    else:
        # The store fixture owns the MongoDB client through database cleanup.
        app = http_application(
            Conversations(store, Turnstile("")),
            secure_cookie=False,
            initialize=store.initialize,
            close=lambda: None,
        )
    with TestClient(app) as client:
        client.get("/api/messages").raise_for_status()
        yield client


@pytest.fixture
def chat_data() -> dict[str, str]:
    return {
        "request_id": str(uuid4()),
        "name": "Alice",
        "text": "Hello",
        "email": "a@example.org",
    }


def start_chat(api: TestClient, data: dict[str, str]) -> int:
    response = api.post("/api/chats", json=data)
    assert response.status_code == 202, response.text
    mid = response.json()["id"]
    assert isinstance(mid, int)
    return mid


@pytest.mark.asyncio
async def test_delivery_retry_and_delete(
    api: TestClient, store: MongoStore | SQLiteStore, chat_data: dict[str, str]
) -> None:
    mid = start_chat(api, chat_data)
    assert start_chat(api, chat_data) == mid
    bot = AsyncMock()
    delivery = Delivery(store, TelegramGateway(bot, -100), -100)
    owner = OwnerUpdates(store, 1, -100)
    queue = AsyncMock()
    assert await delivery.publish_next(queue)
    queue.publish.assert_awaited_once_with(mid)
    assert not await delivery.publish_next(queue)
    bot.create_forum_topic.return_value.message_thread_id = 41
    bot.send_message.side_effect = [TimeoutError(), None]
    with pytest.raises(TimeoutError):
        await delivery.deliver(mid)
    await delivery.deliver(mid)
    await delivery.deliver(mid)
    assert bot.send_message.await_count == 2
    bot.create_forum_topic.assert_awaited_once()
    owner.receive(7, 2, -100, 41, "/delete", is_reply=False)
    owner.receive(8, 1, -101, 41, "other group", is_reply=True)
    owner.receive(9, 1, -100, 42, "other topic", is_reply=True)
    for _ in range(2):
        owner.receive(10, 1, -100, 41, "Reply", is_reply=True)
    history = api.get("/api/messages").json()
    assert [m["text"] for m in history] == ["Hello", "Reply"]
    assert history[0]["status"] == "delivered"
    pending = api.post(
        "/api/messages", json={"request_id": str(uuid4()), "text": "more"}
    ).json()
    owner.receive(11, 1, -100, 41, "/delete", is_reply=False)
    owner.receive(12, 1, -100, 41, "late", is_reply=True)
    await delivery.deliver(pending["id"])
    assert bot.send_message.await_count == 2
    assert api.get("/api/messages").json() == []


def test_validation_rate_and_isolation(
    api: TestClient, chat_data: dict[str, str]
) -> None:
    for patch in [{"email": "bad"}, {"text": " "}, {"name": ""}]:
        assert api.post("/api/chats", json=chat_data | patch).status_code == 422
    start_chat(api, chat_data)
    for _ in range(3):
        response = api.post(
            "/api/messages", json={"request_id": str(uuid4()), "text": "m"}
        )
        assert response.status_code == 202
    response = api.post("/api/messages", json={"request_id": str(uuid4()), "text": "m"})
    assert response.json()["detail"] == "captcha_required"
    api.cookies.clear()
    assert api.get("/api/messages").json() == []
    response = api.post("/api/messages", json={"request_id": str(uuid4()), "text": "m"})
    assert response.status_code == 404
    start_chat(api, chat_data)
    assert len(api.get("/api/messages").json()) == 1
