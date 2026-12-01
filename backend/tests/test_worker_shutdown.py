"""IntegrationWorker shutdown ordering (no Redis / database: fakes).

Windows has no signal handlers, so Ctrl+C CANCELS the worker's main task
instead of setting ``stop``. Every child task (consumers, sweeper, priority)
must have finished before ``run`` returns or propagates the cancellation:
the caller (app/worker.py) closes Redis, HTTP and the database right after.
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.integrations.worker import IntegrationWorker
from tests.conftest import make_settings


class FakeQueue:
    """Blocks in ``read`` like XREADGROUP; reading after ``close`` fails like
    a closed Redis connection."""

    def __init__(self) -> None:
        self.closed = False
        self.reads_after_close = 0

    async def ensure_group(self) -> None:
        return None

    async def read(self, consumer: str, *, block_ms: int) -> list[Any]:
        if self.closed:
            self.reads_after_close += 1
            raise ConnectionError("Connection closed by server.")
        await asyncio.sleep(block_ms / 1000)
        if self.closed:
            self.reads_after_close += 1
            raise ConnectionError("Connection closed by server.")
        return []


class Child:
    """A long-running child (stands in for the priority loop)."""

    def __init__(self) -> None:
        self.finished = False

    async def run(self, stop: asyncio.Event) -> None:
        try:
            await stop.wait()
        finally:
            self.finished = True


def _worker(queue: FakeQueue, child: Child) -> IntegrationWorker:
    runtime = SimpleNamespace(queue=queue, settings=make_settings(worker_poll_seconds=0.05))
    worker = IntegrationWorker(
        None,  # type: ignore[arg-type] - the sweeper is replaced below
        runtime,  # type: ignore[arg-type]
        worker_id="test",
        concurrency=2,
        priority=child,  # type: ignore[arg-type]
    )

    async def no_sweep(now: Any = None) -> dict[str, int]:
        return {}

    worker.sweep_once = no_sweep  # type: ignore[method-assign]
    return worker


CHILD_NAMES = {"consumer-0", "consumer-1", "sweeper", "priority"}


def _children() -> set[str]:
    return {
        task.get_name()
        for task in asyncio.all_tasks()
        if not task.done() and task.get_name() in CHILD_NAMES
    }


async def test_cancelling_run_stops_and_awaits_every_child_before_propagating(
    caplog: pytest.LogCaptureFixture,
) -> None:
    queue, child = FakeQueue(), Child()
    worker = _worker(queue, child)
    task = asyncio.create_task(worker.run(asyncio.Event(), shutdown_grace_seconds=5))
    await asyncio.sleep(0.1)
    assert _children() == CHILD_NAMES

    task.cancel()  # what Ctrl+C does on Windows
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _children() == set()  # nothing left running when the caller closes resources
    assert child.finished

    queue.closed = True  # the caller now closes Redis ...
    await asyncio.sleep(0.2)
    assert queue.reads_after_close == 0  # ... and no consumer touches it any more
    assert "Could not read from the work stream" not in caplog.text


async def test_setting_stop_still_shuts_down_gracefully() -> None:
    queue, child = FakeQueue(), Child()
    worker = _worker(queue, child)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, shutdown_grace_seconds=5))
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=5)  # returns normally
    assert _children() == set() and child.finished


async def test_a_second_cancel_during_the_grace_period_still_leaves_no_child(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Stubborn(Child):
        async def run(self, stop: asyncio.Event) -> None:
            try:
                await asyncio.sleep(3600)  # ignores ``stop``: only cancellation ends it
            finally:
                self.finished = True

    caplog.set_level(logging.INFO)
    queue, child = FakeQueue(), Stubborn()
    worker = _worker(queue, child)
    task = asyncio.create_task(worker.run(asyncio.Event(), shutdown_grace_seconds=60))
    await asyncio.sleep(0.1)
    task.cancel()  # first Ctrl+C: graceful, waits up to 60 s for the stubborn child
    await asyncio.sleep(0.1)
    assert not task.done()
    task.cancel()  # second Ctrl+C: stop waiting
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _children() == set() and child.finished


async def test_a_failed_child_task_is_logged_not_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Crashing(Child):
        async def run(self, stop: asyncio.Event) -> None:
            self.finished = True
            raise RuntimeError("secret detail that must not be logged")

    queue, child = FakeQueue(), Crashing()
    worker = _worker(queue, child)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, shutdown_grace_seconds=5))
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    failures = [r for r in caplog.records if r.getMessage() == "Worker task failed"]
    assert [(r.task, r.error_type) for r in failures] == [("priority", "RuntimeError")]  # type: ignore[attr-defined]
    assert "secret detail" not in caplog.text
