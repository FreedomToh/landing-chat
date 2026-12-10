import logging

from .ports import Queue, Store, Telegram

logger = logging.getLogger(__name__)


class Delivery:
    def __init__(self, store: Store, telegram: Telegram, group: int):
        self.store, self.telegram, self.group = store, telegram, group

    async def publish_next(self, queue: Queue):
        with self.store.transaction(False) as repo:
            mid = repo.unpublished()
        if mid is None:
            return False
        logger.info("Publishing delivery job message_id=%s", mid)
        await queue.publish(mid)
        logger.info("Broker confirmed publication message_id=%s", mid)
        self.store.run(lambda repo: repo.published(mid))
        return True

    async def deliver(self, mid):
        while True:
            with self.store.transaction(False) as repo:
                item = repo.pending(mid)
            if item is None:
                logger.info("No pending delivery for job message_id=%s", mid)
                return
            chat, message = item
            if chat.topic is None:
                logger.info("Creating Telegram topic chat_id=%s message_id=%s group_id=%s",
                            chat.id, message.id, self.group)
                chat = chat.bind(await self.telegram.create_topic(chat.contact.name))
                self.store.run(lambda repo: repo.bind(chat, self.group))
                logger.info("Saved Telegram topic chat_id=%s topic_id=%s", chat.id, chat.topic)
            logger.info("Sending to Telegram message_id=%s chat_id=%s topic_id=%s",
                        message.id, chat.id, chat.topic)
            await self.telegram.send(chat.topic, chat.contact, message.text)
            self.store.run(lambda repo: repo.confirm(message))
            logger.info("Recorded delivery message_id=%s chat_id=%s topic_id=%s",
                        message.id, chat.id, chat.topic)
            if message.id == mid:
                return
