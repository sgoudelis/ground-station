"""SharedIQQueue between real processes, with real shared memory."""

import errno
import gc
import logging
import multiprocessing
import os
import queue
import signal
import threading
import time
import types
import weakref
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


def _rings_held(pid="self"):
    """The inodes of the rings a process has open or mapped."""
    held = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        path = f"/proc/{pid}/fd/{fd}"
        try:
            if os.readlink(path).startswith("/memfd:gsiq"):
                held.add(os.stat(path).st_ino)
        except FileNotFoundError:
            continue  # the descriptor listdir used
    with open(f"/proc/{pid}/maps") as maps:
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
        assert q._restore(first) is sharediqqueue._LOST
        assert q._restore(first) is sharediqqueue._LOST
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


def _start_then_wait(started, done):
    started.set()
    done.wait(10)


@linux_only
def test_a_forked_process_lets_go_of_the_rings_of_queues_it_never_uses():
    context = multiprocessing.get_context("fork")
    gc.collect()  # Earlier tests can leave a ring behind until their garbage is collected.
    before = _rings_held()
    # One SDR's queue: another process writes to it, and this one reads and writes.
    q = SharedIQQueue(maxsize=3)
    written = context.Event()
    writer = context.Process(target=_write, args=(q, 1, 1, written))
    writer.start()
    first = q.get(timeout=5)
    q.put(_message(2))
    rings = _rings_held() - before
    started, done = context.Event(), context.Event()
    # A process started for another SDR. It never touches the first one's queue.
    other = context.Process(target=_start_then_wait, args=(started, done))
    other.start()
    try:
        assert started.wait(5)
        inherited = _rings_held(other.pid)
    finally:
        done.set()
        written.set()
        other.join(10)
        writer.join(10)

    assert first["index"] == 1
    # This process holds the writer's ring and its own. The other holds neither, so
    # both are freed when the first SDR stops, while the other still runs.
    assert len(rings) == 2
    assert inherited == set()


@linux_only
@pytest.mark.parametrize("owner", ["writer", "reader"])
def test_a_fork_during_queue_finalization_leaves_no_inherited_memory(owner):
    context = multiprocessing.get_context("fork")
    q = SharedIQQueue(maxsize=3)
    writer_done = context.Event()
    writer = None
    if owner == "writer":
        q.put(_message(1))
        _raw_get(q)
        inode = q._ring.inode
    else:
        writer = context.Process(target=_write, args=(q, 1, 1, writer_done))
        writer.start()
        q.get(timeout=5)
        inode = next(iter(q._attached.values())).inode

    finalizing, finish_finalizing = threading.Event(), threading.Event()

    def pause_finalization():
        # A dead queue's weak reference no longer lets child cleanup find it,
        # although its attributes still hold the mappings until cleanup resumes.
        finalizing.set()
        finish_finalizing.wait(10)

    weakref.finalize(q, pause_finalization)
    reference = weakref.ref(q)
    pending = [q]
    del q
    collector = threading.Thread(target=pending.clear)
    started, done = context.Event(), context.Event()
    other = context.Process(target=_start_then_wait, args=(started, done))
    collector.start()
    try:
        assert finalizing.wait(5)
        assert reference() is None
        other.start()
        assert started.wait(5)
        assert inode not in _rings_held(other.pid)
    finally:
        finish_finalizing.set()
        collector.join(5)
        done.set()
        writer_done.set()
        for child in (other, writer):
            if child is not None and child.pid is not None:
                child.join(5)
                if child.is_alive():
                    child.kill()
                    child.join(5)

    assert not collector.is_alive()
    assert inode not in _rings_held()


def _finalize_after_descriptor_reuse(ring):
    assert ring.memory.closed
    replacement = os.memfd_create("replacement")
    try:
        os.dup2(replacement, ring.fd)
        expected = os.fstat(replacement).st_ino
        # Child cleanup already closed this ring. Its delayed finalizer must
        # leave the unrelated file now using its descriptor number alone.
        ring.release()
        assert os.fstat(ring.fd).st_ino == expected
    finally:
        os.close(replacement)
        if replacement != ring.fd:
            os.close(ring.fd)


@linux_only
def test_a_delayed_finalizer_does_not_close_a_reused_descriptor_in_the_child():
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    _raw_get(q)
    # Keep only the ring alive, so fork cleanup must use the resource registry.
    ring = q._ring
    del q
    child = multiprocessing.get_context("fork").Process(
        target=_finalize_after_descriptor_reuse, args=(ring,)
    )
    try:
        child.start()
        child.join(5)
        assert child.exitcode == 0
    finally:
        if child.pid is not None and child.is_alive():
            child.kill()
            child.join(5)
        ring.release()


@linux_only
def test_a_fork_while_another_thread_copies_samples_leaves_the_child_nothing():
    q = SharedIQQueue(maxsize=3)
    message = _message(0, 1 << 20)  # 8 MB, so that most of the time goes into copying.
    stop = threading.Event()

    def copy_in_and_out():
        while not stop.is_set():
            q.put(message)
            q.get(timeout=5)

    copier = threading.Thread(target=copy_in_and_out)
    copier.start()
    held = []
    try:
        for _ in range(30):
            pid = os.fork()
            if pid == 0:
                # A view the other thread held at the fork would keep a ring open.
                os._exit(1 if _rings_held() else 0)
            held.append(os.waitpid(pid, 0)[1])
    finally:
        stop.set()
        copier.join(10)

    assert held == [0] * 30


def test_none_is_a_message_like_any_other():
    q = SharedIQQueue(maxsize=3)
    q.put(None)

    assert q.get(timeout=5) is None
    assert q.lost_messages == 0


def _hold_the_first_writer(monkeypatch, q):
    """Start a thread that puts message 1 and stops just before it is queued."""
    queueing, go_on = threading.Event(), threading.Event()
    base_put = Queue.put
    timeouts = {}

    def put(self, obj, block=True, timeout=None):
        timeouts[obj["index"]] = timeout
        if obj["index"] == 1:
            queueing.set()
            go_on.wait(10)
        return base_put(self, obj, block, timeout)

    monkeypatch.setattr(Queue, "put", put)
    writer = threading.Thread(target=q.put, args=(_message(1),))
    writer.start()
    assert queueing.wait(5)
    return writer, go_on, timeouts


@linux_only
def test_a_second_writing_thread_waits_for_the_first(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    first, go_on, _ = _hold_the_first_writer(monkeypatch, q)
    second = threading.Thread(target=q.put, args=(_message(2),))
    second.start()
    second.join(0.3)  # As far as it gets while the first is still writing.
    go_on.set()
    first.join(5)
    second.join(5)
    received = [q.get(timeout=5) for _ in range(2)]

    assert [message["index"] for message in received] == [1, 2]
    for message in received:
        assert np.array_equal(message["samples"], _message(message["index"])["samples"])
    assert q.lost_messages == 0


def test_a_writer_that_cannot_wait_long_enough_gets_full(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    first, go_on, _ = _hold_the_first_writer(monkeypatch, q)
    outcome = []

    def put_with_a_negative_timeout():
        try:
            q.put(_message(2), timeout=-1)
        except queue.Full:
            outcome.append("full")

    impatient = threading.Thread(target=put_with_a_negative_timeout, daemon=True)
    second = _message(2)
    try:
        with pytest.raises(queue.Full):
            q.put(second, block=False)
        with pytest.raises(queue.Full):
            q.put(second, False, 5)  # A timeout means nothing without blocking.
        started = time.monotonic()
        with pytest.raises(queue.Full):
            q.put(second, timeout=0.2)
        waited = time.monotonic() - started
        impatient.start()
        impatient.join(2)
    finally:
        go_on.set()
        first.join(5)

    assert 0.2 <= waited < 2
    assert outcome == ["full"]
    assert q.get(timeout=5)["index"] == 1


def test_waiting_for_another_writer_uses_up_the_timeout(monkeypatch):
    q = SharedIQQueue(maxsize=3)
    first, go_on, timeouts = _hold_the_first_writer(monkeypatch, q)
    release = threading.Timer(0.3, go_on.set)
    release.start()
    q.put(_message(2), timeout=5)
    first.join(5)
    release.join(5)

    assert timeouts[1] is None
    assert 0 < timeouts[2] <= 4.75
    assert [q.get(timeout=5)["index"] for _ in range(2)] == [1, 2]


def test_a_full_queue_does_not_keep_later_writers_out():
    q = SharedIQQueue(maxsize=3)
    for index in range(3):
        q.put(_message(index), block=False)
    one_too_many = _message(3)
    with pytest.raises(queue.Full):
        q.put(one_too_many, block=False)
    first = q.get(timeout=5)
    q.put(_message(4), timeout=5)

    assert first["index"] == 0
    assert [q.get(timeout=5)["index"] for _ in range(3)] == [1, 2, 4]


@linux_only
def test_ring_memory_is_created_opened_copied_and_closed_only_while_no_fork_can_start(monkeypatch):
    seen = []

    def watch(name):
        original = getattr(sharediqqueue, name)

        def watched(*args):
            seen.append((name, sharediqqueue._views._is_owned()))
            return original(*args)

        monkeypatch.setattr(sharediqqueue, name, watched)

    for name in ("create_memory", "_open_ring", "_copy_out", "_close_ring"):
        watch(name)
    q = SharedIQQueue(maxsize=3)
    q.put(_message(1))
    q.get(timeout=5)
    # A bigger chunk gets a new ring. The old one is closed some puts later.
    for index in range(q._slot_count + 1):
        q.put(_message(index, 2 * COUNT))
        q.get(timeout=5)
    q.release_shared_memory()

    names = [name for name, _ in seen]
    assert names.count("create_memory") == 2 and names.count("_open_ring") == 2
    assert names.count("_close_ring") == 4 and "_copy_out" in names
    assert all(locked for _, locked in seen)
