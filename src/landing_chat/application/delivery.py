from .ports import Store, Telegram, Queue


class Delivery:
    def __init__(self, store: Store, telegram: Telegram, group: int):
        self.store, self.telegram, self.group = store, telegram, group

    async def publish_next(self, queue: Queue):
        with self.store.transaction(False) as repo:
            mid = repo.unpublished()
        if mid is None:
            return False
        await queue.publish(mid)
        with self.store.transaction() as repo:
            repo.published(mid)
        return True

    async def deliver(self, mid):
        while True:
            with self.store.transaction(False) as repo:
                item = repo.pending(mid)
            if item is None:
                return
            chat, message = item
            if chat.topic is None:
                chat = chat.bind(await self.telegram.create_topic(chat.contact.name))
                with self.store.transaction() as repo:
                    repo.bind(chat, self.group)
            await self.telegram.send(chat.topic, chat.contact, message.text)
            with self.store.transaction() as repo:
                repo.confirm(message)
