import logging

from .ports import DeliveryRepository, Queue, Store, Telegram

logger = logging.getLogger(__name__)


class Delivery:
    def __init__(
        self, store: Store[DeliveryRepository], telegram: Telegram, group: int
    ):
        self.store, self.telegram, self.group = store, telegram, group

    async def publish_next(self, queue: Queue):
        with self.store.snapshot() as repo:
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
            with self.store.snapshot() as repo:
                item = repo.pending(mid)
            if item is None:
                logger.info("No pending delivery for job message_id=%s", mid)
                return
            chat, message = item
            topic = chat.topic
            if topic is None:
                logger.info(
                    "Creating Telegram topic chat_id=%s message_id=%s group_id=%s",
                    chat.id,
                    message.id,
                    self.group,
                )
                topic = await self.telegram.create_topic(chat.contact.name)
                chat = chat.bind(topic)
                self.store.run(lambda repo, chat=chat: repo.bind(chat, self.group))
                logger.info(
                    "Saved Telegram topic chat_id=%s topic_id=%s", chat.id, topic
                )
            logger.info(
                "Sending to Telegram message_id=%s chat_id=%s topic_id=%s",
                message.id,
                chat.id,
                topic,
            )
            await self.telegram.send(topic, chat.contact, message.text)
            self.store.run(lambda repo, message=message: repo.confirm(message))
            logger.info(
                "Recorded delivery message_id=%s chat_id=%s topic_id=%s",
                message.id,
                chat.id,
                topic,
            )
            if message.id == mid:
                return
