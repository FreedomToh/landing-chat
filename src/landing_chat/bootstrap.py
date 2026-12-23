import asyncio
import logging
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from telegram import Bot

from .application.conversations import Conversations, OwnerUpdates
from .application.delivery import Delivery
from .entrypoints.amqp import process_queue
from .entrypoints.http import http_application
from .entrypoints.telegram import poll
from .infrastructure.captcha import Turnstile
from .infrastructure.mongodb import MongoStore
from .infrastructure.rabbitmq import connect
from .infrastructure.sqlite import SQLiteStore
from .infrastructure.telegram import TelegramGateway

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHAT_")
    storage: Literal["mongo", "sqlite"] = "mongo"
    mongo_uri: SecretStr = SecretStr(
        "mongodb://localhost:27017/landing_chat?replicaSet=rs0&directConnection=true"
    )
    sqlite_path: Path = Path("chat.sqlite")
    secure_cookie: bool = True
    captcha_secret: SecretStr = SecretStr("")
    cors_allowed_origins: Annotated[tuple[str, ...], NoDecode] = Field(
        default=(), validation_alias="CORS_ALLOWED_HOSTS"
    )

    api_host: str = "127.0.0.1"
    api_port: int = 8000

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def parse_cors_hosts(cls, value: str | tuple[str, ...]) -> tuple[str, ...]:
        entries = value.split(";") if isinstance(value, str) else value
        origins = []
        for entry in entries:
            entry = entry.strip()
            if not entry:
                continue
            if "*" in entry or any(char.isspace() for char in entry):
                raise ValueError("CORS_ALLOWED_HOSTS requires exact hosts or origins")
            origin = AnyHttpUrl(entry if "://" in entry else f"https://{entry}")
            if (
                origin.path not in (None, "/")
                or origin.query is not None
                or origin.fragment is not None
                or origin.username is not None
                or origin.password is not None
            ):
                raise ValueError("CORS_ALLOWED_HOSTS requires hosts or HTTP(S) origins")
            origins.append(str(origin).removesuffix("/"))
        return tuple(origins)


class WorkerSettings(Settings):
    bot_token: SecretStr
    owner_id: int
    group_id: int
    amqp_url: SecretStr


def create_store(settings: Settings) -> MongoStore | SQLiteStore:
    if settings.storage == "sqlite":
        return SQLiteStore(settings.sqlite_path)
    return MongoStore(settings.mongo_uri.get_secret_value())


def create_app(settings: Settings | None = None):
    settings = settings or Settings()
    store = create_store(settings)
    conversations = Conversations(
        store, Turnstile(settings.captcha_secret.get_secret_value())
    )
    return http_application(
        conversations,
        settings.secure_cookie,
        store.initialize,
        store.close,
        cors_allowed_origins=settings.cors_allowed_origins,
    )


async def worker(retry):
    logger.info("Starting worker")
    # BaseSettings supplies these required fields from its configured sources.
    config = WorkerSettings()  # pyright: ignore[reportCallIssue]
    store = create_store(config)
    try:
        store.initialize()
        logger.info(
            "Storage ready backend=%s; connecting to Telegram group_id=%s",
            config.storage,
            config.group_id,
        )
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
    finally:
        store.close()
