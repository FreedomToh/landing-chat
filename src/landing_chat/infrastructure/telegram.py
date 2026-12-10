class TelegramGateway:
    def __init__(self, bot, group):
        self.bot, self.group = bot, group

    async def create_topic(self, name):
        result = await self.bot.create_forum_topic(self.group, name)
        return result.message_thread_id

    async def send(self, topic, contact, text):
        header = contact.name + (f" <{contact.email}>" if contact.email else "")
        await self.bot.send_message(
            self.group, header + "\n" + text, message_thread_id=topic
        )
