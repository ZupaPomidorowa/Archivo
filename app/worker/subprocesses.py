"""Running external OCR tools: own process group, optional time limit, killed on cancellation."""

import asyncio
import logging
import os
import signal
import time
from collections.abc import Callable, Sequence
from contextlib import suppress

from app.worker.errors import PermanentError, system_error

logger = logging.getLogger("ocr.worker")

TICK_SECONDS = 2.0
KILL_GRACE_SECONDS = 5.0


class ToolTimeout(Exception):
    """The tool ran longer than its time limit and was killed."""


async def run_process(
    command: Sequence[str],
    *,
    env: dict[str, str] | None = None,
    tick: Callable[[], None] | None = None,
    tick_seconds: float = TICK_SECONDS,
    time_limit: float | None = None,
) -> int:
    """Run `command` in its own process group and return its exit code.

    Output is discarded: it may contain document details, and logs must not. On cancellation
    or after `time_limit` seconds (`ToolTimeout`), the whole group gets SIGTERM, then SIGKILL.
    A tool that cannot be started at all raises `PermanentError` or `TransientError`.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError):
        logger.error("tool_unavailable tool=%s", os.path.basename(command[0]))
        raise PermanentError("processing_failed") from None
    except OSError as error:
        raise system_error(error) from None
    deadline = None if time_limit is None else time.monotonic() + time_limit
    waiter = asyncio.ensure_future(process.wait())
    try:
        while True:
            wait = tick_seconds
            if deadline is not None:
                wait = min(wait, max(deadline - time.monotonic(), 0))
            done, _ = await asyncio.wait({waiter}, timeout=wait)
            if done:
                return waiter.result()
            if deadline is not None and time.monotonic() >= deadline:
                raise ToolTimeout()
            if tick is not None:
                tick()
    except BaseException:
        await _kill_group(process, waiter)
        raise


def _signal_group(process, sig):
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)


async def _kill_group(process, waiter):
    """SIGTERM, a grace period, then SIGKILL for anything left (even if cancelled again)."""
    try:
        if not waiter.done():
            _signal_group(process, signal.SIGTERM)
            await asyncio.wait({waiter}, timeout=KILL_GRACE_SECONDS)
    finally:
        _signal_group(process, signal.SIGKILL)  # Also catches children that outlived the tool.
