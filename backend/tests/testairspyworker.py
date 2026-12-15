import ctypes
import queue
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from hardware import airspynative
from hardware.airspynative import (
    AirspyhfComplexFloat,
    AirspyhfTransfer,
    AirspyNativeError,
    AirspyTransfer,
)
from workers import airspyhfworker, airspyworker

RATE = 15000  # gives 1024-sample chunks with a 1024-point FFT
BUFFER = 256  # samples per device buffer, four to a chunk
START_HZ = 137_100_000


class FakeClock:
    """Stands in for the time module so statistics are sent without waiting."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 0.3
        return self.now

    def sleep(self, _seconds):
        pass


class FakeDevice:
    """An opened Airspy; `deliver()` hands the worker's callback one buffer."""

    def __init__(self, hf, dropped):
        self.hf = hf
        self.dropped = dropped  # buffer number -> loss the device reports with it
        self.tuned = []
        self.callback = None
        self.delivered = 0
        self.closed = False
        self.burst = 1  # buffers handed over by the first deliver() call
        self.buffer = BUFFER  # samples per buffer
        self.rates = [RATE]
        self.rate_changes = []  # (rate, buffers delivered before it was set)
        self.in_flight_on_stop = False  # a transfer completes while the stream stops
        self.position = 0  # samples the device has produced, lost ones included
        self.starts = []  # stream position of each buffer's first sample

    def get_samplerates(self):
        return self.rates

    def set_samplerate(self, rate):
        self.rate_changes.append((rate, self.delivered))

    def set_frequency(self, frequency_hz):
        # The real wrapper refuses what does not fit the library's 32-bit argument.
        airspynative._frequency_argument(frequency_hz, "set frequency")
        self.tuned.append(frequency_hz)

    def __getattr__(self, name):
        if name.startswith("set_"):
            return lambda *_args: None
        raise AttributeError(name)

    def is_streaming(self):
        return self.callback is not None

    def start_rx(self, callback):
        self.callback = callback

    def stop_rx(self):
        if self.in_flight_on_stop and self.callback is not None:
            self._deliver_one()
        self.callback = None

    def close(self):
        self.closed = True

    def deliver(self):
        if self.callback is None:
            return
        for _ in range(self.burst if self.delivered == 0 else 1):
            self._deliver_one()

    def _deliver_one(self):
        # Each sample's value is its position in the device's stream. Samples the
        # device reports as lost take up positions too.
        dropped = self.dropped.get(self.delivered, 0)
        self.position += dropped
        self.starts.append(self.position)
        values = np.arange(self.position, self.position + self.buffer)
        self.position += self.buffer
        floats = np.column_stack((values, -values)).astype(np.float32).ravel()
        if self.hf:
            samples = ctypes.cast(floats.ctypes.data, ctypes.POINTER(AirspyhfComplexFloat))
            transfer = AirspyhfTransfer(None, None, samples, self.buffer, dropped)
        else:
            transfer = AirspyTransfer(None, None, floats.ctypes.data, self.buffer, dropped, 0)
        self.delivered += 1
        self.callback(ctypes.pointer(transfer))


class ScriptedConfigs:
    """Configuration queue that also hands the worker one buffer per loop pass."""

    def __init__(self, initial, device):
        self.items = [initial]
        self.device = device

    def get(self):
        return self.items.pop(0)

    def empty(self):
        if not self.items:
            self.device.deliver()
        return not self.items

    def get_nowait(self):
        return self.items.pop(0)


class ChunkSink:
    """Demodulator queue that runs the test's script as chunks arrive."""

    def __init__(self, on_chunk):
        self.chunks = []
        self.on_chunk = on_chunk

    def full(self):
        return False

    def put_nowait(self, chunk):
        self.chunks.append(chunk)
        self.on_chunk(len(self.chunks))


def _run_worker(
    monkeypatch, hf, updates=None, dropped=None, chunks=4, burst=1, setup=None, fft_sink=None
):
    """Run a worker until `chunks` are out; `updates` maps a chunk count to a settings update.

    `fft_sink` receives the waterfall chunks.
    """
    module = airspyhfworker if hf else airspyworker
    device = FakeDevice(hf, dropped or {})
    device.burst = burst
    if setup:
        setup(device)
    device_class = "AirspyhfDevice" if hf else "AirspyDevice"
    monkeypatch.setattr(module, device_class, SimpleNamespace(open=lambda _serial: device))
    monkeypatch.setattr(module, "time", FakeClock())
    monkeypatch.setattr(
        module.psutil,
        "Process",
        lambda: SimpleNamespace(
            cpu_percent=lambda: 0.0,
            memory_info=lambda: SimpleNamespace(rss=0),
            memory_percent=lambda: 0.0,
        ),
    )
    configs = ScriptedConfigs(
        {"sdr_id": "airspy", "sample_rate": RATE, "center_freq": START_HZ, "fft_size": 1024},
        device,
    )
    stop_event = threading.Event()

    def on_chunk(count):
        if updates and count in updates:
            configs.items.append(updates[count])
        if count >= chunks:
            stop_event.set()

    sink = ChunkSink(on_chunk)
    messages = queue.Queue()
    worker = module.airspyhf_worker_process if hf else module.airspy_worker_process

    worker(configs, messages, stop_event, fft_sink, sink)

    assert device.closed
    return sink.chunks, list(messages.queue), device


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
@pytest.mark.parametrize("frequency", [9e12, -5e6])
def test_frequency_the_device_cannot_take_is_refused_and_streaming_continues(
    monkeypatch, hf, frequency
):
    chunks, messages, device = _run_worker(
        monkeypatch, hf, updates={1: {"center_freq": frequency}, 3: {"center_freq": 145.8e6}}
    )

    # The device was never given the value, wrapped or otherwise.
    assert device.tuned == [START_HZ, 145_800_000]
    errors = [message["message"] for message in messages if message["type"] == "error"]
    assert len(errors) == 1 and "is outside 0 to 4294967295 Hz" in errors[0]
    # Samples keep the frequency the device is really on until the next good retune.
    assert [chunk["center_freq"] for chunk in chunks] == [START_HZ, START_HZ, START_HZ, 145.8e6]
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 1024, 2048, 3072]


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
# With 384-sample buffers a partial chunk is waiting when the rate changes.
@pytest.mark.parametrize("buffer", [BUFFER, 384], ids=["whole-chunks", "partial-chunk"])
def test_buffers_captured_at_the_old_rate_are_not_sent_with_the_new_one(monkeypatch, hf, buffer):
    # Sample values are their index; keep them readable through the Airspy DC removal.
    monkeypatch.setattr(airspyworker, "_remove_dc_offset", lambda samples: samples)
    new_rate = 2 * RATE

    def setup(device):
        device.rates = [RATE, new_rate]
        device.in_flight_on_stop = True
        device.buffer = buffer

    # Eight buffers arrive at once, so several are still queued when the rate changes.
    # Buffer 5 is one of them and reports a loss.
    chunks, messages, device = _run_worker(
        monkeypatch,
        hf,
        updates={1: {"sample_rate": new_rate}},
        dropped={5: 100},
        chunks=3,
        burst=8,
        setup=setup,
    )

    # The first entry is the rate set when the device was opened.
    assert [rate for rate, _delivered in device.rate_changes] == [RATE, new_rate]
    delivered_before = device.rate_changes[1][1]
    position = next(i for i, chunk in enumerate(chunks) if chunk["sample_rate"] == new_rate)
    last_old, first = chunks[position - 1], chunks[position]
    # The first chunk at the new rate holds only buffers delivered after the change.
    start = device.starts[delivered_before]
    np.testing.assert_array_equal(
        first["samples"].real, np.arange(start, start + len(first["samples"]))
    )
    # Its index skips every sample captured but not sent, and the loss reported with
    # them, so the recorder sees the gap.
    assert last_old["stream_start_sample"] + last_old["stream_sample_count"] < start
    assert first["stream_start_sample"] == start
    # The loss reported with a discarded buffer is counted, but not as the new chunk's.
    assert first["dropped_samples"] == 0
    stats = [message["stats"] for message in messages if message["type"] == "stats"]
    assert stats[-1]["dropped_samples"] == 100


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
def test_loss_reported_by_the_device_is_counted_for_every_buffer(monkeypatch, hf):
    # Only the last buffer of a chunk used to be looked at, so these were missed. Each
    # loss also gives up the partial chunk before it: buffers 0-1 at buffer 2, and
    # buffers 2-4 at buffer 5. The first chunk is buffers 5-8.
    chunks, messages, _device = _run_worker(
        monkeypatch, hf, dropped={0: 256, 2: 512, 5: 1024}, chunks=3
    )

    assert [chunk["dropped_samples"] for chunk in chunks] == [256 + 512 + 1024 + 512 + 768, 0, 0]
    stats = [message["stats"] for message in messages if message["type"] == "stats"]
    assert stats[-1]["dropped_samples"] == 3072


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
def test_loss_reported_with_a_buffer_the_queue_refused_is_still_counted(monkeypatch, hf):
    # Thirteen buffers arrive before the worker reads any; its queue holds twelve, so
    # the thirteenth is refused, and that is the one the device reports a loss with.
    chunks, messages, _device = _run_worker(monkeypatch, hf, dropped={12: 512}, burst=13)

    # The loss, and the refused buffer's own samples, show up with the next buffer
    # that is queued, in the fourth chunk.
    assert [chunk["dropped_samples"] for chunk in chunks] == [0, 0, 0, 512 + BUFFER]
    stats = [message["stats"] for message in messages if message["type"] == "stats"]
    assert stats[-1]["dropped_samples"] == 512 + BUFFER
    assert stats[-1]["queue_drops"] == 1


def _assert_chunks_follow_the_stream(chunks):
    """Each chunk is continuous, and its index is the stream position of its first sample."""
    previous_end = 0
    for chunk in chunks:
        first = int(chunk["samples"][0].real)
        count = chunk["stream_sample_count"]
        np.testing.assert_array_equal(chunk["samples"].real, np.arange(first, first + count))
        assert chunk["stream_start_sample"] == first
        # The hole before the chunk is the loss reported with it.
        assert chunk["dropped_samples"] == first - previous_end
        previous_end = first + count


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
@pytest.mark.parametrize(
    ("dropped", "burst"),
    [
        ({0: 100}, 1),
        ({2: 512}, 1),
        ({4: 300}, 1),
        ({2: 100, 3: 200, 9: 50}, 1),
        # Thirteen buffers at once: the queue holds twelve and refuses the last.
        ({}, 13),
        ({12: 512}, 13),
    ],
    ids=[
        "first-buffer",
        "mid-chunk",
        "chunk-boundary",
        "several",
        "refused-buffer",
        "refused-buffer-with-loss",
    ],
)
def test_every_chunk_starts_at_its_position_in_the_stream(monkeypatch, hf, dropped, burst):
    # Sample values are their position; keep them readable through the Airspy DC removal.
    monkeypatch.setattr(airspyworker, "_remove_dc_offset", lambda samples: samples)

    chunks, _messages, _device = _run_worker(monkeypatch, hf, dropped=dropped, burst=burst)

    _assert_chunks_follow_the_stream(chunks)
    assert sum(chunk["dropped_samples"] for chunk in chunks) > 0


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
def test_both_queues_get_the_same_chunk(monkeypatch, hf):
    # Sample values are their position. Keep them readable through the Airspy DC removal.
    monkeypatch.setattr(airspyworker, "_remove_dc_offset", lambda samples: samples.copy())
    frames = ChunkSink(lambda _count: None)

    chunks, _messages, _device = _run_worker(monkeypatch, hf, fft_sink=frames)

    assert len(frames.chunks) == len(chunks) == 4
    assert all(frame["samples"] is chunk["samples"] for frame, chunk in zip(frames.chunks, chunks))
    _assert_chunks_follow_the_stream(chunks)


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
def test_a_buffer_that_cannot_be_converted_leaves_a_hole(monkeypatch, hf):
    monkeypatch.setattr(airspyworker, "_remove_dc_offset", lambda samples: samples)
    as_array = np.ctypeslib.as_array
    converted = []

    def as_array_failing_on_the_third_buffer(*args, **kwargs):
        converted.append(1)
        if len(converted) == 3:
            raise ValueError("unreadable buffer")
        return as_array(*args, **kwargs)

    monkeypatch.setattr(np.ctypeslib, "as_array", as_array_failing_on_the_third_buffer)

    chunks, messages, _device = _run_worker(monkeypatch, hf)

    _assert_chunks_follow_the_stream(chunks)
    # Buffer 2 is lost, and buffers 0 and 1 before it cannot fill a chunk.
    assert chunks[0]["stream_start_sample"] == 3 * BUFFER
    stats = [message["stats"] for message in messages if message["type"] == "stats"]
    assert stats[-1]["dropped_samples"] == 3 * BUFFER
    assert stats[-1]["queue_drops"] == 1


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
def test_an_fft_size_change_keeps_the_samples_already_received(monkeypatch, hf):
    monkeypatch.setattr(airspyworker, "_remove_dc_offset", lambda samples: samples)

    def setup(device):
        # 384-sample buffers leave part of a chunk waiting when the size changes.
        device.buffer = 384

    chunks, messages, _device = _run_worker(
        monkeypatch, hf, updates={1: {"fft_size": 2048}}, chunks=3, setup=setup
    )

    assert [chunk["stream_sample_count"] for chunk in chunks] == [1024, 2048, 2048]
    # Nothing is lost: the chunks follow one another with no hole.
    _assert_chunks_follow_the_stream(chunks)
    assert chunks[-1]["stream_start_sample"] == 1024 + 2048
    stats = [message["stats"] for message in messages if message["type"] == "stats"]
    assert stats[-1]["dropped_samples"] == 0


@pytest.mark.parametrize("hf", [False, True], ids=["airspy", "airspyhf"])
@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), float("-inf")])
def test_frequency_that_is_not_a_number_is_refused_and_streaming_continues(
    monkeypatch, hf, frequency
):
    chunks, messages, device = _run_worker(
        monkeypatch, hf, updates={1: {"center_freq": frequency}, 3: {"center_freq": 145.8e6}}
    )

    assert device.tuned == [START_HZ, 145_800_000]
    errors = [message["message"] for message in messages if message["type"] == "error"]
    assert len(errors) == 1 and "is not a frequency" in errors[0]
    assert [chunk["center_freq"] for chunk in chunks] == [START_HZ, START_HZ, START_HZ, 145.8e6]


@pytest.mark.parametrize("device_class", [airspynative.AirspyDevice, airspynative.AirspyhfDevice])
@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), float("-inf")])
def test_native_device_refuses_a_frequency_that_is_not_a_number(
    monkeypatch, device_class, frequency
):
    calls = []
    library = SimpleNamespace(
        airspy_set_freq=lambda *args: calls.append(args) or 0,
        airspyhf_set_freq=lambda *args: calls.append(args) or 0,
    )
    monkeypatch.setattr(airspynative, "_get_airspy_lib", lambda: library)
    monkeypatch.setattr(airspynative, "_get_airspyhf_lib", lambda: library)

    device = device_class(ctypes.c_void_p(1))

    with pytest.raises(AirspyNativeError, match="is not a frequency"):
        device.set_frequency(frequency)

    assert calls == []


@pytest.mark.parametrize("device_class", [airspynative.AirspyDevice, airspynative.AirspyhfDevice])
@pytest.mark.parametrize("frequency", [9e12, -5e6, 2**32])
def test_native_device_refuses_a_frequency_that_would_wrap(monkeypatch, device_class, frequency):
    calls = []
    library = SimpleNamespace(
        airspy_set_freq=lambda *args: calls.append(args) or 0,
        airspyhf_set_freq=lambda *args: calls.append(args) or 0,
    )
    monkeypatch.setattr(airspynative, "_get_airspy_lib", lambda: library)
    monkeypatch.setattr(airspynative, "_get_airspyhf_lib", lambda: library)
    device = device_class(ctypes.c_void_p(1))

    with pytest.raises(AirspyNativeError, match="is outside 0 to 4294967295 Hz"):
        device.set_frequency(frequency)

    # Nothing reached the library, and a frequency that fits still does.
    assert calls == []
    device.set_frequency(145.8e6)
    assert [argument.value for _handle, argument in calls] == [145_800_000]
