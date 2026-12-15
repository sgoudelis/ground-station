"""Centralized audio queue and buffer sizing for low-latency tuning."""

from dataclasses import dataclass

from vfos.state import USER_VFO_NUMBER

# Per-VFO AudioBroadcaster input queue (demodulator -> broadcaster)
PER_VFO_AUDIO_QUEUE_SIZE = 6


@dataclass(frozen=True)
class AudioQueueConfig:
    # Demodulator output buffering (chunks of 1024 samples per channel at 44.1kHz)
    demod_audio_internal_buffer_chunks: int = 7

    per_vfo_audio_broadcast_input_size: int = PER_VFO_AUDIO_QUEUE_SIZE

    # Global web audio path queues. The broadcasters of all user VFOs feed the same global
    # queue, and each receiver block gives every VFO several chunks at once. Both queues hold
    # a per-VFO queue's worth for every user VFO, so that burst is not dropped.
    global_audio_queue_size: int = PER_VFO_AUDIO_QUEUE_SIZE * USER_VFO_NUMBER
    web_audio_playback_queue_size: int = PER_VFO_AUDIO_QUEUE_SIZE * USER_VFO_NUMBER

    # AudioBroadcaster subscribers for non-playback audio consumers
    audio_decoder_queue_size: int = 10
    audio_recorder_queue_size: int = 20
    transcription_queue_size: int = 50


_AUDIO_QUEUE_CONFIG = AudioQueueConfig()


def get_audio_queue_config() -> AudioQueueConfig:
    """Return singleton audio queue sizing configuration."""
    return _AUDIO_QUEUE_CONFIG
