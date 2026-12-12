"""SharedIQQueue between real processes, with real shared memory."""

import errno
import gc
import logging
import multiprocessing
import os
import queue
import signal
import time
import types
from multiprocessing.queues import Queue

import numpy as np
import pytest

from common import sharediqqueue
from common.sharediqqueue import MIN_SHARED_BYTES, SharedIQQueue

pytestmark = pytest.mark.unit

COUNT = MIN_SHARED_BYTES // 8 * 4  # big enough to pass through shared memory

linux_only = pytest.mark.skipif(
    sharediqqueue.create_memory is None, reason="rings need memfd and /proc"
)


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


def _rings_held():
    """The inodes of the rings this process has open or mapped."""
    held = set()
    for fd in os.listdir("/proc/self/fd"):
        path = f"/proc/self/fd/{fd}"
        try:
            if os.readlink(path).startswith("/memfd:gsiq"):
                held.add(os.stat(path).st_ino)
        except FileNotFoundError:
            continue  # the descriptor listdir used
    with open("/proc/self/maps") as maps:
        for line in maps:
            fields = line.split()
            if len(fields) > 5 and fields[5].startswith("/memfd:gsiq"):
                held.add(int(fields[4]))
    return held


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


@linux_only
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


@linux_only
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


@linux_only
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


@linux_only
def test_get_gives_up_at_its_timeout_when_only_lost_messages_arrive():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q._ring.release()

    with pytest.raises(queue.Empty):
        q.get(timeout=0.2)
    assert q.lost_messages == 1


@linux_only
def test_a_reference_to_a_closed_ring_is_dropped_even_if_its_number_is_reused():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    ring = q._ring
    # Another memory file takes the closed ring's descriptor number, with a slot that
    # looks like the queued message's.
    impostor = sharediqqueue._Ring(os.memfd_create, ring.slots, ring.capacity)
    impostor.write(_message(7)["samples"], sequence=1)
    ring.release()
    os.dup2(impostor.fd, ring.fd)
    try:
        with pytest.raises(queue.Empty):
            q.get(timeout=0.2)
        assert q.lost_messages == 1
    finally:
        os.close(ring.fd)
        impostor.release()


@linux_only
def test_a_bigger_chunk_gets_a_new_ring_and_the_old_one_is_closed_once_unreferenced():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    # Held here, so only an explicit release can close it.
    first_ring = q._ring
    first = first_ring.inode
    q.put(_message(2, count=COUNT * 2))
    second = q._ring.inode

    assert second != first
    # Both are still readable in order.
    assert q.get(timeout=5)["index"] == 1
    first_attachment = q._attached[os.getpid()]
    message = q.get(timeout=5)
    assert message["index"] == 2 and message["samples"].size == COUNT * 2
    # The reader keeps only the writer's newest ring open.
    assert [attachment.inode for attachment in q._attached.values()] == [second]
    assert first_attachment.memory.closed
    # The writer still has the old one.
    assert first in _rings_held()

    # Once every slot has been written since its last message, nothing can refer
    # to the old ring. Message 2 was the first of those writes.
    for index in range(3, 3 + q._slot_count - 2):
        q.put(_message(index, count=COUNT * 2))
        q.get(timeout=5)
    assert first in _rings_held()
    q.put(_message(0, count=COUNT * 2))
    q.get(timeout=5)
    assert first not in _rings_held()
    assert second in _rings_held()


def _write_growing_and_wait(q, done):
    q.put(_message(0))
    q.put(_message(1, count=COUNT * 2))
    for index in range(2, 2 + q._slot_count):
        while q.full():
            time.sleep(0.001)
        q.put(_message(index, count=COUNT * 2))
    done.wait(10)


@linux_only
def test_a_killed_writers_ring_lasts_until_the_reader_lets_go():
    q = SharedIQQueue(maxsize=3)
    other = SharedIQQueue(maxsize=3)
    other.put(_message(1))
    other_ring = other._ring.inode
    done = multiprocessing.Event()
    writer = multiprocessing.Process(target=_write_growing_and_wait, args=(q, done))
    writer.start()
    received = [q.get(timeout=10)["index"] for _ in range(2 + q._slot_count)]
    rings = {attachment.inode for attachment in q._attached.values()}
    os.kill(writer.pid, signal.SIGKILL)
    writer.join(10)

    assert received == list(range(2 + q._slot_count))
    # The reader holds the writer's newest ring, which outlives the writer.
    assert len(rings) == 1 and rings <= _rings_held()

    q.release_shared_memory()

    assert not rings & _rings_held()
    # Another queue's ring is not touched.
    assert other_ring in _rings_held()
    assert other.get(timeout=5)["index"] == 1


@linux_only
def test_releasing_closes_attachments_and_own_rings():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q.put(_message(2))
    # Held here, so only an explicit release can close them.
    rings = [q._ring]
    first = rings[0].inode
    q.get(timeout=5)
    attachment = q._attached[os.getpid()]
    message = q.get(timeout=5)
    # Reads from the same ring reuse one attachment.
    assert q._attached == {os.getpid(): attachment}
    assert attachment.inode == first
    # The reader got its own copy, not a view of a slot that will be reused.
    assert message["samples"].flags.owndata
    # A bigger chunk retires the first ring while a message may still refer to it.
    q.put(_message(3, count=COUNT * 2))
    rings.append(q._ring)
    second = rings[1].inode
    assert {first, second} <= _rings_held()

    q.release_shared_memory()

    assert q._attached == {} and q._ring is None and q._retired == []
    assert not {first, second} & _rings_held()


@linux_only
def test_a_queue_dropped_without_releasing_lets_go_of_its_rings():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    ring = q._ring.inode
    q.get(timeout=5)
    assert ring in _rings_held()

    del q
    gc.collect()

    assert ring not in _rings_held()


def _write_and_report(q, index, held, done):
    q.put(_message(index))
    held.put(_rings_held())
    done.wait(10)


@linux_only
def test_a_forked_writer_gets_its_own_ring_and_lets_go_of_the_parents():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    parent_ring = q._ring.inode
    done = multiprocessing.Event()
    held = multiprocessing.Queue()
    child = multiprocessing.get_context("fork").Process(
        target=_write_and_report, args=(q, 2, held, done)
    )
    child.start()
    received = [q.get(timeout=5) for _ in range(2)]
    child_held = held.get(timeout=5)
    rings = {attachment.inode for attachment in q._attached.values()}
    done.set()
    child.join(10)

    assert sorted(message["index"] for message in received) == [1, 2]
    assert all(
        np.array_equal(message["samples"], _message(message["index"])["samples"])
        for message in received
    )
    # The reader has a ring open for each writer.
    assert len(rings) == 2 and parent_ring in rings
    child_ring = (rings - {parent_ring}).pop()
    # The child closed the ring it inherited and kept its own.
    assert child_ring in child_held and parent_ring not in child_held
    q.put(_message(3))
    assert np.array_equal(q.get(timeout=5)["samples"], _message(3)["samples"])


def test_samples_are_pickled_when_a_ring_cannot_be_created(monkeypatch, caplog):
    attempts = []

    def no_files(name):
        attempts.append(name)
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(sharediqqueue, "create_memory", no_files)
    q = SharedIQQueue(maxsize=3)

    with caplog.at_level(logging.WARNING, logger="sharediqqueue"):
        for index in range(3):
            q.put(_message(index))
            raw = _raw_get(q)
            assert isinstance(raw["samples"], np.ndarray)
            assert np.array_equal(raw["samples"], _message(index)["samples"])

    # It tries once, and says so once.
    assert attempts == ["gsiq"]
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "EMFILE" in caplog.records[0].getMessage()


@linux_only
def test_a_ring_that_cannot_be_sized_is_closed(monkeypatch, caplog):
    created = []

    def create(name):
        fd = os.memfd_create(name)
        created.append(os.fstat(fd).st_ino)
        return fd

    def no_memory(_fd, _length):
        raise OSError(errno.ENOMEM, "Cannot allocate memory")

    monkeypatch.setattr(sharediqqueue, "create_memory", create)
    q = SharedIQQueue(maxsize=3)
    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger="sharediqqueue"):
        patch.setattr(sharediqqueue.os, "ftruncate", no_memory)
        q.put(_message(1))

    assert isinstance(_raw_get(q)["samples"], np.ndarray)
    assert len(created) == 1 and created[0] not in _rings_held()
    assert "ENOMEM" in caplog.records[0].getMessage()


def test_without_memfd_samples_are_pickled_quietly(monkeypatch, caplog):
    monkeypatch.setattr(sharediqqueue, "create_memory", None)
    q = SharedIQQueue(maxsize=3)

    with caplog.at_level(logging.DEBUG, logger="sharediqqueue"):
        q.put(_message(1))
        raw = _raw_get(q)

    assert isinstance(raw["samples"], np.ndarray)
    assert np.array_equal(raw["samples"], _message(1)["samples"])
    assert q._ring is None
    assert caplog.records == []


def _refused(_ref):
    raise PermissionError(errno.EACCES, "Permission denied")


def _write_before_and_after(q, between):
    q.put(_message(1))
    between.wait(10)
    q.put(_message(2))


@linux_only
def test_when_a_reader_may_not_open_a_ring_the_writers_pickle_instead(monkeypatch, caplog):
    monkeypatch.setattr(sharediqqueue, "_open_ring", _refused)
    q = SharedIQQueue(maxsize=3)
    between = multiprocessing.Event()
    writer = multiprocessing.Process(target=_write_before_and_after, args=(q, between))
    writer.start()
    first = _raw_get(q)
    with caplog.at_level(logging.WARNING, logger="sharediqqueue"):
        # Each read of a message it may not open drops it.
        assert q._restore(first) is None
        assert q._restore(first) is None
    between.set()
    second = _raw_get(q)
    writer.join(10)

    assert isinstance(second["samples"], np.ndarray)
    assert np.array_equal(second["samples"], _message(2)["samples"])
    # Said once, not for every message.
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "EACCES" in caplog.records[0].getMessage()


@linux_only
def test_a_writer_closes_its_rings_once_a_reader_is_refused(monkeypatch):
    monkeypatch.setattr(sharediqqueue, "_open_ring", _refused)
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    ring = q._ring.inode
    with pytest.raises(queue.Empty):
        q.get(timeout=0.2)

    q.put(_message(2))

    assert isinstance(_raw_get(q)["samples"], np.ndarray)
    assert q._ring is None and ring not in _rings_held()


@linux_only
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
    assert int(np.ndarray((ring.slots,), dtype=np.uint64, buffer=ring.memory)[0]) == 5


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
