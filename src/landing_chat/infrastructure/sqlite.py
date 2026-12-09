import sqlite3
from contextlib import contextmanager
from dataclasses import replace

from ..application.ports import Unavailable
from ..domain.conversation import Conversation, Message, VisitorContact
from ..domain.delivery import DeliveryState


def conversation(row):
    if row:
        return Conversation(
            row["chat_id"], VisitorContact(row["name"], row["email"]), row["topic"]
        )


def message(row):
    if row:
        return Message(
            row["chat"],
            row["body"],
            row["direction"],
            DeliveryState(row["status"]) if row["status"] else None,
            row["request_id"],
            row["id"],
        )


class Repository:
    def __init__(self, db):
        self.db = db

    def by_session(self, session):
        return conversation(
            self.db.execute(
                "SELECT *,id AS chat_id FROM chats WHERE session=?", (session,)
            ).fetchone()
        )

    def by_topic(self, group, topic):
        return conversation(
            self.db.execute(
                "SELECT *,id AS chat_id FROM chats WHERE group_id=? AND topic=?",
                (group, topic),
            ).fetchone()
        )

    def create(self, session, contact):
        cid = self.db.execute(
            "INSERT INTO chats(session,name,email) VALUES (?,?,?)",
            (session, contact.name, contact.email),
        ).lastrowid
        return Conversation(cid, contact)

    def previous(self, chat, key):
        return message(
            self.db.execute(
                "SELECT * FROM messages WHERE chat=? AND request_id=?", (chat, key)
            ).fetchone()
        )

    def save(self, msg):
        mid = self.db.execute(
            """INSERT INTO messages(chat,request_id,body,direction,status)
            VALUES (?,?,?,?,?)""",
            (msg.chat, msg.request_id, msg.text, msg.direction, msg.status),
        ).lastrowid
        return replace(msg, id=mid)

    def enqueue(self, mid):
        self.db.execute("INSERT INTO outbox VALUES (?)", (mid,))

    def count(self, subject, since):
        return self.db.execute(
            "SELECT count(*) FROM limits WHERE subject=? AND at>=?", (subject, since)
        ).fetchone()[0]

    def record(self, subjects, now):
        self.db.execute("DELETE FROM limits WHERE at<?", (now - 60,))
        self.db.executemany(
            "INSERT INTO limits VALUES (?,?)", [(subject, now) for subject in subjects]
        )

    def cursor(self):
        row = self.db.execute("SELECT cursor FROM polling").fetchone()
        return row[0] if row else None

    def advance(self, cursor):
        self.db.execute("INSERT OR REPLACE INTO polling VALUES (1,?)", (cursor,))

    def delete(self, chat):
        self.db.execute("DELETE FROM chats WHERE id=?", (chat,))

    def history(self, session, after):
        rows = self.db.execute(
            """SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat
            WHERE session=? AND m.id>? ORDER BY m.id LIMIT 100""",
            (session, after),
        )
        return [message(row) for row in rows]

    def unpublished(self):
        row = self.db.execute("SELECT id FROM outbox ORDER BY id LIMIT 1").fetchone()
        return row[0] if row else None

    def published(self, mid):
        self.db.execute("DELETE FROM outbox WHERE id=?", (mid,))

    def pending(self, mid):
        row = self.db.execute(
            """SELECT m.*,c.id AS chat_id,c.name,c.email,c.topic FROM messages m
            JOIN chats c ON m.chat=c.id WHERE m.status='pending' AND m.id<=?
            AND m.chat=(SELECT chat FROM messages WHERE id=? AND status='pending')
            ORDER BY m.id LIMIT 1""",
            (mid, mid),
        ).fetchone()
        if row:
            return conversation(row), message(row)

    def bind(self, chat, group):
        self.db.execute(
            "UPDATE chats SET group_id=?,topic=? WHERE id=?",
            (group, chat.topic, chat.id),
        )

    def confirm(self, msg):
        self.db.execute(
            "UPDATE messages SET status=? WHERE id=?", (msg.status.confirm(), msg.id)
        )


class SQLiteStore:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        try:
            db = sqlite3.connect(self.path, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                yield db
                db.commit()
            finally:
                db.close()
        except sqlite3.Error as exc:
            raise Unavailable("storage_unavailable") from exc

    @contextmanager
    def transaction(self, write=True):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield Repository(db)

    def initialize(self):
        with self.connection() as db:
            db.executescript(SCHEMA)


SCHEMA = """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS chats(
                    id INTEGER PRIMARY KEY, session TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL, email TEXT, group_id INTEGER, topic INTEGER,
                    UNIQUE(group_id, topic));
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat INTEGER NOT NULL REFERENCES chats ON DELETE CASCADE,
                    request_id TEXT, body TEXT NOT NULL, direction TEXT NOT NULL,
                    status TEXT, UNIQUE(chat,request_id));
                CREATE TABLE IF NOT EXISTS outbox(
                    id INTEGER PRIMARY KEY REFERENCES messages ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS limits(subject TEXT, at REAL);
                CREATE INDEX IF NOT EXISTS limits_subject ON limits(subject,at);
                CREATE TABLE IF NOT EXISTS polling(id INTEGER PRIMARY KEY, cursor INTEGER);
            CREATE INDEX IF NOT EXISTS history_position ON messages(chat,id);
"""
