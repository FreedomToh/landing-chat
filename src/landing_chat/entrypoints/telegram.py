import logging

logger = logging.getLogger(__name__)


async def poll(bot, owner, lock):
    updates = await bot.get_updates(
        offset=owner.cursor(), timeout=25, allowed_updates=["message"]
    )
    for update in updates:
        msg = update.message
        sender = (
            msg.from_user.id if msg and msg.from_user and not msg.sender_chat else None
        )
        async with lock:
            logger.info("Processing Telegram update update_id=%s", update.update_id)
            outcome, chat_id = owner.receive(
                update.update_id,
                sender,
                msg.chat_id if msg else None,
                msg.message_thread_id if msg and msg.is_topic_message else None,
                msg.text if msg else None,
            )
            logger.info(
                "Processed Telegram update update_id=%s outcome=%s chat_id=%s",
                update.update_id,
                outcome,
                chat_id,
            )
