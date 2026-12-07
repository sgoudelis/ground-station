"""Tests for the background task helper."""

import asyncio
import gc
import logging

import pytest

from common import asynctasks

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_spawn_holds_task_until_done():
    release = asyncio.Event()
    finished = asyncio.Event()

    async def work():
        await release.wait()
        finished.set()

    asynctasks.spawn(work())
    await asyncio.sleep(0)
    # No caller reference is kept; the helper's own set must keep it alive.
    gc.collect()
    assert len(asynctasks._running) == 1

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    await asyncio.sleep(0)
    assert not asynctasks._running


@pytest.mark.asyncio
async def test_spawn_logs_failure(caplog):
    async def boom():
        raise RuntimeError("broken")

    with caplog.at_level(logging.ERROR, logger="async-tasks"):
        task = asynctasks.spawn(boom())
        await asyncio.wait([task])
        await asyncio.sleep(0)

    assert "broken" in caplog.text
    assert not asynctasks._running


@pytest.mark.asyncio
async def test_spawn_ignores_cancellation(caplog):
    async def forever():
        await asyncio.Event().wait()

    with caplog.at_level(logging.ERROR, logger="async-tasks"):
        task = asynctasks.spawn(forever())
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait([task])
        await asyncio.sleep(0)

    assert caplog.text == ""
    assert not asynctasks._running
