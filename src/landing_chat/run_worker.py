import asyncio
import logging

from .bootstrap import worker


async def retry(operation):
    while True:
        try:
            await operation()
        except Exception as exc:
            logging.warning(
                "%s failed (%s), retrying", operation.func.__name__, type(exc).__name__
            )
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(worker(retry))
