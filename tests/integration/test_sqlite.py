import sqlite3
from pathlib import Path

import pytest

from landing_chat.application.ports import Unavailable
from landing_chat.domain.conversation import Message, VisitorContact
from landing_chat.infrastructure.sqlite import Repository, SQLiteStore


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    store = SQLiteStore(tmp_path / "chat.sqlite3")
    store.initialize()
    return store


def test_file_persists_across_store_instances_and_snapshot_is_stable(
    store: SQLiteStore,
) -> None:
    assert store.run(lambda repo: repo.cursor()) is None
    store.run(lambda repo: repo.advance(7))
    store.close()

    other = SQLiteStore(store.path)
    other.initialize()
    with other.snapshot() as repo:
        assert repo.cursor() == 7
        store.run(lambda writer: writer.advance(8))
        assert repo.cursor() == 7

    with other.snapshot() as repo:
        assert repo.cursor() == 8


def test_operation_exception_rolls_back_all_writes(store: SQLiteStore) -> None:
    def abort(repo: Repository) -> None:
        chat = repo.create("session", VisitorContact("Alice"))
        saved = repo.save(chat.append("hello", "request"))
        assert saved.id is not None
        repo.enqueue(saved.id)
        repo.record(("session", "ip:visitor"), 100.0)
        repo.advance(4)
        raise ValueError("operation aborted")

    with pytest.raises(ValueError, match="operation aborted"):
        store.run(abort)

    with SQLiteStore(store.path).snapshot() as repo:
        assert repo.by_session("session") is None
        assert repo.history("session", 0) == []
        assert repo.unpublished() is None
        assert repo.count("session", 40.0) == 0
        assert repo.cursor() is None


def test_constraint_error_is_unavailable_and_rolls_back(store: SQLiteStore) -> None:
    def insert_without_message(repo: Repository) -> None:
        repo.advance(4)
        repo.enqueue(1)

    with pytest.raises(Unavailable, match="storage_unavailable") as failure:
        store.run(insert_without_message)
    assert isinstance(failure.value.__cause__, sqlite3.IntegrityError)

    with store.snapshot() as repo:
        assert repo.cursor() is None
        assert repo.unpublished() is None


def test_outbox_order_pending_and_delete(store: SQLiteStore) -> None:
    def seed(repo: Repository) -> tuple[int, Message, Message, Message]:
        other_chat = repo.create("other", VisitorContact("Bob"))
        chat = repo.create("session", VisitorContact("Alice"))
        repo.bind(chat.bind(41), -100)
        unrelated = repo.save(other_chat.append("unrelated", "other-key"))
        first = repo.save(chat.append("first", "first-key"))
        last = repo.save(chat.append("last", "last-key"))
        for saved in (last, first):
            assert saved.id is not None
            repo.enqueue(saved.id)
        return chat.id, unrelated, first, last

    chat_id, unrelated, first, last = store.run(seed)
    first_id, last_id = first.id, last.id
    assert first_id is not None and last_id is not None
    with store.snapshot() as repo:
        chat = repo.by_topic(-100, 41)
        assert chat is not None and chat.id == chat_id
        assert repo.previous(chat_id, "first-key") == first
        assert repo.unpublished() == first_id
        assert repo.pending(last_id) == (chat, first)

    def publish_and_confirm(repo: Repository) -> None:
        repo.published(first_id)
        repo.confirm(first)

    store.run(publish_and_confirm)
    with store.snapshot() as repo:
        assert repo.unpublished() == last_id
        assert repo.pending(first_id) is None
        assert repo.pending(last_id) == (chat, last)

    store.run(lambda repo: repo.delete(chat_id))
    with store.snapshot() as repo:
        assert repo.by_topic(-100, 41) is None
        assert repo.history("session", 0) == []
        assert repo.history("other", 0) == [unrelated]
        assert repo.unpublished() is None
        assert repo.pending(last_id) is None

    def create_again(repo: Repository) -> Message:
        chat = repo.create("session", VisitorContact("Carol"))
        return repo.save(chat.append("new conversation", "first-key"))

    new = store.run(create_again)
    assert new.id is not None and new.id > last_id
    with store.snapshot() as repo:
        assert repo.pending(last_id) is None


def test_history_paginates_by_message_id(store: SQLiteStore) -> None:
    def seed(repo: Repository) -> list[Message]:
        chat = repo.create("session", VisitorContact("Alice"))
        other = repo.create("other", VisitorContact("Bob"))
        saved = []
        for index in range(101):
            saved.append(repo.save(chat.append(str(index))))
            repo.save(other.append("not in this history"))
        return saved

    saved = store.run(seed)
    with store.snapshot() as repo:
        page = repo.history("session", 0)
        assert page == saved[:100]
        after = page[-1].id
        assert after is not None
        assert repo.history("session", after) == saved[100:]
