from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from landing_chat.application.conversations import Conversations, Rejected
from landing_chat.domain.conversation import Conversation, Message, VisitorContact
from landing_chat.domain.delivery import DeliveryState


class MemoryRepository:
    def __init__(self):
        self.chats: dict[str, Conversation] = {}
        self.messages: list[Message] = []
        self.jobs: list[int] = []
        self.counts: dict[str, int] = {}

    def run[T](self, operation: Callable[[MemoryRepository], T]) -> T:
        return operation(self)

    def snapshot(self) -> nullcontext[MemoryRepository]:
        return nullcontext(self)

    def by_session(self, session: str) -> Conversation | None:
        return self.chats.get(session)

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
