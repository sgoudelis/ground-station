# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""The FM, AM and SSB demodulators decimate without filtering the samples they drop.

The decimated IQ is still the output of the filters each demodulator designs, run over
the whole stream, however the stream is cut into chunks.
"""

import asyncio
import queue
import time
from contextlib import asynccontextmanager

import numpy as np
import pytest
import socketio
import uvicorn
from scipy import signal

from audio.audiostreamer import WebAudioStreamer
from demodulators.amdemodulator import AMDemodulator
from demodulators.dsp import Decimator
from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from demodulators.ssbdemodulator import SSBDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

CENTRE = 100_000_000
# Further from the SDR centre than the widest channel here is wide.
VFO_OFFSET = 200_000
AUDIO_RATE = 44100
# Chunk lengths: empty, shorter than any decimation here, odd, and a power of two. The
# rest of the stream follows as one more chunk.
LENGTHS = [0, 1, 7, 30_011, 5, 0, 65_536]

CHANNEL = [(AMDemodulator, {}), (SSBDemodulator, {"mode": "usb"})]
STAGED = [FMDemodulator, FMStereoDemodulator]


def noise(count, seed=1):
    generator = np.random.default_rng(seed)
    samples = generator.standard_normal(count) + 1j * generator.standard_normal(count)
    return samples.astype(np.complex64)


def in_chunks(samples):
    starts = np.cumsum([0] + LENGTHS)
    return [samples[start:stop] for start, stop in zip(starts, list(starts[1:]) + [None])]


def assert_same_stream(decimated, expected):
    assert decimated.dtype == np.complex64
    assert len(decimated) == len(expected)
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


# 2.4 and 20 MS/s have a first stage before the channel filter, and 250 kS/s has the
# channel filter alone.
@pytest.mark.parametrize(
    "sample_rate, bandwidth", [(2_400_000, 10_000), (20_000_000, 2_700), (250_000, 10_000)]
)
@pytest.mark.parametrize("demodulator_class, kwargs", CHANNEL)
def test_am_and_ssb_decimation_is_the_designed_stages_over_the_whole_stream(
    demodulator_class, kwargs, sample_rate, bandwidth
):
    demodulator = demodulator_class(
        queue.Queue(), queue.Queue(), "decimation", vfo_number=1, **kwargs
    )
    stages, designed = demodulator._design_decimation_filter(sample_rate, bandwidth)
    samples = noise(400_000)
    expected = samples
    for (b, a), factor in stages:
        expected = signal.lfilter(b, a, expected)[::factor]

    design = demodulator._set_up_decimation(sample_rate, bandwidth)
    decimated = np.concatenate([demodulator._decimate(chunk) for chunk in in_chunks(samples)])

    np.testing.assert_equal(design, (stages, designed))
    assert len(demodulator.decimators) == len(stages)
    assert_same_stream(decimated, expected)


# No FIR stage, one or two, narrow or wide.
@pytest.mark.parametrize(
    "sample_rate, bandwidth",
    [
        (2_400_000, 12_500),
        (2_048_000, 12_500),
        (2_048_000, 200_000),
        (20_000_000, 200_000),
        (250_000, 12_500),
    ],
)
@pytest.mark.parametrize("demodulator_class", STAGED)
def test_fm_decimation_is_the_designed_stages_over_the_whole_stream(
    demodulator_class, sample_rate, bandwidth
):
    demodulator = demodulator_class(queue.Queue(), queue.Queue(), "decimation", vfo_number=1)
    stages, designed = demodulator._design_decimation_filter(sample_rate, bandwidth)
    samples = noise(400_000)
    expected = samples
    for (b, a), factor in stages:
        expected = signal.lfilter(b, a, expected)[::factor]

    design = demodulator._set_up_decimation(sample_rate, bandwidth)
    decimated = np.concatenate([demodulator._decimate(chunk) for chunk in in_chunks(samples)])

    np.testing.assert_equal(design, (stages, designed))
    assert len(demodulator.decimators) == len(stages)
    assert_same_stream(decimated, expected)


def test_the_full_rate_stage_computes_only_the_samples_it_keeps():
    # The point of the change: at a common SDR rate, no demodulator runs its filter's
    # recursion over every sample of the full-rate stream.
    am = AMDemodulator(queue.Queue(), queue.Queue(), "decimation", vfo_number=1)
    ssb = SSBDemodulator(queue.Queue(), queue.Queue(), "decimation", vfo_number=1, mode="usb")
    fm = FMDemodulator(queue.Queue(), queue.Queue(), "decimation", vfo_number=1)
    stereo = FMStereoDemodulator(queue.Queue(), queue.Queue(), "decimation", vfo_number=1)

    am._set_up_decimation(2_400_000, 10_000)
    ssb._set_up_decimation(2_400_000, 2_700)
    fm._set_up_decimation(2_400_000, 12_500)
    stereo._set_up_decimation(2_400_000, 150_000)

    assert isinstance(am.decimators[0], Decimator)
    assert isinstance(ssb.decimators[0], Decimator)
    assert isinstance(fm.decimators[0], Decimator)
    assert isinstance(stereo.decimators[0], Decimator)


def carrier_beside_a_strong_signal(sample_rate, count):
    """A carrier at -20 dBFS in the VFO channel, and one at 0 dBFS 400 kHz below it."""
    times = np.arange(count) / sample_rate
    wanted = 0.1 * np.exp(2j * np.pi * (VFO_OFFSET + 1_000) * times)
    strong = np.exp(2j * np.pi * (VFO_OFFSET - 400_000) * times)
    return (wanted + strong).astype(np.complex64)


def audio_messages(demodulator_class, modulation, bandwidth, sample_rate, chunks, **kwargs):
    """Run the demodulator thread over the chunks and return it, stopped, with its messages."""
    session_id = f"vfo-decimation-{demodulator_class.__name__}-{len(chunks)}"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=CENTRE + VFO_OFFSET,
        bandwidth=bandwidth,
        modulation=modulation,
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    audio_queue: queue.Queue = queue.Queue()
    demodulator = demodulator_class(iq_queue, audio_queue, session_id, vfo_number=1, **kwargs)
    demodulator.power_update_rate = 1e9  # Report the power of every chunk.
    try:
        demodulator.start()
        for chunk in chunks:
            iq_queue.put({"samples": chunk, "center_freq": CENTRE, "sample_rate": sample_rate})
        deadline = time.monotonic() + 30
        while demodulator.stats["iq_chunks_in"] < len(chunks) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.5)  # Let the last chunk finish.
    finally:
        demodulator.stop()
        demodulator.join(timeout=5)
        manager._session_vfo_states.pop(session_id, None)

    messages = []
    while not audio_queue.empty():
        messages.append(audio_queue.get_nowait())
    return demodulator, messages


def run_demodulator(demodulator_class, modulation, bandwidth, sample_rate, chunks, **kwargs):
    """Run the demodulator thread over the chunks and return it, stopped, with its audio."""
    demodulator, messages = audio_messages(
        demodulator_class, modulation, bandwidth, sample_rate, chunks, **kwargs
    )
    audio = [np.zeros(0, dtype=np.float32)] + [message["audio"] for message in messages]
    return demodulator, np.concatenate(audio)


# Demodulator, VFO modulation, bandwidth, SDR rate, audio channels and constructor
# arguments. 3 MS/s gives the FM demodulators two stages. At 1 MS/s the SSB filter
# still follows the VFO bandwidth.
THREADS = [
    pytest.param(AMDemodulator, "am", 10_000, 2_400_000, 1, {}, id="am"),
    pytest.param(SSBDemodulator, "usb", 2_700, 1_000_000, 1, {"mode": "usb"}, id="ssb"),
    pytest.param(FMDemodulator, "fm", 12_500, 3_000_000, 1, {}, id="fm"),
    pytest.param(FMStereoDemodulator, "fm_stereo", 150_000, 3_000_000, 2, {}, id="fm_stereo"),
]


@pytest.mark.parametrize(
    "demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs", THREADS
)
def test_the_running_demodulator_reads_the_channel_power_and_plays_at_the_audio_rate(
    demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs
):
    count = 4 * (sample_rate // 10)  # Four chunks of 0.1 s, about what a receiver sends.
    samples = carrier_beside_a_strong_signal(sample_rate, count)

    demodulator, audio = run_demodulator(
        demodulator_class, modulation, bandwidth, sample_rate, np.split(samples, 4), **kwargs
    )

    assert demodulator.stats["errors"] == 0
    # It runs the filter designed for this SDR rate and VFO bandwidth.
    designed = demodulator._design_decimation_filter(sample_rate, bandwidth)
    np.testing.assert_equal(demodulator.decimation_filter, designed)
    # The carrier in the channel, without the signal 20 dB above it outside the channel.
    assert demodulator.last_rf_power_db == pytest.approx(-20.0, abs=0.2)
    # Audio leaves in 1024-sample chunks, so allow for the part still buffered.
    assert abs(len(audio) / channels - AUDIO_RATE * count / sample_rate) <= 2048


@pytest.mark.parametrize(
    "demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs", THREADS
)
def test_the_running_demodulator_skips_a_chunk_with_no_kept_sample(
    demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs
):
    designer = demodulator_class(queue.Queue(), queue.Queue(), "decimation", vfo_number=1, **kwargs)
    decimation = designer._design_decimation_filter(sample_rate, bandwidth)[1]
    # After a multiple of the decimation the next sample is kept, and the two after it
    # fall between kept samples.
    whole = 2_000 * decimation
    samples = carrier_beside_a_strong_signal(sample_rate, whole + 3)
    chunks = [samples[:whole], samples[whole : whole + 1], samples[whole + 1 : whole + 2]]
    chunks.append(samples[whole + 2 :])

    demodulator, _ = run_demodulator(
        demodulator_class, modulation, bandwidth, sample_rate, chunks, **kwargs
    )

    assert demodulator.stats["iq_chunks_in"] == 4
    assert demodulator.stats["errors"] == 0
    # The reading is still the one from the last chunk that had a sample.
    assert demodulator.last_rf_power_db == pytest.approx(-20.0, abs=0.2)


@asynccontextmanager
async def serving(sio):
    """Serve the Socket.IO server on a loopback port and yield its address."""
    config = uvicorn.Config(
        socketio.ASGIApp(sio), host="127.0.0.1", port=0, log_level="error", lifespan="off"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs", THREADS
)
async def test_a_connected_client_receives_the_audio_and_the_power_reading(
    demodulator_class, modulation, bandwidth, sample_rate, channels, kwargs
):
    """A message that the server cannot encode never reaches the client.

    So this goes through the real streamer, server and client.
    """
    count = 4 * (sample_rate // 10)
    samples = carrier_beside_a_strong_signal(sample_rate, count)
    _, messages = await asyncio.to_thread(
        audio_messages,
        demodulator_class,
        modulation,
        bandwidth,
        sample_rate,
        np.split(samples, 4),
        **kwargs,
    )
    assert messages
    session_id = messages[0]["session_id"]
    sio = socketio.AsyncServer(async_mode="asgi")

    @sio.on("connect")
    async def _connect(sid, environ, auth=None):
        await sio.enter_room(sid, session_id)

    received: list = []
    client = socketio.AsyncClient(reconnection=False)
    client.on("audio-data", received.append)
    playback: queue.Queue = queue.Queue()
    streamer = WebAudioStreamer(playback, sio, asyncio.get_running_loop())
    manager = VFOManager()
    manager.update_vfo_state(session_id, 1, modulation=modulation, active=True)
    try:
        async with serving(sio) as address:
            await client.connect(address, transports=["websocket"])
            streamer.start()
            for message in messages:
                playback.put(message)
            deadline = time.monotonic() + 10
            while (
                len(received) + streamer.stats["emit_errors"] < len(messages)
                and time.monotonic() < deadline
            ):
                await asyncio.sleep(0.01)
            await client.disconnect()
    finally:
        streamer.stop()
        await asyncio.to_thread(streamer.join, 5)
        manager._session_vfo_states.pop(session_id, None)

    assert streamer.stats["emit_errors"] == 0
    assert len(received) == len(messages)
    for sent, got in zip(messages, received):
        assert got["rf_power_db"] == pytest.approx(sent["rf_power_db"])
        assert (
            np.frombuffer(got["samples"], dtype="<f4").size == got["length"] == len(sent["audio"])
        )
    assert received[-1]["rf_power_db"] == pytest.approx(-20.0, abs=0.2)
