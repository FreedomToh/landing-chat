import asyncio
import logging

from landing_chat.bootstrap import worker


async def retry(operation):
    while True:
        try:
            await operation()
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "%s failed (%s): %s; retrying in 2s",
                operation.func.__name__,
                type(exc).__name__,
                exc,
                exc_info=False,
            )
            await asyncio.sleep(2)


if __name__ == "__main__":
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("landing_chat").setLevel(logging.INFO)
    asyncio.run(worker(retry))
