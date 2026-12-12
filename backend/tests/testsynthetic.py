# Copyright (c) 2026 Efstratios Goudelis

import multiprocessing
import queue
import threading
from unittest.mock import AsyncMock

import numpy as np
import pytest

from crud.hardware import fetch_sdr
from hardware import parameters
from hardware.synthetic import SYNTHETIC_SDR_ID, SyntheticSignal, synthetic_device
from pipeline.streaming.iqbroadcaster import IQBroadcaster
from workers.syntheticworker import synthetic_worker_process

pytestmark = pytest.mark.unit


def _config(**options):
    return {
        "sdr_id": SYNTHETIC_SDR_ID,
        "client_id": "test-viewer",
        "center_freq": 100_000_000,
        "sample_rate": 48_000,
        "fft_size": 256,
        "gain": 20,
        "sdr_settings": {"synthetic": {"block_size": 256, **options}},
    }


def test_tone_frequency_and_amplitude_are_known():
    signal = SyntheticSignal(_config(noise_stddev=0))
    samples = signal.read(4800)
    assert samples.dtype == np.complex64
    assert samples.flags.c_contiguous
    assert np.abs(samples) == pytest.approx(np.full(4800, 0.5), abs=1e-6)
    peak = np.argmax(abs(np.fft.fft(samples)))
    assert np.fft.fftfreq(len(samples), 1 / 48_000)[peak] == pytest.approx(10_000)


def test_noise_and_phase_are_repeatable_across_read_boundaries():
    config = _config(seed=42)
    reference = SyntheticSignal(config).read(4096)
    split = SyntheticSignal(config)
    actual = np.concatenate([split.read(17), split.read(701), split.read(3378)])
    np.testing.assert_allclose(actual, reference, atol=1e-6)
    assert not np.array_equal(reference, SyntheticSignal(_config(seed=43)).read(4096))


def test_skipped_samples_advance_noise_phase_and_numbering():
    reference = SyntheticSignal(_config()).read(1024)
    signal = SyntheticSignal(_config())
    signal.read(100)
    signal.skip(700)
    np.testing.assert_allclose(signal.read(224), reference[800:], atol=1e-6)
    assert signal.sample_index == 1024


def test_tuning_changes_the_passband_without_aliasing_an_outside_tone():
    config = _config(noise_stddev=0)
    signal = SyntheticSignal(config)
    signal.configure({**config, "center_freq": 101_000_000})
    assert not np.any(signal.read())
    signal.configure({**config, "center_freq": 100_008_000})
    samples = signal.read(4800)
    peak = np.argmax(abs(np.fft.fft(samples)))
    assert np.fft.fftfreq(len(samples), 1 / 48_000)[peak] == pytest.approx(2000)


@pytest.mark.parametrize(
    "update",
    [
        {"sample_rate": 0},
        {"sample_rate": float("nan")},
        {"sample_rate": 100_000_000},
        {"gain": float("inf")},
        {"sdr_settings": {"synthetic": {"block_size": 2_000_000}}},
        {"sdr_settings": {"synthetic": {"noise_stddev": -1}}},
        {"sdr_settings": "invalid"},
    ],
)
def test_invalid_configuration_leaves_the_signal_unchanged(update):
    config = _config()
    signal = SyntheticSignal(config)
    with pytest.raises(ValueError):
        signal.configure({**config, **update})
    assert np.array_equal(signal.read(), SyntheticSignal(config).read())


class _Sink:
    def __init__(self, configs, updates, rejected):
        self.chunks = []
        self.configs = configs
        self.updates = updates
        self.rejected = rejected

    def put_nowait(self, message):
        index = message["stream_chunk_id"]
        if index in self.updates:
            self.configs.put(self.updates[index])
        if index in self.rejected:
            raise queue.Full
        self.chunks.append(message)


def _run(*, updates=None, rejected=(), **options):
    configs, messages, fft = queue.Queue(), queue.Queue(), queue.Queue()
    sink = _Sink(configs, updates or {}, rejected)
    configs.put(_config(max_chunks=4, realtime=False, **options))
    synthetic_worker_process(configs, messages, threading.Event(), fft, sink)
    statuses = list(messages.queue)
    return sink.chunks, list(fft.queue), statuses


def test_worker_publishes_to_both_queues_and_broadcaster_detects_injected_gaps():
    chunks, fft, statuses = _run(gap_every_chunks=2, gap_samples=37)
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 256, 549, 805]
    assert [chunk["stream_chunk_id"] for chunk in chunks] == list(range(4))
    broadcaster = IQBroadcaster(None, SYNTHETIC_SDR_ID)
    reference = SyntheticSignal(_config()).read(1061)
    for iq, fft_iq in zip(chunks, fft):
        start = iq["stream_start_sample"]
        np.testing.assert_allclose(iq["samples"], reference[start : start + 256], atol=1e-6)
        assert np.array_equal(iq["samples"], fft_iq["samples"])
        broadcaster._mark_stream_discontinuity(iq)
    assert [chunk.get("discontinuity", False) for chunk in chunks] == [False, False, True, False]
    assert statuses[-2]["stats"]["lost_samples"] == 37
    assert statuses[-2]["stats"]["samples_read"] == 1024
    assert statuses[-1]["type"] == "terminated"


def test_full_consumer_queue_does_not_change_capture_numbering():
    chunks, fft, statuses = _run(rejected={1})
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 512, 768]
    assert len(fft) == 4
    assert statuses[-2]["stats"]["queue_drops"] == 1


def test_live_configuration_acknowledges_only_valid_updates():
    chunks, _, statuses = _run(
        updates={
            0: {"sample_rate": 96_000, "config_revision": 1},
            1: {"sample_rate": -1, "config_revision": 2},
        }
    )
    assert [chunk["sample_rate"] for chunk in chunks] == [48_000, 96_000, 96_000, 96_000]
    assert [s["config_revision"] for s in statuses if s["type"] == "config-applied"] == [0, 1]
    failure = next(s for s in statuses if s["type"] == "config-failed")
    assert failure["config_revision"] == 2
    assert failure["measured_config"]["sample_rate"] == 96_000


def test_injected_read_error_is_reported_and_terminates_the_worker():
    chunks, _, statuses = _run(error_after_chunks=2)
    assert len(chunks) == 2
    assert any(s["type"] == "error" and "Injected" in s["message"] for s in statuses)
    assert statuses[-1]["type"] == "terminated"


def test_stop_interrupts_an_injected_stall():
    configs, messages, output = queue.Queue(), queue.Queue(), queue.Queue()
    configs.put(_config(stall_every_chunks=1, stall_seconds=10))
    stop = threading.Event()
    worker = threading.Thread(
        target=synthetic_worker_process, args=(configs, messages, stop, None, output)
    )
    worker.start()
    try:
        output.get(timeout=2)
    finally:
        stop.set()
        worker.join(timeout=1)
    assert not worker.is_alive()


def test_real_process_keeps_finite_stream_samples_available_after_generation():
    configs, messages, output = (
        multiprocessing.Queue(),
        multiprocessing.Queue(),
        multiprocessing.Queue(3),
    )
    configs.put(_config(max_chunks=1, realtime=False, block_size=8192))
    stop = multiprocessing.Event()
    worker = multiprocessing.Process(
        target=synthetic_worker_process, args=(configs, messages, stop, None, output)
    )
    worker.start()
    try:
        while messages.get(timeout=5)["type"] != "terminated":
            pass
        # The producer has finished generating. The real queue must still deliver
        # its pending chunk even when the consumer did not run during playback.
        item = output.get(timeout=2)
        assert item["samples"].shape == (8192,)
        assert item["stream_start_sample"] == 0
        worker.join(timeout=2)
        assert worker.exitcode == 0
    finally:
        stop.set()
        if worker.is_alive():
            worker.kill()
            worker.join(timeout=2)
        for ipc in (configs, messages, output):
            ipc.cancel_join_thread()
            ipc.close()


async def test_builtin_device_and_capabilities_require_no_hardware_or_database(monkeypatch):
    db = AsyncMock()
    result = await fetch_sdr(db, SYNTHETIC_SDR_ID)
    assert result["data"] == synthetic_device()
    db.execute.assert_not_called()
    monkeypatch.setattr(parameters, "sdr_parameters_cache", {})
    capabilities = await parameters.probe_sdr_parameters(db, SYNTHETIC_SDR_ID)
    assert capabilities["success"]
    assert 2_400_000 in capabilities["data"]["sample_rate_values"]
    assert not capabilities["data"]["has_bias_t"]
    db.execute.assert_not_called()
