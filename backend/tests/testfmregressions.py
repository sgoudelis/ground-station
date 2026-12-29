"""FM channel filters at startup, on a width change and beside a strong signal."""

import queue
from contextlib import contextmanager
from time import monotonic_ns

import numpy as np
import pytest

from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from demodulators.sstvdecoder import SSTVDecoder
from vfos.state import VFOManager

pytestmark = pytest.mark.unit
CENTRE = 100_000_000


@contextmanager
def receiving(mode, rate, squelch):
    session = f"fm-filter-{monotonic_ns()}"
    manager = VFOManager()
    incoming, outgoing = queue.Queue(), queue.Queue()
    cls = FMDemodulator if mode == "fm" else FMStereoDemodulator
    receiver = cls(incoming, outgoing, session, vfo_number=1)
    receiver.power_update_rate = 1e9

    def feed(width, blocks, packets):
        manager.update_vfo_state(
            session,
            1,
            center_freq=CENTRE,
            bandwidth=width,
            modulation=mode,
            active=True,
            squelch_mode="carrier",
            squelch=squelch,
        )
        for block in blocks:
            incoming.put({"samples": block, "sample_rate": rate, "center_freq": CENTRE})
        # Wait for audio from the last block before changing the VFO.
        messages = [outgoing.get(timeout=10) for _ in range(packets)]
        assert receiver.stats["errors"] == 0
        return np.concatenate([message["audio"] for message in messages])

    receiver.start()
    try:
        yield receiver, feed
    finally:
        receiver.stop()
        receiver.join(timeout=5)
        manager._session_vfo_states.pop(session, None)


@pytest.mark.parametrize(
    "mode, width, next_width",
    [
        ("fm", 12_500, 11_500),
        ("fm", 100_000, 99_000),
        ("fm_stereo", 200_000, 150_000),
    ],
)
def test_centered_unmodulated_carrier_stays_quiet(mode, width, next_width):
    # Two 128 ms blocks produce eleven packets and a small buffered remainder.
    carrier = np.full(131_072, 0.6 + 0.8j, dtype=np.complex64)
    with receiving(mode, 1_024_000, -120) as (_, feed):
        # A short first block only fills part of the filter.
        start = feed(width, [carrier[:8], carrier[8:], carrier], 11)
        change = feed(next_width, [carrier, carrier], 11)
        back = feed(width, [carrier, carrier], 11)
    peaks = [float(np.max(np.abs(audio))) for audio in (start, change, back)]
    assert max(peaks) < 0.01, peaks


@pytest.mark.parametrize("width", [45_000, 49_000, 50_000])
def test_far_off_channel_carrier_keeps_squelch_closed(width):
    # The only input is a -6 dBFS carrier 187 kHz from the channel centre.
    # Wait six blocks so that startup transients cannot affect the result.
    rate = 2_400_000
    t = np.arange(6 * 262_144) / rate
    carrier = (0.5 * np.exp(2j * np.pi * 187_000 * t)).astype(np.complex64)
    with receiving("fm", rate, -85) as (receiver, feed):
        audio = feed(width, np.split(carrier, 6), 28)
        assert not receiver.stats["carrier_squelch_open"], receiver.last_rf_power_db
        assert np.max(np.abs(audio)) == 0


def test_stereo_meter_stays_quiet_on_the_first_block_outside_the_channel():
    # The tone is in the stop band. Only the filter filling up can raise the meter.
    rate = 1_024_000
    t = np.arange(131_072) / rate
    carrier = (0.5 * np.exp(2j * np.pi * 200_000 * t)).astype(np.complex64)
    with receiving("fm_stereo", rate, -120) as (receiver, feed):
        feed(200_000, [carrier], 5)
        assert receiver.last_rf_power_db < -90


def test_the_sstv_iq_path_starts_quiet_and_keeps_the_audio_clock():
    decoder = SSTVDecoder.__new__(SSTVDecoder)
    decoder.audio_sample_rate = 44100
    decoder._reset_stream()
    carrier = np.full(131_072, 0.6 + 0.8j, dtype=np.complex64)
    audio = np.concatenate(
        [
            decoder._process_iq_audio(block, 1_024_000, 12_500, 0)
            for block in (carrier[:8], carrier[8:])
        ]
    )
    assert abs(len(audio) - 0.128 * 44100) < 2
    assert np.max(np.abs(audio)) < 0.001
