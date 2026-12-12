"""Stopping an audio broadcaster ends its thread at once."""

import queue
import threading
import time

import pytest

from audio.audiobroadcaster import AudioBroadcaster
from pipeline.managers.demodulatormanager import DemodulatorManager

pytestmark = pytest.mark.unit


class _WatchedQueue(queue.Queue):
    """A queue that tells the test when the broadcaster is waiting on it."""

    def __init__(self, maxsize=0):
        super().__init__(maxsize)
        self.waiting = threading.Event()

    def get(self, block=True, timeout=None):
        self.waiting.set()
        return super().get(block, timeout)


class _WatchedSimpleQueue(queue.SimpleQueue):
    """The same for a queue that has no task_done()."""

    def __init__(self):
        super().__init__()
        self.waiting = threading.Event()

    def get(self, block=True, timeout=None):
        self.waiting.set()
        return super().get(block, timeout)


def _idle_broadcaster(queue_class=lambda: _WatchedQueue(maxsize=10), **kwargs):
    input_queue = queue_class()
    broadcaster = AudioBroadcaster(input_queue, **kwargs)
    broadcaster.start()
    assert input_queue.waiting.wait(2)
    return broadcaster, input_queue


@pytest.mark.parametrize("queue_class", [_WatchedQueue, _WatchedSimpleQueue])
def test_stopping_an_idle_broadcaster_ends_its_thread_at_once(queue_class):
    broadcaster, _ = _idle_broadcaster(queue_class)

    broadcaster.stop()
    # The loop waits up to a second for audio. Stopping must not wait that out.
    broadcaster.join(timeout=0.5)

    assert not broadcaster.is_alive()
    assert broadcaster.stats["errors"] == 0


def test_the_wake_up_is_not_counted_as_audio():
    broadcaster, input_queue = _idle_broadcaster()
    received = broadcaster.subscribe("playback")
    input_queue.put({"audio": [0.0]})
    assert received.get(timeout=2) == {"audio": [0.0]}

    broadcaster.stop()
    broadcaster.join(timeout=0.5)

    assert not broadcaster.is_alive()
    assert broadcaster.stats["messages_received"] == 1
    # Every item taken from the queue is marked done, so a join on it would return.
    assert input_queue.unfinished_tasks == 0


def test_a_wake_up_left_by_a_second_stop_does_not_end_a_later_broadcaster():
    first, input_queue = _idle_broadcaster()
    first.stop()
    first.stop()
    first.join(timeout=0.5)
    assert not first.is_alive()

    second = AudioBroadcaster(input_queue)
    received = second.subscribe("playback")
    second.start()
    input_queue.put({"audio": [0.0]})

    assert received.get(timeout=2) == {"audio": [0.0]}
    assert second.is_alive()
    second.stop()
    second.join(timeout=0.5)


def test_stopping_with_a_full_input_queue_does_not_raise():
    input_queue = queue.Queue(maxsize=1)
    input_queue.put({"audio": [0.0]})
    broadcaster = AudioBroadcaster(input_queue)

    broadcaster.stop()

    assert input_queue.qsize() == 1


class _StubDemodulator(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.running = True

    def run(self):
        while self.running:
            time.sleep(0.01)

    def stop(self):
        self.running = False


def test_stopping_a_session_with_four_vfos_does_not_wait_on_each_broadcaster():
    session = {}
    for vfo in range(1, 5):
        demodulator = _StubDemodulator()
        demodulator.start()
        broadcaster, _ = _idle_broadcaster(session_id="session", vfo_number=vfo)
        session[vfo] = {
            "instance": demodulator,
            "subscription_key": f"demod:{vfo}",
            "audio_broadcaster": broadcaster,
        }
    manager = DemodulatorManager({"sdr": {"demodulators": {"session": session}}})
    entries = list(session.values())

    started = time.monotonic()
    assert manager.stop_demodulator("sdr", "session") is True
    elapsed = time.monotonic() - started

    # Each broadcaster used to hold this call for up to a second, about 4 s for four.
    assert elapsed < 1.0
    for entry in entries:
        assert not entry["audio_broadcaster"].is_alive()
        assert not entry["instance"].is_alive()
