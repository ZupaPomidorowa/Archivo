import asyncio
import logging

logger = logging.getLogger("ocr.operations")


async def finish_before_cancel(coroutine):
    """Do not close an upload stream while its thread or persistence operation still uses it."""
    task = asyncio.create_task(coroutine)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
        except Exception:
            if cancelled:
                logger.warning("cancelled_operation_failed")
                raise asyncio.CancelledError() from None
            raise
    if cancelled:
        raise asyncio.CancelledError()
    return result
