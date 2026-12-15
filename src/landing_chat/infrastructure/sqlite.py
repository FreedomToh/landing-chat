import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep

from ..application.ports import Unavailable
from ..domain.conversation import Conversation, Message, VisitorContact
from ..domain.delivery import DeliveryState

LOCK_TIMEOUT = 10.0


def conversation(row: sqlite3.Row) -> Conversation:
    return Conversation(
        row["chat_id"], VisitorContact(row["name"], row["email"]), row["topic"]
    )


def message(row: sqlite3.Row) -> Message:
    return Message(
        row["chat"],
        row["body"],
        row["direction"],
        DeliveryState(row["status"]) if row["status"] else None,
        row["request_id"],
        row["id"],
    )


class Repository:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def by_session(self, session: str) -> Conversation | None:
        row = self.db.execute(
            "SELECT *,id AS chat_id FROM chats WHERE session=?", (session,)
        ).fetchone()
        return conversation(row) if row else None

    def by_topic(self, group: int, topic: int) -> Conversation | None:
        row = self.db.execute(
            "SELECT *,id AS chat_id FROM chats WHERE group_id=? AND topic=?",
            (group, topic),
        ).fetchone()
        return conversation(row) if row else None

    def create(self, session: str, contact: VisitorContact) -> Conversation:
        cid = self.db.execute(
            "INSERT INTO chats(session,name,email) VALUES (?,?,?)",
            (session, contact.name, contact.email),
        ).lastrowid
        if cid is None:
            raise Unavailable("storage_unavailable")
        return Conversation(cid, contact)

    def previous(self, chat: int, key: str) -> Message | None:
        row = self.db.execute(
            "SELECT * FROM messages WHERE chat=? AND request_id=?", (chat, key)
        ).fetchone()
        return message(row) if row else None

    def save(self, message: Message) -> Message:
        mid = self.db.execute(
            """INSERT INTO messages(chat,request_id,body,direction,status)
            VALUES (?,?,?,?,?)""",
            (
                message.chat,
                message.request_id,
                message.text,
                message.direction,
                message.status,
            ),
        ).lastrowid
        if mid is None:
            raise Unavailable("storage_unavailable")
        return replace(message, id=mid)

    def enqueue(self, mid: int) -> None:
        self.db.execute("INSERT INTO outbox VALUES (?)", (mid,))

    def count(self, subject: str, since: float) -> int:
        return self.db.execute(
            "SELECT count(*) FROM limits WHERE subject=? AND at>=?", (subject, since)
        ).fetchone()[0]

    def record(self, subjects: tuple[str, ...], now: float) -> None:
        self.db.execute("DELETE FROM limits WHERE at<?", (now - 60,))
        self.db.executemany(
            "INSERT INTO limits VALUES (?,?)", [(subject, now) for subject in subjects]
        )

    def cursor(self) -> int | None:
        row = self.db.execute("SELECT cursor FROM polling").fetchone()
        return row[0] if row else None

    def advance(self, cursor: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO polling VALUES (1,?)", (cursor,))

    def delete(self, chat: int) -> None:
        self.db.execute("DELETE FROM chats WHERE id=?", (chat,))

    def history(self, session: str, after: int) -> list[Message]:
        rows = self.db.execute(
            """SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat
            WHERE c.session=? AND m.id>? ORDER BY m.id LIMIT 100""",
            (session, after),
        )
        return [message(row) for row in rows]

    def unpublished(self) -> int | None:
        row = self.db.execute("SELECT id FROM outbox ORDER BY id LIMIT 1").fetchone()
        return row[0] if row else None

    def published(self, mid: int) -> None:
        self.db.execute("DELETE FROM outbox WHERE id=?", (mid,))

    def pending(self, mid: int) -> tuple[Conversation, Message] | None:
        row = self.db.execute(
            """SELECT m.*,c.id AS chat_id,c.name,c.email,c.topic FROM messages m
            JOIN chats c ON m.chat=c.id WHERE m.status='pending' AND m.id<=?
            AND m.chat=(SELECT chat FROM messages WHERE id=? AND status='pending')
            ORDER BY m.id LIMIT 1""",
            (mid, mid),
        ).fetchone()
        return (conversation(row), message(row)) if row else None

    def bind(self, chat: Conversation, group: int) -> None:
        self.db.execute(
            "UPDATE chats SET group_id=?,topic=? WHERE id=?",
            (group, chat.topic, chat.id),
        )

    def confirm(self, message: Message) -> None:
        if message.status is None:
            raise ValueError("Cannot confirm a message without a delivery state")
        self.db.execute(
            "UPDATE messages SET status=? WHERE id=?",
            (message.status.confirm(), message.id),
        )


class SQLiteStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            with closing(
                sqlite3.connect(self.path, timeout=LOCK_TIMEOUT, autocommit=True)
            ) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                # Operations explicitly BEGIN; finish the transaction in SQL.
                try:
                    yield db
                    if db.in_transaction:
                        db.execute("COMMIT")
                finally:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
        except sqlite3.Error as exc:
            raise Unavailable("storage_unavailable") from exc

    def initialize(self) -> None:
        with self._connection() as db:
            # Two processes may open the old journal mode before either switches it.
            # The switch can return BUSY without invoking SQLite's busy timeout.
            deadline = monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()
                    if mode is None or mode[0] != "wal":
                        raise Unavailable("storage_unavailable")
                    break
                except sqlite3.OperationalError as exc:
                    if (
                        exc.sqlite_errorcode != sqlite3.SQLITE_BUSY
                        or monotonic() >= deadline
                    ):
                        raise
                    sleep(0.05)
            db.executescript(SCHEMA)

    def close(self) -> None:
        """Connections are closed at the end of each operation."""

    @contextmanager
    def snapshot(self) -> Iterator[Repository]:
        with self._connection() as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield Repository(db)

    def run[T](self, operation: Callable[[Repository], T]) -> T:
        with self._connection() as db:
            # Reserve the writer before reading state for limits and duplicate checks.
            db.execute("BEGIN IMMEDIATE")
            return operation(Repository(db))


SCHEMA = """
BEGIN IMMEDIATE;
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
COMMIT;
"""
