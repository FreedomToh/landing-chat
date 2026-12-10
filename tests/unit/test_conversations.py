from contextlib import nullcontext
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from landing_chat.application.conversations import Conversations, Rejected
from landing_chat.domain.conversation import Conversation, VisitorContact
from landing_chat.domain.delivery import DeliveryState


class MemoryRepository:
    def __init__(self):
        self.chat = None
        self.messages = []
        self.jobs = []
        self.counts = {}

    def run(self, operation):
        return operation(self)

    def transaction(self, write=True):
        return nullcontext(self)

    def by_session(self, session):
        return self.chat

    def create(self, session, contact):
        self.chat = Conversation(1, contact)
        return self.chat

    def count(self, subject, since):
        return self.counts.get(subject, 0)

    def record(self, subjects, now):
        for subject in subjects:
            self.counts[subject] = self.count(subject, 0) + 1

    def previous(self, chat, key):
        return next((m for m in self.messages if m.request_id == key), None)

    def save(self, message):
        saved = replace(message, id=len(self.messages) + 1)
        self.messages.append(saved)
        return saved

    def enqueue(self, mid):
        self.jobs.append(mid)


class ConversationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.contact = VisitorContact("Alice")
        self.repo = MemoryRepository()
        self.captcha = AsyncMock()
        self.service = Conversations(self.repo, self.captcha)

    def test_domain(self):
        chat = Conversation(12, self.contact).bind(123)
        self.assertEqual(chat.bind(123), chat)
        with self.assertRaises(ValueError):
            chat.bind(124)
        with self.assertRaises(ValueError):
            chat.append(" ")
        self.assertIsNone(chat.append("reply").status)
        message = chat.append("hello", "key")
        self.assertEqual(message.status, DeliveryState.PENDING)
        self.assertEqual(message.status.confirm(), DeliveryState.DELIVERED)

    async def submit(self, key, contact=None, token=None):
        return await self.service.submit("browser", "ip", key, "hello", contact, token)

    async def test_retry_keeps_message_identity_and_outbox(self):
        first = await self.submit("key", self.contact)
        self.assertEqual(first, await self.submit("key", self.contact))
        self.assertEqual(self.repo.jobs, [first.id])
        self.captcha.verify.assert_not_awaited()

    async def test_captcha_and_hard_limit(self):
        await self.submit("first", self.contact)
        self.repo.counts["browser"] = 4
        with self.assertRaisesRegex(Rejected, "captcha_required"):
            await self.submit("more")
        self.captcha.verify.return_value = False
        with self.assertRaisesRegex(Rejected, "captcha_required"):
            await self.submit("more", token="bad")
        self.captcha.verify.return_value = True
        await self.submit("more", token="valid")
        self.repo.counts["ip:ip"] = 40
        with self.assertRaisesRegex(Rejected, "rate_limited"):
            await self.submit("last", token="valid")
        self.assertEqual(self.repo.jobs, [1, 2])
