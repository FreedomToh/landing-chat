import asyncio
import logging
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
from .infrastructure.mongodb import MongoStore
from .infrastructure.rabbitmq import connect
from .infrastructure.telegram import TelegramGateway

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHAT_")
    mongo_uri: SecretStr = SecretStr(
        "mongodb://localhost:27017/landing_chat?replicaSet=rs0&directConnection=true"
    )
    secure_cookie: bool = True
    captcha_secret: SecretStr = SecretStr("")

    api_host: str = "127.0.0.1"
    api_port: int = 8000


class WorkerSettings(Settings):
    bot_token: SecretStr
    owner_id: int
    group_id: int
    amqp_url: SecretStr


def create_app(settings=None):
    settings = settings or Settings()
    store = MongoStore(settings.mongo_uri.get_secret_value())
    conversations = Conversations(
        store, Turnstile(settings.captcha_secret.get_secret_value())
    )
    return http_application(
        conversations, settings.secure_cookie, store.initialize, store.client.close
    )


async def worker(retry):
    logger.info("Starting worker")
    # BaseSettings supplies these required fields from its configured sources.
    config = WorkerSettings()  # pyright: ignore[reportCallIssue]
    store = MongoStore(config.mongo_uri.get_secret_value())
    store.initialize()
    logger.info("MongoDB ready; connecting to Telegram group_id=%s", config.group_id)
    async with Bot(config.bot_token.get_secret_value()) as bot:
        logger.info("Telegram bot ready; starting polling and queue processing")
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
