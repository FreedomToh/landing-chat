import asyncio
from functools import partial

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from telegram import Bot

from .application.conversations import Conversations, OwnerUpdates
from .application.delivery import Delivery
from .entrypoints.amqp import process_queue
from .entrypoints.http import http_application
from .entrypoints.telegram import poll
from .infrastructure.captcha import Turnstile
from .infrastructure.rabbitmq import connect
from .infrastructure.sqlite import SQLiteStore
from .infrastructure.telegram import TelegramGateway


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHAT_")
    db: str = "chat.sqlite"
    secure_cookie: bool = True
    captcha_secret: SecretStr = SecretStr("")


class WorkerSettings(Settings):
    bot_token: SecretStr
    owner_id: int
    group_id: int
    amqp_url: SecretStr


def create_app(settings=None):
    settings = settings or Settings()
    store = SQLiteStore(settings.db)
    conversations = Conversations(
        store, Turnstile(settings.captcha_secret.get_secret_value())
    )
    return http_application(conversations, settings.secure_cookie, store.initialize)


async def worker(retry):
    config = WorkerSettings()
    store = SQLiteStore(config.db)
    store.initialize()
    async with Bot(config.bot_token.get_secret_value()) as bot:
        owner = OwnerUpdates(store, config.owner_id, config.group_id)
        delivery = Delivery(
            store, TelegramGateway(bot, config.group_id), config.group_id
        )
        lock = asyncio.Lock()
        queue = partial(connect, config.amqp_url.get_secret_value())
        await asyncio.gather(
            retry(partial(poll, bot, owner, lock)),
            retry(partial(process_queue, queue, delivery, lock)),
        )
