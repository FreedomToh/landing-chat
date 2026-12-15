from time import time

from .ports import Captcha, ConversationRepository, OwnerRepository, Store


class Rejected(Exception):
    pass


class Conversations:
    def __init__(self, store: Store[ConversationRepository], captcha: Captcha):
        self.store = store
        self.captcha = captcha

    def history(self, session, after):
        with self.store.snapshot() as repo:
            return repo.history(session, after)

    async def submit(self, session, ip, key, text, contact, token):
        def accept(repo, verified):
            chat = repo.by_session(session)
            prior = repo.previous(chat.id, key) if chat else None
            if prior:
                if prior.text != text:
                    raise Rejected("request_id_conflict")
                return prior
            if contact and chat:
                raise Rejected("chat_exists")
            if not contact and not chat:
                raise Rejected("no_chat")
            now = time()
            subjects = (session, "ip:" + ip)
            browser, address = (repo.count(subject, now - 60) for subject in subjects)
            if browser >= 12 or address >= 40:
                raise Rejected("rate_limited")
            if not verified and (browser >= 4 or address >= 12):
                raise Rejected("captcha_required")
            repo.record(subjects, now)
            chat = chat or repo.create(session, contact)
            message = repo.save(chat.append(text, key))
            repo.enqueue(message.id)
            return message

        try:
            return self.store.run(lambda repo: accept(repo, False))
        except Rejected as exc:
            if str(exc) != "captcha_required" or not token:
                raise
        if not await self.captcha.verify(token, ip):
            raise Rejected("captcha_required")
        return self.store.run(lambda repo: accept(repo, True))


class OwnerUpdates:
    def __init__(self, store: Store[OwnerRepository], owner, group):
        self.store, self.owner, self.group = store, owner, group

    def cursor(self):
        with self.store.snapshot() as repo:
            return repo.cursor()

    def receive(self, update_id, sender, group, topic, text, *, is_reply: bool):
        def apply(repo):
            if update_id < (repo.cursor() or 0):
                return "duplicate", None
            outcome, chat_id = "ignored", None
            stripped = text.strip() if text else ""
            if (
                sender == self.owner
                and group == self.group
                and topic
                and stripped
                and (stripped == "/delete" or is_reply)
            ):
                chat = repo.by_topic(group, topic)
                if chat:
                    chat_id = chat.id
                    if stripped == "/delete":
                        repo.delete(chat.id)
                        outcome = "conversation_deleted"
                    else:
                        repo.save(chat.append(text))
                        outcome = "reply_saved"
            repo.advance(update_id + 1)
            return outcome, chat_id

        return self.store.run(apply)
