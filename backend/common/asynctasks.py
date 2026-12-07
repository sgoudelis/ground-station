"""Fire-and-forget asyncio tasks that stay referenced until they finish."""

import asyncio
import logging
from typing import Any, Coroutine

logger = logging.getLogger("async-tasks")

# The event loop keeps only weak references to tasks, so a task nobody holds
# can be garbage-collected before it completes.
_running: set[asyncio.Task] = set()


def _finished(task: asyncio.Task) -> None:
    _running.discard(task)
    # Retrieve the result so a failure is logged instead of surfacing only as
    # "Task exception was never retrieved" at collection time.
    if not task.cancelled() and (error := task.exception()):
        logger.error(
            "Background task %s failed: %s",
            task.get_name(),
            error,
            exc_info=(type(error), error, error.__traceback__),
        )


def spawn(coroutine: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """Schedule a coroutine on the running loop and hold it until it is done."""
    task = asyncio.create_task(coroutine)
    _running.add(task)
    task.add_done_callback(_finished)
    return task
