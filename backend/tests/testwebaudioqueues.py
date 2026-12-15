"""The web audio path holds a receiver block of audio from every user VFO.

The broadcasters of all user VFOs feed one shared queue. A global broadcaster moves the audio
on to the playback queue that the web audio streamer reads. Each receiver block gives every
VFO several chunks at once, so the burst reaches both queues together, and the thread behind
either queue can be held up for that long. Each queue has to hold the whole burst on its own.
"""

import math
import queue

import numpy as np
import pytest

from audio.audiobroadcaster import AudioBroadcaster
from common.audio_queue_config import get_audio_queue_config
from vfos.state import USER_VFO_NUMBER
from workers.sigmfplaybackworker import calculate_samples_per_scan

pytestmark = pytest.mark.unit

AUDIO_RATE = 44_100
# The demodulators send audio in chunks of this many samples (their target_chunk_size).
CHUNK = 1024


def _chunks_per_block():
    """The most audio chunks one VFO gets from a single receiver block.

    8 MS/s gets a block of 1,048,576 samples, 131 ms, which is 5.6 chunks, so 6.
    """
    longest = max(
        calculate_samples_per_scan(rate, None) / rate for rate in (2_400_000, 8_000_000, 20_000_000)
    )
    return math.ceil(longest * AUDIO_RATE / CHUNK)


def _chunk(vfo_number):
    return {
        "session_id": "session",
        "audio": np.zeros(CHUNK, dtype=np.float32),
        "vfo_number": vfo_number,
    }


def test_the_shared_queue_holds_a_receiver_block_from_every_user_vfo():
    """Nothing reads the shared queue until every VFO has passed on its burst."""
    config = get_audio_queue_config()
    shared = queue.Queue(maxsize=config.global_audio_queue_size)
    burst = _chunks_per_block()
    broadcasters = []
    for vfo_number in range(1, USER_VFO_NUMBER + 1):
        broadcaster = AudioBroadcaster(
            queue.Queue(maxsize=config.per_vfo_audio_broadcast_input_size),
            session_id="session",
            vfo_number=vfo_number,
        )
        broadcaster.subscribe_existing_queue(f"web_audio:session:vfo{vfo_number}", shared)
        broadcaster.start()
        broadcasters.append(broadcaster)
    try:
        for broadcaster in broadcasters:
            for _ in range(burst):
                broadcaster.input_queue.put_nowait(_chunk(broadcaster.vfo_number))
        for broadcaster in broadcasters:
            broadcaster.input_queue.join()

        dropped = [
            broadcaster.subscribers[f"web_audio:session:vfo{broadcaster.vfo_number}"]["dropped"]
            for broadcaster in broadcasters
        ]
        assert dropped == [0] * USER_VFO_NUMBER
        assert shared.qsize() == burst * USER_VFO_NUMBER
    finally:
        for broadcaster in broadcasters:
            broadcaster.stop()
            broadcaster.join(timeout=2)


def test_the_playback_queue_holds_a_receiver_block_from_every_user_vfo():
    """The web audio streamer reads nothing until the whole burst has arrived."""
    config = get_audio_queue_config()
    shared = queue.Queue()
    burst = _chunks_per_block()
    for vfo_number in range(1, USER_VFO_NUMBER + 1):
        for _ in range(burst):
            shared.put_nowait(_chunk(vfo_number))
    broadcaster = AudioBroadcaster(shared)
    playback = broadcaster.subscribe("playback", maxsize=config.web_audio_playback_queue_size)
    broadcaster.start()
    try:
        shared.join()

        assert broadcaster.subscribers["playback"]["dropped"] == 0
        assert playback.qsize() == burst * USER_VFO_NUMBER
    finally:
        broadcaster.stop()
        broadcaster.join(timeout=2)
