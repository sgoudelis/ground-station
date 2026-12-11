"""A multiprocessing queue that passes IQ sample arrays through shared memory.

A multiprocessing.Queue pickles every message and writes it through a pipe, and the
reader copies it back out. For chunks of IQ samples that costs more CPU than reading
them from the SDR. This queue copies the samples of each message into a slot of a
shared-memory ring instead, and sends only a reference to the slot through the pipe.
The reader copies the samples out of the slot and gets the message as it was sent.

Each writing process has its own ring, created on its first large message. A slot is
reused only after every message that can still refer to it has been read, which the
queue's size limit guarantees. A message whose slot was overwritten anyway is dropped
and counted, so a reader never gets samples that do not belong to it.
"""

import errno
import logging
import multiprocessing
import os
import secrets
import time
from multiprocessing import resource_tracker, shared_memory, util
from multiprocessing.queues import Queue
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger("sharediqqueue")

# Smaller arrays cost less to pickle than to pass through a slot.
MIN_SHARED_BYTES = 64 * 1024
# Slots that can be in use besides the queued messages: one being written, and one
# being copied out by each of up to two readers (the consumer and a queue flush).
EXTRA_SLOTS = 3
# Sequence numbers sit in front of the slots. Sample data starts at this alignment.
DATA_ALIGNMENT = 64
NAME_PREFIX = "gsiq"
# Shared memory is reserved up front where the platform allows it: writing past a
# full /dev/shm would otherwise kill the process instead of raising an error.
reserve_memory = getattr(os, "posix_fallocate", None)


class _SlotRef:
    """Stands in for the samples while the message is in the pipe."""

    __slots__ = ("name", "writer", "slot", "sequence", "count", "offset")

    def __init__(self, name: str, writer: int, slot: int, sequence: int, count: int, offset: int):
        self.name = name
        self.writer = writer
        self.slot = slot
        self.sequence = sequence
        self.count = count
        self.offset = offset

    def __getstate__(self):
        return (self.name, self.writer, self.slot, self.sequence, self.count, self.offset)

    def __setstate__(self, state):
        self.name, self.writer, self.slot, self.sequence, self.count, self.offset = state


class _Ring:
    """One writer's shared memory: a sequence number for each slot, then the slots."""

    def __init__(self, name: str, slots: int, capacity: int):
        self.data_offset = -(-slots * 8 // DATA_ALIGNMENT) * DATA_ALIGNMENT
        self.capacity = capacity
        self.slots = slots
        size = self.data_offset + slots * capacity
        self.memory = shared_memory.SharedMemory(name=name, create=True, size=size)
        try:
            if reserve_memory is not None:
                reserve_memory(getattr(self.memory, "_fd"), 0, size)
        except OSError:
            self.release()
            raise
        self.next_slot = 0
        # Puts left before a retired ring can no longer be referred to.
        self.puts_until_free = 0

    @property
    def name(self) -> str:
        return self.memory.name

    def write(self, samples: np.ndarray, sequence: int) -> _SlotRef:
        slot = self.next_slot
        offset = self.data_offset + slot * self.capacity
        sequences = np.ndarray((self.slots,), dtype=np.uint64, buffer=self.memory.buf)
        target = np.ndarray(
            samples.shape, dtype=samples.dtype, buffer=self.memory.buf, offset=offset
        )
        # Zero marks the slot as being written while the samples change.
        sequences[slot] = 0
        target[...] = samples
        sequences[slot] = sequence
        return _SlotRef(self.name, os.getpid(), slot, sequence, samples.size, offset)

    def release(self) -> None:
        self.memory.close()
        try:
            self.memory.unlink()
        except FileNotFoundError:
            pass


def _copy_out(source: np.ndarray) -> np.ndarray:
    return source.copy()


def _release_rings(rings: List[_Ring]) -> None:
    while rings:
        rings.pop().release()


class SharedIQQueue(Queue):
    """A drop-in multiprocessing queue for messages that carry a "samples" array.

    Messages whose "samples" is a one-dimensional complex64 array of at least
    MIN_SHARED_BYTES pass through shared memory. Everything else, and every message
    once shared memory cannot be reserved, is pickled as usual.
    """

    def __init__(self, maxsize: int, ctx: Optional[Any] = None):
        if maxsize <= 0:
            raise ValueError("SharedIQQueue needs a size limit to know when a slot is free")
        context = ctx or multiprocessing.get_context()
        super().__init__(maxsize=maxsize, ctx=context)
        # Every process that touches the rings must share one tracker, or a reader's own
        # tracker would remove a writer's ring when the reader exits. Processes started
        # after this point inherit the main process's tracker.
        resource_tracker.ensure_running()
        self._token = secrets.token_hex(4)
        self._slot_count = maxsize + EXTRA_SLOTS
        # Rings are numbered across every process that writes to the queue, so the
        # rings of a writer that was killed can still be found by name.
        self._rings_made = context.Value("L", 0)
        self._reset_local()

    def __getstate__(self):
        return (super().__getstate__(), self._token, self._slot_count, self._rings_made)

    def __setstate__(self, state):
        base, self._token, self._slot_count, self._rings_made = state
        # typeshed omits Queue's pickling methods.
        super().__setstate__(base)  # type: ignore[misc]
        self._reset_local()

    def _reset_local(self) -> None:
        """State that belongs to one process and is not inherited by another."""
        self._pid = os.getpid()
        self._ring: Optional[_Ring] = None
        self._retired: List[_Ring] = []
        self._owned: List[_Ring] = []
        self._sequence = 0
        self._sharing = True
        # The ring each writer is using, by its process id.
        self._attached: Dict[int, shared_memory.SharedMemory] = {}
        # Messages a reader dropped because their slot had been overwritten.
        self.lost_messages = 0

    def _local(self) -> None:
        if self._pid != os.getpid():
            self._reset_local()

    # ------------------------------------------------------------------ writing

    def put(self, obj, block=True, timeout=None):
        self._local()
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
        self._age_retired()

    def _share(self, obj) -> Optional[_SlotRef]:
        if not self._sharing or not isinstance(obj, dict):
            return None
        samples = obj.get("samples")
        if not (
            isinstance(samples, np.ndarray)
            and samples.dtype == np.complex64
            and samples.ndim == 1
            and samples.nbytes >= MIN_SHARED_BYTES
        ):
            return None
        ring = self._ring_for(samples.nbytes)
        if ring is None:
            return None
        return ring.write(samples, self._sequence + 1)

    def _ring_for(self, nbytes: int) -> Optional[_Ring]:
        ring = self._ring
        if ring is not None and nbytes <= ring.capacity:
            return ring
        with self._rings_made.get_lock():
            counter = self._rings_made.get_obj()
            counter.value += 1
            number = counter.value
        try:
            new_ring = _Ring(self._ring_name(number), self._slot_count, nbytes)
        except OSError as error:
            self._sharing = False
            logger.warning(
                "Shared memory for IQ samples is not available (%s). Samples are "
                "pickled instead, which costs more CPU. In Docker, give the container "
                "more shared memory with --shm-size.",
                errno.errorcode.get(error.errno or 0, error),
            )
            return None
        if not self._owned:
            # Remove this process's rings when it exits.
            util.Finalize(self, _release_rings, args=(self._owned,), exitpriority=10)
        self._owned.append(new_ring)
        if ring is not None:
            # Messages still queued may refer to the old ring, so it stays until
            # every one of them has been read.
            ring.puts_until_free = self._slot_count
            self._retired.append(ring)
        self._ring = new_ring
        return new_ring

    def _ring_name(self, number: int) -> str:
        return f"{NAME_PREFIX}_{self._token}_{number}"

    def _age_retired(self) -> None:
        for ring in self._retired:
            ring.puts_until_free -= 1
        for ring in [ring for ring in self._retired if ring.puts_until_free <= 0]:
            self._retired.remove(ring)
            self._owned.remove(ring)
            ring.release()

    # ------------------------------------------------------------------ reading

    def get(self, block=True, timeout=None):
        self._local()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            obj = super().get(block, timeout)
            restored = self._restore(obj)
            if restored is not None:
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
            return None
        sequences = np.ndarray((ref.slot + 1,), dtype=np.uint64, buffer=memory.buf)
        source = np.ndarray((ref.count,), dtype=np.complex64, buffer=memory.buf, offset=ref.offset)
        samples = _copy_out(source)
        if sequences[ref.slot] != ref.sequence:
            # The writer has reused the slot, before or while the samples were copied.
            return None
        message = dict(obj)
        message["samples"] = samples
        return message

    def _attach(self, ref: _SlotRef) -> Optional[shared_memory.SharedMemory]:
        current = self._attached.get(ref.writer)
        if current is not None and current.name == ref.name:
            return current
        try:
            memory = shared_memory.SharedMemory(name=ref.name)
        except FileNotFoundError:
            # The writer has already removed it: every slot in it is out of date.
            return None
        if current is not None:
            # The writer has moved on to a new ring and sends nothing from the old one.
            current.close()
        self._attached[ref.writer] = memory
        return memory

    # ------------------------------------------------------------------ cleanup

    def release_shared_memory(self) -> None:
        """Remove rings left behind by writers that did not exit cleanly.

        Call this after every process that wrote to the queue has stopped.
        """
        for memory in self._attached.values():
            memory.close()
        self._attached.clear()
        _release_rings(self._owned)
        for number in range(1, self._rings_made.get_obj().value + 1):
            try:
                memory = shared_memory.SharedMemory(name=self._ring_name(number))
            except FileNotFoundError:
                # Its writer removed it.
                continue
            memory.close()
            # This also takes it off the resource tracker, which would otherwise
            # report it as leaked when the application exits.
            memory.unlink()
