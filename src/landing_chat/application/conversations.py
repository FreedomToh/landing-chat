from time import time

from .ports import Captcha, Store


class Rejected(Exception):
    pass


class Conversations:
    def __init__(self, store: Store, captcha: Captcha):
        self.store = store
        self.captcha = captcha

    def history(self, session, after):
        with self.store.transaction(False) as repo:
            return repo.history(session, after)

    async def submit(self, session, ip, key, text, contact, token):
        def accept(verified):
            with self.store.transaction() as repo:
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
                browser, address = (
                    repo.count(subject, now - 60) for subject in subjects
                )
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
            return accept(False)
        except Rejected as exc:
            if str(exc) != "captcha_required" or not token:
                raise
        if not await self.captcha.verify(token, ip):
            raise Rejected("captcha_required")
        return accept(True)


class OwnerUpdates:
    def __init__(self, store: Store, owner, group):
        self.store, self.owner, self.group = store, owner, group

    def cursor(self):
        with self.store.transaction(False) as repo:
            return repo.cursor()

    def receive(self, update_id, sender, group, topic, text):
        with self.store.transaction() as repo:
            if update_id < (repo.cursor() or 0):
                return
            if (
                sender == self.owner
                and group == self.group
                and topic
                and text
                and text.strip()
            ):
                chat = repo.by_topic(group, topic)
                if chat:
                    if text.strip() == "/delete":
                        repo.delete(chat.id)
                    else:
                        repo.save(chat.append(text))
            repo.advance(update_id + 1)
