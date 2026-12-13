"""A multiprocessing queue that passes IQ sample arrays through shared memory.

A multiprocessing.Queue pickles every message and writes it through a pipe, and the
reader copies it back out. For chunks of IQ samples that costs more CPU than reading
them from the SDR. This queue copies the samples of each message into a slot of a
shared-memory ring instead, and sends only a reference to the slot through the pipe.
The reader copies the samples out of the slot and gets the message as it was sent.

Each writing process has its own ring, created on its first large message. A ring is
an anonymous memory file (memfd), which a reader opens through the writer's entry in
/proc. It takes no room in /dev/shm, and the kernel frees it once no process holds it,
even when its writer is killed. A slot is reused only after every message that can
still refer to it has been read, which the queue's size limit guarantees. A message
whose slot was overwritten anyway is dropped and counted, so a reader never gets
samples that do not belong to it.

A process writes to a queue from one thread at a time: a second thread waits for the
first, within the time its put() allows. A forked process starts by closing the rings
and views it inherited, so that it does not keep the memory of queues it never uses.

Without memfd and /proc, which only Linux has, messages are pickled as usual.
"""

import errno
import logging
import mmap
import multiprocessing
import os
import threading
import time
import weakref
from multiprocessing.queues import Queue
from queue import Full
from typing import Any, Callable, Dict, List, Optional

import numpy as np

logger = logging.getLogger("sharediqqueue")

# Smaller arrays cost less to pickle than to pass through a slot.
MIN_SHARED_BYTES = 64 * 1024
# Slots that can be in use besides the queued messages: one being written, and one
# being copied out by each of up to two readers (the consumer and a queue flush).
EXTRA_SLOTS = 3
# Sequence numbers sit in front of the slots. Sample data starts at this alignment.
DATA_ALIGNMENT = 64
# What a ring shows as in /proc.
RING_NAME = "gsiq"
# Creates a ring's memory file, closed on exec. None where rings are not available.
create_memory: Optional[Callable[[str], int]] = (
    getattr(os, "memfd_create", None) if os.path.isdir("/proc/self/fd") else None
)
# What reading gives for a message whose samples are gone. None is a message.
_LOST = object()
# Held while ring memory is created, opened, viewed or closed, and across a fork. A
# forked process then never inherits a ring that no queue refers to yet, or a view
# that another thread held, which would stay in the child for good.
# Finalizers also take this lock, including releases inside an existing operation.
_views = threading.RLock()
# The queues of this process.
_queues: "weakref.WeakSet[SharedIQQueue]" = weakref.WeakSet()
# Keep resources discoverable after their owner becomes unreachable and before its
# finalizer runs. Values are a writer's descriptor, or None for a reader's mapping.
# This registry holds no queue, ring or attachment alive.
_mappings: Dict[mmap.mmap, Optional[int]] = {}


class _SlotRef:
    """Stands in for the samples while the message is in the pipe."""

    __slots__ = ("writer", "fd", "inode", "slot", "sequence", "count", "offset")

    def __init__(
        self, writer: int, fd: int, inode: int, slot: int, sequence: int, count: int, offset: int
    ):
        self.writer = writer
        self.fd = fd
        self.inode = inode
        self.slot = slot
        self.sequence = sequence
        self.count = count
        self.offset = offset

    def __getstate__(self):
        return (self.writer, self.fd, self.inode, self.slot, self.sequence, self.count, self.offset)

    def __setstate__(self, state):
        (
            self.writer,
            self.fd,
            self.inode,
            self.slot,
            self.sequence,
            self.count,
            self.offset,
        ) = state


def _close_ring(memory: mmap.mmap, fd: Optional[int]) -> None:
    with _views:
        # Child cleanup may have closed a resource before its finalizer resumes.
        # Never close its descriptor twice: the number may already be reused.
        if memory not in _mappings:
            return
        memory.close()
        if fd is not None:
            os.close(fd)
        del _mappings[memory]


class _Ring:
    """One writer's shared memory: a sequence number for each slot, then the slots."""

    def __init__(self, create: Callable[[str], int], slots: int, capacity: int):
        self.data_offset = -(-slots * 8 // DATA_ALIGNMENT) * DATA_ALIGNMENT
        self.capacity = capacity
        self.slots = slots
        size = self.data_offset + slots * capacity
        fd = create(RING_NAME)
        try:
            os.ftruncate(fd, size)
            self.memory = mmap.mmap(fd, size)
        except OSError:
            os.close(fd)
            raise
        self.fd = fd
        self.inode = os.fstat(fd).st_ino
        _mappings[self.memory] = fd
        # Closes the ring when it is released, or when nothing refers to it any more,
        # as with the rings a forked process inherits.
        self.release = weakref.finalize(self, _close_ring, self.memory, fd)
        self.next_slot = 0
        # Puts left before a retired ring can no longer be referred to.
        self.puts_until_free = 0

    def write(self, samples: np.ndarray, sequence: int) -> _SlotRef:
        slot = self.next_slot
        offset = self.data_offset + slot * self.capacity
        sequences = np.ndarray((self.slots,), dtype=np.uint64, buffer=self.memory)
        target = np.ndarray(samples.shape, dtype=samples.dtype, buffer=self.memory, offset=offset)
        # Zero marks the slot as being written while the samples change.
        sequences[slot] = 0
        target[...] = samples
        sequences[slot] = sequence
        return _SlotRef(os.getpid(), self.fd, self.inode, slot, sequence, samples.size, offset)


class _Attachment:
    """A reader's view of a writer's ring."""

    def __init__(self, inode: int, memory: mmap.mmap):
        self.inode = inode
        self.memory = memory
        _mappings[memory] = None
        # The registry keeps the mapping alive, but not this attachment. Its
        # finalizer releases the mapping under the fork lock when a queue dies.
        self.release = weakref.finalize(self, _close_ring, memory, None)


def _open_ring(ref: _SlotRef) -> mmap.mmap:
    fd = os.open(f"/proc/{ref.writer}/fd/{ref.fd}", os.O_RDONLY)
    try:
        status = os.fstat(fd)
        if status.st_ino != ref.inode:
            # The writer has closed the ring and reused the descriptor number.
            raise FileNotFoundError(errno.ENOENT, "The ring has been closed")
        return mmap.mmap(fd, status.st_size, access=mmap.ACCESS_READ)
    finally:
        os.close(fd)


def _copy_out(source: np.ndarray) -> np.ndarray:
    return source.copy()


def _error_name(error: OSError) -> str:
    return errno.errorcode.get(error.errno or 0, str(error))


class SharedIQQueue(Queue):
    """A drop-in multiprocessing queue for messages that carry a "samples" array.

    Messages whose "samples" is a one-dimensional complex64 array of at least
    MIN_SHARED_BYTES pass through shared memory. Everything else, and every message
    once shared memory cannot be used, is pickled as usual.
    """

    def __init__(self, maxsize: int, ctx: Optional[Any] = None):
        if maxsize <= 0:
            raise ValueError("SharedIQQueue needs a size limit to know when a slot is free")
        context = ctx or multiprocessing.get_context()
        super().__init__(maxsize=maxsize, ctx=context)
        self._slot_count = maxsize + EXTRA_SLOTS
        # Set by a reader that may not open a writer's ring. Writers then pickle.
        self._refused = context.Value("b", 0, lock=False)
        self._reset_local()

    def __getstate__(self):
        return (super().__getstate__(), self._slot_count, self._refused)

    def __setstate__(self, state):
        base, self._slot_count, self._refused = state
        # typeshed omits Queue's pickling methods.
        super().__setstate__(base)  # type: ignore[misc]
        self._reset_local()

    def _reset_local(self) -> None:
        """State that belongs to one process and is not inherited by another."""
        _queues.add(self)
        self._pid = os.getpid()
        # Held by the thread that is writing. A slot and its sequence number belong
        # to one message from when it is written until it is queued.
        self._writing = threading.Lock()
        self._ring: Optional[_Ring] = None
        self._retired: List[_Ring] = []
        self._sequence = 0
        self._sharing = True
        # The ring each writer is using, by its process id.
        self._attached: Dict[int, _Attachment] = {}
        # Messages a reader dropped because their slot had been overwritten.
        self.lost_messages = 0

    def _local(self) -> None:
        if self._pid != os.getpid():
            self._reset_local()

    # ------------------------------------------------------------------ writing

    def put(self, obj, block=True, timeout=None):
        self._local()
        deadline = None if timeout is None else time.monotonic() + timeout
        wait = -1 if timeout is None or not block else max(timeout, 0)
        if not self._writing.acquire(block, wait):
            raise Full
        try:
            if deadline is not None:
                timeout = deadline - time.monotonic()
            with _views:
                ref = self._share(obj)
            if ref is None:
                return super().put(obj, block, timeout)
            message = dict(obj)
            message["samples"] = ref
            super().put(message, block, timeout)
            # Only a message that was queued uses up its slot.
            ring = self._ring
            assert ring is not None
            ring.next_slot = (ring.next_slot + 1) % ring.slots
            self._sequence += 1
            with _views:
                self._age_retired()
        finally:
            self._writing.release()

    def _share(self, obj) -> Optional[_SlotRef]:
        create = create_memory
        if create is None or not self._sharing or not isinstance(obj, dict):
            return None
        samples = obj.get("samples")
        if not (
            isinstance(samples, np.ndarray)
            and samples.dtype == np.complex64
            and samples.ndim == 1
            and samples.nbytes >= MIN_SHARED_BYTES
        ):
            return None
        if self._refused.value:
            self._stop_sharing()
            return None
        ring = self._ring_for(create, samples.nbytes)
        if ring is None:
            return None
        return ring.write(samples, self._sequence + 1)

    def _ring_for(self, create: Callable[[str], int], nbytes: int) -> Optional[_Ring]:
        ring = self._ring
        if ring is not None and nbytes <= ring.capacity:
            return ring
        try:
            new_ring = _Ring(create, self._slot_count, nbytes)
        except OSError as error:
            logger.warning(
                "Shared memory for IQ samples is not available (%s). Samples are "
                "pickled instead, which costs more CPU.",
                _error_name(error),
            )
            self._stop_sharing()
            return None
        if ring is not None:
            # Messages still queued may refer to the old ring, so it stays until
            # every one of them has been read.
            ring.puts_until_free = self._slot_count
            self._retired.append(ring)
        self._ring = new_ring
        return new_ring

    def _age_retired(self) -> None:
        for ring in self._retired:
            ring.puts_until_free -= 1
        for ring in [ring for ring in self._retired if ring.puts_until_free <= 0]:
            self._retired.remove(ring)
            ring.release()

    def _stop_sharing(self) -> None:
        self._sharing = False
        self._release_rings()

    def _release_rings(self) -> None:
        if self._ring is not None:
            self._ring.release()
            self._ring = None
        while self._retired:
            self._retired.pop().release()

    # ------------------------------------------------------------------ reading

    def get(self, block=True, timeout=None):
        self._local()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            obj = super().get(block, timeout)
            with _views:
                restored = self._restore(obj)
            if restored is not _LOST:
                return restored
            self.lost_messages += 1
            if deadline is not None:
                timeout = max(deadline - time.monotonic(), 0)

    def _restore(self, obj):
        if not isinstance(obj, dict) or not isinstance(obj.get("samples"), _SlotRef):
            return obj
        ref = obj["samples"]
        memory = self._attach(ref)
        if memory is None:
            return _LOST
        sequences = np.ndarray((ref.slot + 1,), dtype=np.uint64, buffer=memory)
        source = np.ndarray((ref.count,), dtype=np.complex64, buffer=memory, offset=ref.offset)
        samples = _copy_out(source)
        if sequences[ref.slot] != ref.sequence:
            # The writer has reused the slot, before or while the samples were copied.
            return _LOST
        message = dict(obj)
        message["samples"] = samples
        return message

    def _attach(self, ref: _SlotRef) -> Optional[mmap.mmap]:
        current = self._attached.get(ref.writer)
        if current is not None and current.inode == ref.inode:
            return current.memory
        try:
            memory = _open_ring(ref)
        except PermissionError as error:
            self._refuse(error)
            return None
        except OSError:
            # The writer has closed it: every slot in it is out of date.
            return None
        if current is not None:
            # The writer has moved on to a new ring and sends nothing from the old one.
            current.release()
        self._attached[ref.writer] = _Attachment(ref.inode, memory)
        return memory

    def _refuse(self, error: OSError) -> None:
        if not self._refused.value:
            logger.warning(
                "A process reading IQ samples may not open the shared memory of the "
                "process sending them (%s). Samples are pickled from now on, which "
                "costs more CPU.",
                _error_name(error),
            )
            self._refused.value = 1

    # ------------------------------------------------------------------ cleanup

    def release_shared_memory(self) -> None:
        """Close this process's rings and its views of other processes' rings.

        The kernel frees a ring once no process holds it. Call this when the queue
        is no longer used, so that this process is not the one still holding it.
        """
        with _views:
            for attachment in self._attached.values():
                attachment.release()
            self._attached.clear()
            self._release_rings()


def _release_inherited() -> None:
    """Close what a forked process inherited from its parent.

    The child holds a copy of every ring and view its parent held. It would keep
    their memory from being freed for as long as it runs, whether or not it ever
    uses the queues they belong to.
    """
    _views.release()
    for shared_queue in _queues:
        shared_queue.release_shared_memory()
    # A queue can disappear from the weak set while another thread finalizes it.
    # Its resources remain registered until closed, even if that thread vanished
    # at the fork. Release these orphaned mappings and descriptors as well.
    for memory, fd in list(_mappings.items()):
        _close_ring(memory, fd)


os.register_at_fork(
    before=_views.acquire, after_in_parent=_views.release, after_in_child=_release_inherited
)
