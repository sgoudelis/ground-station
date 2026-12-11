"""SharedIQQueue between real processes, with real shared memory."""

import errno
import logging
import multiprocessing
import os
import queue
import signal
import subprocess
import sys
import textwrap
import time
import types
from multiprocessing import shared_memory
from multiprocessing.queues import Queue

import numpy as np
import pytest

from common import sharediqqueue
from common.sharediqqueue import MIN_SHARED_BYTES, SharedIQQueue

pytestmark = pytest.mark.unit

COUNT = MIN_SHARED_BYTES // 8 * 4  # big enough to pass through shared memory


@pytest.fixture(autouse=True)
def _queues_do_not_hold_up_exit(monkeypatch):
    # A failed test can leave a large message nobody will read. The test process
    # would then wait for it forever at exit instead of reporting the failure.
    # Child processes still flush their queues as usual.
    init = SharedIQQueue.__init__

    def init_and_cancel_join(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.cancel_join_thread()

    monkeypatch.setattr(SharedIQQueue, "__init__", init_and_cancel_join)


def _message(index, count=COUNT):
    samples = (np.arange(count, dtype=np.float32) + 1j * index).astype(np.complex64)
    return {"samples": samples, "index": index, "sample_rate": 2.4e6}


def _raw_get(q, timeout=5):
    """What came through the pipe, before the samples are put back."""
    return Queue.get(q, True, timeout)


def _ring_exists(name):
    try:
        shared_memory.SharedMemory(name=name).close()
    except FileNotFoundError:
        return False
    return True


def _write(q, first, count, done):
    for index in range(first, first + count):
        q.put(_message(index))
    done.wait(10)


def _write_dropping_when_full(q, count, written):
    # The way the SDR workers publish: skip a chunk rather than wait.
    for index in range(count):
        while q.full():
            time.sleep(0.0005)
        q.put_nowait(_message(index))
    written.set()


def _read(q, count, results):
    for _ in range(count):
        message = q.get(timeout=10)
        results.put(
            (
                message["index"],
                bool(np.array_equal(message["samples"], _message(message["index"])["samples"])),
            )
        )


def test_samples_reach_another_process_intact_without_going_through_the_pipe():
    q = SharedIQQueue(maxsize=3)
    results = multiprocessing.Queue()
    reader = multiprocessing.Process(target=_read, args=(q, 20, results))
    reader.start()
    for index in range(20):
        q.put(_message(index))
    received = [results.get(timeout=10) for _ in range(20)]
    reader.join(10)

    assert received == [(index, True) for index in range(20)]
    # The pipe carries a reference, not the samples.
    q.put(_message(99))
    raw = _raw_get(q)
    assert not isinstance(raw["samples"], np.ndarray)
    assert raw["index"] == 99 and raw["sample_rate"] == 2.4e6


@pytest.mark.parametrize(
    "message",
    [
        {"samples": np.ones(16, dtype=np.complex64), "index": 1},
        {"samples": np.ones(COUNT, dtype=np.complex128), "index": 2},
        {"samples": np.ones((2, COUNT), dtype=np.complex64), "index": 3},
        {"samples": [1, 2, 3], "index": 4},
        {"config": {"reset_averager": True}},
        "not a dict",
    ],
    ids=["small", "complex128", "two-dimensional", "list", "no-samples", "not-a-dict"],
)
def test_other_messages_are_pickled_as_before(message):
    q = SharedIQQueue(maxsize=3)
    q.put(message)
    raw = _raw_get(q)
    q.put(message)
    restored = q.get(timeout=5)

    for received in (raw, restored):
        if isinstance(message, dict) and isinstance(message.get("samples"), np.ndarray):
            assert np.array_equal(received["samples"], message["samples"])
            assert received["samples"].dtype == message["samples"].dtype
        else:
            assert received == message


def test_a_slow_reader_never_gets_samples_that_were_overwritten():
    q = SharedIQQueue(maxsize=3)
    written = multiprocessing.Event()
    writer = multiprocessing.Process(target=_write_dropping_when_full, args=(q, 60, written))
    writer.start()
    received = []
    while not (written.is_set() and q.empty()):
        try:
            message = q.get(timeout=0.2)
        except queue.Empty:
            continue
        time.sleep(0.003)  # slower than the writer
        received.append(message["index"])
        assert np.array_equal(message["samples"], _message(message["index"])["samples"])
    writer.join(10)

    assert received == list(range(60))
    assert q.lost_messages == 0


def test_a_message_whose_slot_was_reused_is_dropped():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    ring = q._ring
    # Something wrote over slot 0 after the message was queued.
    ring.next_slot = 0
    ring.write(_message(7)["samples"], sequence=12345)
    ring.next_slot = 1
    q.put(_message(2))

    # Without a timeout, get() goes on to the next message.
    assert q.get()["index"] == 2
    assert q.lost_messages == 1


def test_a_slot_overwritten_while_it_is_copied_is_dropped(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q.put(_message(2))
    ring = q._ring
    calls = []

    def copy_then_overwrite(source):
        result = source.copy()
        if not calls:
            # The writer reuses slot 0 while the first message is being copied.
            calls.append(1)
            ring.next_slot = 0
            ring.write(_message(7)["samples"], sequence=12345)
        return result

    monkeypatch.setattr(sharediqqueue, "_copy_out", copy_then_overwrite)
    message = q.get(timeout=5)

    assert message["index"] == 2
    assert q.lost_messages == 1


def test_get_gives_up_at_its_timeout_when_only_lost_messages_arrive():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q._ring.release()

    with pytest.raises(queue.Empty):
        q.get(timeout=0.2)
    assert q.lost_messages == 1


def test_a_bigger_chunk_gets_a_new_ring_and_the_old_one_is_removed_once_unreferenced():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    first = q._ring.name
    q.put(_message(2, count=COUNT * 2))
    second = q._ring.name

    assert second != first
    # Both are still readable in order.
    assert q.get(timeout=5)["index"] == 1
    first_attachment = q._attached[os.getpid()]
    message = q.get(timeout=5)
    assert message["index"] == 2 and message["samples"].size == COUNT * 2
    assert _ring_exists(first)
    # The reader keeps only the writer's newest ring open.
    assert [memory.name for memory in q._attached.values()] == [second]
    assert first_attachment.buf is None

    # Once every slot has been written since its last message, nothing can refer
    # to the old ring. Message 2 was the first of those writes.
    for index in range(3, 3 + q._slot_count - 2):
        q.put(_message(index, count=COUNT * 2))
        q.get(timeout=5)
    assert _ring_exists(first)
    q.put(_message(0, count=COUNT * 2))
    q.get(timeout=5)
    assert not _ring_exists(first)
    assert _ring_exists(second)


def test_rings_are_removed_when_the_writer_exits():
    q = SharedIQQueue(maxsize=3)
    done = multiprocessing.Event()
    writer = multiprocessing.Process(target=_write, args=(q, 0, 1, done))
    writer.start()
    name = _raw_get(q)["samples"].name
    assert _ring_exists(name)
    done.set()
    writer.join(10)

    assert writer.exitcode == 0
    assert not _ring_exists(name)


def _write_growing_and_wait(q, done):
    q.put(_message(0))
    q.put(_message(1, count=COUNT * 2))
    # Enough puts for the first ring to be removed.
    for index in range(2, 2 + q._slot_count):
        while q.full():
            time.sleep(0.001)
        q.put(_message(index, count=COUNT * 2))
    done.wait(10)


def test_rings_left_by_a_killed_writer_are_released(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    other = SharedIQQueue(maxsize=3)
    other.put(_message(1))
    done = multiprocessing.Event()
    writer = multiprocessing.Process(target=_write_growing_and_wait, args=(q, done))
    writer.start()
    first = _raw_get(q)["samples"].name
    names = [_raw_get(q)["samples"].name for _ in range(1 + q._slot_count)]
    name = names[-1]
    assert set(names) == {name} and name != first
    os.kill(writer.pid, signal.SIGKILL)
    writer.join(10)
    # The writer removed its first ring itself.
    assert not _ring_exists(first)
    assert _ring_exists(name)
    unregistered = []
    unregister = sharediqqueue.resource_tracker.unregister
    monkeypatch.setattr(
        sharediqqueue.resource_tracker,
        "unregister",
        lambda n, kind: (unregistered.append(n), unregister(n, kind)),
    )

    q.release_shared_memory()

    assert not _ring_exists(name)
    # The tracker would otherwise report it as leaked when the application exits.
    assert unregistered == [f"/{name}"]
    # Another queue's ring is not touched.
    assert other.get(timeout=5)["index"] == 1


def test_rings_work_where_shared_memory_cannot_be_reserved_up_front(monkeypatch):
    monkeypatch.setattr(sharediqqueue, "reserve_memory", None)
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))

    assert not isinstance(_raw_get(q)["samples"], np.ndarray)
    q.put(_message(2))
    assert np.array_equal(q.get(timeout=5)["samples"], _message(2)["samples"])


def test_a_slot_reads_as_being_written_while_its_samples_change(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    ring = q._ring
    seen = []
    views = {}

    class Probe:
        def __init__(self, target):
            self.target = target

        def __setitem__(self, key, value):
            seen.append(int(views["sequences"][ring.next_slot]))
            self.target[key] = value

    def ndarray(shape, dtype, buffer, offset=0):
        array = np.ndarray(shape, dtype=dtype, buffer=buffer, offset=offset)
        if dtype == np.uint64:
            views["sequences"] = array
            return array
        return Probe(array)

    # Slot 0 holds the first message, so its sequence is 1 until it is written again.
    ring.next_slot = 0
    monkeypatch.setattr(
        sharediqqueue, "np", types.SimpleNamespace(uint64=np.uint64, ndarray=ndarray)
    )
    ring.write(_message(2)["samples"], sequence=5)
    monkeypatch.undo()

    # A reader that copied during the write sees a sequence no message has.
    assert seen == [0]
    assert int(np.ndarray((ring.slots,), dtype=np.uint64, buffer=ring.memory.buf)[0]) == 5


def test_releasing_closes_attachments_and_removes_own_rings():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q.put(_message(2))
    name = q._ring.name
    q.get(timeout=5)
    attachment = q._attached[os.getpid()]
    message = q.get(timeout=5)
    # Reads from the same ring reuse one attachment.
    assert q._attached == {os.getpid(): attachment}
    assert attachment.name == name
    # The reader got its own copy, not a view of a slot that will be reused.
    assert message["samples"].flags.owndata

    q.release_shared_memory()

    assert q._attached == {}
    assert not _ring_exists(name)


@pytest.mark.skipif(sys.platform == "darwin", reason="fork is unsafe on macOS")
def test_a_forked_writer_gets_its_own_ring():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    parent_ring = q._ring.name
    done = multiprocessing.Event()
    child = multiprocessing.get_context("fork").Process(target=_write, args=(q, 2, 1, done))
    child.start()
    received = [q.get(timeout=5) for _ in range(2)]
    rings = {memory.name for memory in q._attached.values()}
    done.set()
    child.join(10)

    assert sorted(message["index"] for message in received) == [1, 2]
    assert all(
        np.array_equal(message["samples"], _message(message["index"])["samples"])
        for message in received
    )
    # The reader keeps a ring open for each writer.
    assert len(rings) == 2 and parent_ring in rings
    child_ring = (rings - {parent_ring}).pop()
    assert q._rings_made.value == 2
    # The child removed only its own ring when it exited.
    assert not _ring_exists(child_ring)
    assert _ring_exists(parent_ring)
    q.put(_message(3))
    assert np.array_equal(q.get(timeout=5)["samples"], _message(3)["samples"])


def test_samples_are_pickled_when_shared_memory_cannot_be_reserved(monkeypatch, caplog):
    def no_space(_fd, _offset, _length):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(sharediqqueue, "reserve_memory", no_space)
    created = []
    real_ring = sharediqqueue._Ring

    class RecordingRing(real_ring):
        def __init__(self, name, slots, capacity):
            created.append(name)
            super().__init__(name, slots, capacity)

    monkeypatch.setattr(sharediqqueue, "_Ring", RecordingRing)
    q = SharedIQQueue(maxsize=3)

    with caplog.at_level(logging.WARNING, logger="sharediqqueue"):
        for index in range(3):
            q.put(_message(index))
            raw = _raw_get(q)
            assert isinstance(raw["samples"], np.ndarray)
            assert np.array_equal(raw["samples"], _message(index)["samples"])

    assert len(created) == 1 and not _ring_exists(created[0])
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "--shm-size" in caplog.records[0].getMessage()


def test_the_queue_can_be_handed_to_a_spawned_process():
    context = multiprocessing.get_context("spawn")
    q = SharedIQQueue(maxsize=3, ctx=context)
    results = context.Queue()
    reader = context.Process(target=_read, args=(q, 5, results))
    reader.start()
    for index in range(5):
        q.put(_message(index), timeout=10)
    received = [results.get(timeout=30) for _ in range(5)]
    reader.join(30)

    assert received == [(index, True) for index in range(5)]


def test_a_queue_without_a_size_limit_is_refused():
    with pytest.raises(ValueError):
        SharedIQQueue(maxsize=0)


_SHARED_TRACKER_SCRIPT = textwrap.dedent(
    """
    import multiprocessing, sys, time
    import numpy as np
    from common.sharediqqueue import SharedIQQueue

    def read_one(q):
        q.get(timeout=10)

    def write(q, done):
        for _ in range(2):
            q.put({"samples": np.ones(65536, dtype=np.complex64)})
        done.wait(20)

    if __name__ == "__main__":
        multiprocessing.set_start_method("fork")
        # The queue is created in a process that has never used shared memory,
        # and the reader starts before the writer creates its ring.
        q = SharedIQQueue(maxsize=3)
        done = multiprocessing.Event()
        reader = multiprocessing.Process(target=read_one, args=(q,))
        reader.start()
        writer = multiprocessing.Process(target=write, args=(q, done))
        writer.start()
        reader.join(20)
        # The reader has exited. The writer's ring must still be there.
        from multiprocessing.queues import Queue
        name = Queue.get(q, True, 10)["samples"].name
        from multiprocessing import shared_memory
        try:
            shared_memory.SharedMemory(name=name).close()
            print("RING KEPT")
        except FileNotFoundError:
            print("RING REMOVED")
        done.set()
        writer.join(20)
    """
)


@pytest.mark.skipif(os.name != "posix" or sys.platform == "darwin", reason="fork start method")
def test_a_reader_that_exits_does_not_remove_the_writers_ring(tmp_path):
    script = tmp_path / "shared_tracker.py"
    script.write_text(_SHARED_TRACKER_SCRIPT)
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=backend,
        env={**os.environ, "PYTHONPATH": backend},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert "RING KEPT" in result.stdout, result.stdout + result.stderr
    assert "leaked shared_memory" not in result.stderr
