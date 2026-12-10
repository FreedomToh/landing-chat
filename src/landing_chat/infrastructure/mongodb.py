from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

from pymongo import MongoClient, ReturnDocument
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from ..application.ports import Unavailable
from ..domain.conversation import Conversation, Message, VisitorContact
from ..domain.delivery import DeliveryState


def conversation(doc):
    if doc:
        return Conversation(
            doc["_id"], VisitorContact(doc["name"], doc["email"]), doc.get("topic")
        )


def message(doc):
    if doc:
        return Message(
            doc["chat"],
            doc["body"],
            doc["direction"],
            DeliveryState(doc["status"]) if doc["status"] else None,
            doc["request_id"],
            doc["_id"],
        )


class Repository:
    def __init__(self, db, session):
        self.db = db
        self.session = session

    def next_id(self, name):
        row = self.db.state.find_one_and_update(
            {"_id": name},
            {"$inc": {"value": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
            session=self.session,
        )
        return row["value"]

    def by_session(self, session):
        return conversation(
            self.db.chats.find_one({"session": session}, session=self.session)
        )

    def by_topic(self, group, topic):
        return conversation(
            self.db.chats.find_one(
                {"group_id": group, "topic": topic}, session=self.session
            )
        )

    def create(self, session, contact):
        cid = self.next_id("chat")
        self.db.chats.insert_one(
            dict(_id=cid, session=session, name=contact.name, email=contact.email),
            session=self.session,
        )
        return Conversation(cid, contact)

    def previous(self, chat, key):
        return message(
            self.db.messages.find_one(
                {"chat": chat, "request_id": key}, session=self.session
            )
        )

    def save(self, msg):
        mid = self.next_id("message")
        self.db.messages.insert_one(
            dict(
                _id=mid,
                chat=msg.chat,
                request_id=msg.request_id,
                body=msg.text,
                direction=msg.direction,
                status=msg.status,
            ),
            session=self.session,
        )
        return replace(msg, id=mid)

    def enqueue(self, mid):
        self.db.messages.update_one(
            {"_id": mid}, {"$set": {"outbox": True}}, session=self.session
        )

    def count(self, subject, since):
        return self.db.limits.count_documents(
            {"subject": subject, "at": {"$gte": since}}, session=self.session
        )

    def record(self, subjects, now):
        self.db.limits.insert_many(
            [
                dict(
                    subject=s,
                    at=now,
                    expires=datetime.fromtimestamp(now + 60, UTC),
                )
                for s in subjects
            ],
            session=self.session,
        )

    def cursor(self):
        doc = self.db.state.find_one({"_id": "cursor"}, session=self.session)
        return doc["value"] if doc else None

    def advance(self, cursor):
        self.db.state.update_one(
            {"_id": "cursor"},
            {"$set": {"value": cursor}},
            upsert=True,
            session=self.session,
        )

    def delete(self, chat):
        self.db.messages.delete_many({"chat": chat}, session=self.session)
        self.db.chats.delete_one({"_id": chat}, session=self.session)

    def history(self, session, after):
        chat = self.by_session(session)
        if not chat:
            return []
        return [
            message(doc)
            for doc in self.db.messages.find(
                {"chat": chat.id, "_id": {"$gt": after}}, session=self.session
            )
            .sort("_id", 1)
            .limit(100)
        ]

    def unpublished(self):
        doc = self.db.messages.find_one(
            {"outbox": True}, sort=[("_id", 1)], session=self.session
        )
        return doc["_id"] if doc else None

    def published(self, mid):
        self.db.messages.update_one(
            {"_id": mid}, {"$unset": {"outbox": ""}}, session=self.session
        )

    def pending(self, mid):
        target = self.db.messages.find_one(
            {"_id": mid, "status": "pending"}, session=self.session
        )
        if target:
            cid = target["chat"]
            chat = self.db.chats.find_one({"_id": cid}, session=self.session)
            doc = self.db.messages.find_one(
                {"chat": cid, "status": "pending", "_id": {"$lte": mid}},
                sort=[("_id", 1)],
                session=self.session,
            )
            if chat and doc:
                return conversation(chat), message(doc)

    def bind(self, chat, group):
        self.db.chats.update_one(
            {"_id": chat.id},
            {"$set": {"topic": chat.topic, "group_id": group}},
            session=self.session,
        )

    def confirm(self, msg):
        self.db.messages.update_one(
            {"_id": msg.id},
            {"$set": {"status": msg.status.confirm()}},
            session=self.session,
        )


class MongoStore:
    def __init__(self, uri, database=None):
        self.client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        self.db = (
            self.client[database] if database else self.client.get_default_database()
        )

    def initialize(self):
        self.db.chats.create_index("session", unique=True)
        self.db.chats.create_index(
            [("group_id", 1), ("topic", 1)],
            unique=True,
            partialFilterExpression={"topic": {"$type": "number"}},
        )
        self.db.messages.create_index(
            [("chat", 1), ("request_id", 1)],
            unique=True,
            partialFilterExpression={"request_id": {"$type": "string"}},
        )
        self.db.messages.create_index([("chat", 1), ("_id", 1)])
        self.db.messages.create_index(
            [("outbox", 1), ("_id", 1)], partialFilterExpression={"outbox": True}
        )
        self.db.limits.create_index([("subject", 1), ("at", 1)])
        self.db.limits.create_index("expires", expireAfterSeconds=0)
        self.db.state.update_one(
            {"_id": "revision"}, {"$setOnInsert": {"value": 0}}, upsert=True
        )

    @contextmanager
    def transaction(self, write=False):
        # Read a consistent snapshot across the conversation and its messages.
        try:
            with self.client.start_session(snapshot=True) as session:
                yield Repository(self.db, session)
        except PyMongoError as exc:
            raise Unavailable("storage_unavailable") from exc

    def run(self, operation):
        def apply(session):
            # Serialize updates before evaluating session ownership and rate limits.
            repo = Repository(self.db, session)
            repo.next_id("revision")
            return operation(repo)

        try:
            with self.client.start_session() as session:
                return session.with_transaction(
                    apply,
                    read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority"),
                )
        except PyMongoError as exc:
            raise Unavailable("storage_unavailable") from exc
