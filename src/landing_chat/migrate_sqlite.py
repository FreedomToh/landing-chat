"""Offline, atomic import from the former SQLite store into an empty MongoDB."""

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .bootstrap import Settings
from .infrastructure.mongodb import MongoStore


def migrate(path, store):
    store.initialize()
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")

        def copy(repo):
            db, session = repo.db, repo.session
            if any(
                db[name].find_one({}, session=session)
                for name in ("chats", "messages", "limits")
            ) or db.state.find_one({"_id": {"$ne": "revision"}}, session=session):
                raise ValueError("Migration requires an empty destination database")
            for table, query in (
                ("chats", "SELECT * FROM chats"),
                ("messages", "SELECT * FROM messages"),
            ):
                for row in source.execute(query):
                    doc = dict(row)
                    doc["_id"] = doc.pop("id")
                    if table == "messages" and doc["status"] == "pending":
                        doc["outbox"] = True
                    db[table].insert_one(doc, session=session)
            for key, query in (
                ("chat", "SELECT max(id) FROM chats"),
                ("message", "SELECT seq FROM sqlite_sequence WHERE name='messages'"),
                ("cursor", "SELECT cursor FROM polling"),
            ):
                row = source.execute(query).fetchone()
                if row and row[0] is not None:
                    db.state.insert_one({"_id": key, "value": row[0]}, session=session)
            for subject, at in source.execute(
                "SELECT subject, at FROM limits WHERE at >= unixepoch()-60"
            ):
                db.limits.insert_one(
                    {
                        "subject": subject,
                        "at": at,
                        "expires": datetime.fromtimestamp(at + 60, UTC),
                    },
                    session=session,
                )
            db.state.insert_one({"_id": "sqlite_imported"}, session=session)

        store.run(copy)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    store = MongoStore(Settings().mongo_uri.get_secret_value())
    try:
        migrate(args.source, store)
    finally:
        store.client.close()
