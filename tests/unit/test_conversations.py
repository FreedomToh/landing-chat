from asyncio import Lock
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from telegram import Update

from landing_chat.application.conversations import Conversations, OwnerUpdates, Rejected
from landing_chat.domain.conversation import Conversation, Message, VisitorContact
from landing_chat.domain.delivery import DeliveryState
from landing_chat.entrypoints.telegram import poll

OWNER = 1
GROUP = -100
TOPIC = 41


class MemoryRepository:
    def __init__(self):
        self.chats: dict[str, Conversation] = {}
        self.messages: list[Message] = []
        self.jobs: list[int] = []
        self.counts: dict[str, int] = {}
        self.next_update_id: int | None = None

    def run[T](self, operation: Callable[[MemoryRepository], T]) -> T:
        return operation(self)

    def snapshot(self) -> nullcontext[MemoryRepository]:
        return nullcontext(self)

    def by_session(self, session: str) -> Conversation | None:
        return self.chats.get(session)

    def by_topic(self, group: int, topic: int) -> Conversation | None:
        if group != GROUP:
            return None
        return next((chat for chat in self.chats.values() if chat.topic == topic), None)

    def cursor(self) -> int | None:
        return self.next_update_id

    def advance(self, cursor: int) -> None:
        self.next_update_id = cursor

    def delete(self, chat: int) -> None:
        self.chats = {s: c for s, c in self.chats.items() if c.id != chat}
        self.messages = [m for m in self.messages if m.chat != chat]

    def create(self, session: str, contact: VisitorContact) -> Conversation:
        chat = Conversation(len(self.chats) + 1, contact)
        self.chats[session] = chat
        return chat

    def count(self, subject: str, since: float) -> int:
        return self.counts.get(subject, 0)

    def record(self, subjects: tuple[str, ...], now: float) -> None:
        for subject in subjects:
            self.counts[subject] = self.count(subject, 0) + 1

    def previous(self, chat: int, key: str) -> Message | None:
        return next(
            (m for m in self.messages if m.chat == chat and m.request_id == key), None
        )

    def save(self, message: Message) -> Message:
        saved = replace(message, id=len(self.messages) + 1)
        self.messages.append(saved)
        return saved

    def enqueue(self, mid: int) -> None:
        self.jobs.append(mid)

    def history(self, session: str, after: int) -> list[Message]:
        chat = self.by_session(session)
        if chat is None:
            return []
        return [
            m
            for m in self.messages
            if m.chat == chat.id and m.id is not None and m.id > after
        ][:100]


def test_domain() -> None:
    chat = Conversation(12, VisitorContact("Alice")).bind(123)
    assert chat.bind(123) == chat
    with pytest.raises(ValueError):
        chat.bind(124)
    with pytest.raises(ValueError):
        chat.append(" ")
    assert chat.append("reply").status is None
    status = chat.append("hello", "key").status
    assert status is not None, "Visitor messages must have a delivery state"
    assert status == DeliveryState.PENDING
    assert status.confirm() == DeliveryState.DELIVERED


async def submit(
    service: Conversations,
    key: str,
    contact: VisitorContact | None = None,
    token: str | None = None,
) -> Message:
    return await service.submit("browser", "ip", key, "hello", contact, token)


@pytest.mark.asyncio
async def test_retry_keeps_message_identity_and_outbox() -> None:
    contact = VisitorContact("Alice")
    repo = MemoryRepository()
    captcha = AsyncMock()
    service = Conversations(repo, captcha)
    first = await submit(service, "key", contact)
    assert first == await submit(service, "key", contact)
    assert repo.jobs == [first.id]
    captcha.verify.assert_not_awaited()


@pytest.mark.asyncio
async def test_captcha_and_hard_limit() -> None:
    repo = MemoryRepository()
    captcha = AsyncMock()
    service = Conversations(repo, captcha)
    await submit(service, "first", VisitorContact("Alice"))
    repo.counts["browser"] = 4
    with pytest.raises(Rejected, match="captcha_required"):
        await submit(service, "more")
    captcha.verify.return_value = False
    with pytest.raises(Rejected, match="captcha_required"):
        await submit(service, "more", token="bad")
    captcha.verify.return_value = True
    await submit(service, "more", token="valid")
    repo.counts["ip:ip"] = 40
    with pytest.raises(Rejected, match="rate_limited"):
        await submit(service, "last", token="valid")
    assert repo.jobs == [1, 2]


def telegram_update(update_id: int, text: str, reply_to: int | None) -> Update:
    chat = {"id": GROUP, "type": "supergroup", "is_forum": True}
    sender = {"id": OWNER, "is_bot": False, "first_name": "Owner"}
    message: dict[str, object] = {
        "message_id": 100 + update_id,
        "date": 1,
        "chat": chat,
        "from": sender,
        "message_thread_id": TOPIC,
        "is_topic_message": True,
        "text": text,
    }
    if reply_to is not None:
        message["reply_to_message"] = {
            "message_id": reply_to,
            "date": 1,
            "chat": chat,
            "from": sender,
        }
    return Update.de_json({"update_id": update_id, "message": message}, None)


@pytest.fixture
def topic_repo() -> MemoryRepository:
    repo = MemoryRepository()
    chat = repo.create("browser", VisitorContact("Alice")).bind(TOPIC)
    repo.chats["browser"] = chat
    repo.save(chat.append("Hello", "key"))
    return repo


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_to", [None, TOPIC], ids=["no-reply", "topic-root"])
async def test_note_advances_cursor_without_reaching_visitor(
    topic_repo: MemoryRepository, reply_to: int | None
) -> None:
    bot = AsyncMock()
    lock = Lock()
    bot.get_updates.return_value = [telegram_update(7, "Private note", reply_to)]
    await poll(bot, OwnerUpdates(topic_repo, OWNER, GROUP), lock)
    assert [m.text for m in topic_repo.history("browser", 0)] == ["Hello"]
    assert topic_repo.cursor() == 8

    bot.get_updates.reset_mock()
    bot.get_updates.return_value = [telegram_update(8, "Explicit reply", 107)]
    await poll(bot, OwnerUpdates(topic_repo, OWNER, GROUP), lock)
    bot.get_updates.assert_awaited_once_with(
        offset=8, timeout=25, allowed_updates=["message"]
    )
    assert [m.text for m in topic_repo.history("browser", 0)] == [
        "Hello",
        "Explicit reply",
    ]
    assert topic_repo.cursor() == 9


@pytest.mark.asyncio
async def test_delete_does_not_require_reply(topic_repo: MemoryRepository) -> None:
    bot = AsyncMock()
    bot.get_updates.return_value = [telegram_update(7, "/delete", None)]
    await poll(bot, OwnerUpdates(topic_repo, OWNER, GROUP), Lock())
    assert topic_repo.by_session("browser") is None
    assert topic_repo.messages == []
    assert topic_repo.cursor() == 8
