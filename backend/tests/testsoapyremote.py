import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

# The remote transport hands samples over in pieces of this size, unrelated to the chunk size.
PIECE = 714


def _run_remote_worker(
    monkeypatch, on_read, initial=None, set_frequency=None, on_setup=None, on_activate=None
):
    """Run the remote worker against a fake device that streams a sample counter.

    `on_read(count, configs, stopped)` is called before each read. `set_frequency(value)`
    may raise to refuse a tune. `on_setup(count)` may raise to refuse the count-th stream
    setup, and `on_activate(count)` may raise or return an error code for the count-th
    activation. Returns the demodulator chunks, the worker's messages and the ordered
    event log.
    """
    worker = importlib.import_module("workers.soapysdrremoteworker")
    stopped = threading.Event()
    configs, messages, demod_queue = queue.Queue(), queue.Queue(), queue.Queue()
    events, closed, reads = [], [], []
    position = [0]
    setups, activations = [], []

    def setup_stream(_direction, _format, channels, args):
        setups.append(1)
        if on_setup is not None:
            on_setup(len(setups))
        stream = object()
        events.append(("open", list(channels), dict(args)))
        return stream

    def activate_stream(_stream):
        activations.append(1)
        return on_activate(len(activations)) if on_activate is not None else 0

    def close_stream(stream):
        closed.append(stream)
        events.append(("close",))

    def read(stream, buffers, count, **_kwargs):
        reads.append(1)
        on_read(len(reads), configs, stopped)
        if len(reads) >= 200:
            # Bound the test: a worker that keeps failing must fail, not hang.
            stopped.set()
        # Reading a closed stream is a use of a released native handle.
        assert stream is not None and stream not in closed
        # Like the driver: return at most one piece and keep the rest for the next read.
        taken = min(count, PIECE)
        buffers[0][:taken] = np.arange(position[0], position[0] + taken)
        position[0] += taken
        return SimpleNamespace(ret=taken)

    receiver = Mock()
    receiver.rate = 15e3
    receiver.frequency = 0.0

    def tune_device(_direction, _channel, value):
        if set_frequency is not None:
            set_frequency(value)
        receiver.frequency = value

    def set_rate(_direction, _channel, rate):
        events.append(("rate", rate))
        receiver.rate = rate

    receiver.setSampleRate = set_rate
    receiver.getSampleRate = lambda *_args: receiver.rate
    receiver.setFrequency = tune_device
    receiver.getFrequency = lambda *_args: receiver.frequency
    receiver.getDriverKey = lambda: "remote"
    receiver.getHardwareKey = lambda: "HackRF One"
    receiver.getSettingInfo = lambda: []
    receiver.getGain = lambda *_args: 20
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.getStreamMTU = lambda _stream: PIECE
    receiver.setupStream = setup_stream
    receiver.activateStream = activate_stream
    receiver.closeStream = close_stream
    receiver.readStream = read
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "ERROR")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: events.append(("sleep", seconds)))
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    # Keep the counter values intact so the published stream can be checked.
    monkeypatch.setattr(worker, "remove_dc_offset", lambda samples: samples)
    # 15 kS/s with a 1024-point FFT gives 1024-sample chunks.
    configs.put(
        {
            "sdr_id": "radio",
            "driver": "hackrf",
            "host": "sdr.example",
            "sample_rate": 15e3,
            "center_freq": 100e6,
            "fft_size": 1024,
            **(initial or {}),
        }
    )

    worker.soapysdr_remote_worker_process(configs, messages, stopped, None, demod_queue)

    return list(demod_queue.queue), list(messages.queue), events


def test_remote_worker_publishes_every_sample_when_reads_do_not_fit_the_chunk(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, _configs, stopped):
        # Two reads fill a chunk (714 + 310); stop once four chunks are complete.
        if count == 9:
            stopped.set()

    chunks, messages, _events = _run_remote_worker(monkeypatch, on_read)

    assert len(chunks) == 4
    published = np.concatenate([chunk["samples"] for chunk in chunks])
    # The counter has no holes: nothing was dropped at the chunk boundaries.
    assert np.array_equal(published.real, np.arange(4 * 1024))
    assert not [item for item in messages if item["type"] == "error"]


@pytest.mark.parametrize(
    "update, tuned_hz, chunk_field, chunk_value",
    [
        ({"center_freq": 200e6}, 200e6, "center_freq", 200e6),
        ({"offset_freq": 5000}, 100e6 + 5000, "offset_freq_hz", 5000),
    ],
)
def test_remote_worker_reopens_the_stream_after_a_refused_retune_and_retries_it(
    monkeypatch, update, tuned_hz, chunk_field, chunk_value
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def tune(value):
        tune_requests.append(value)
        # The first retune is refused by the device; the startup tune and the retry work.
        if len(tune_requests) == 2:
            raise RuntimeError("tune refused")

    def on_read(count, configs, stopped):
        # Each chunk takes two reads. The same request is sent during the first chunk
        # (refused before the second) and again during the second (retried before the third).
        if count in (1, 3):
            configs.put(dict(update))
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(monkeypatch, on_read, set_frequency=tune)

    assert tune_requests == [100e6, tuned_hz, tuned_hz]
    # Each close is followed by an open, including the one around the refused tune;
    # the final close is the shutdown. Reads of a closed stream fail in the fake.
    stream_events = [event[0] for event in events if event[0] in ("open", "close")]
    assert stream_events == ["open", "close", "open", "close", "open", "close"]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    # Chunks keep the old tuning after the refusal and carry the new one after the retry.
    values = [chunk[chunk_field] for chunk in chunks]
    assert len(values) == 4
    assert values[1] != chunk_value
    assert values[-1] == chunk_value


def _retune_then_change_gain(count, configs, stopped):
    # Each chunk takes two reads. Retune during the first chunk, then send an
    # unrelated change, which must not tune the device back.
    if count == 1:
        configs.put({"center_freq": 200e6})
    elif count == 3:
        configs.put({"gain": 30})
    elif count == 8:
        stopped.set()


def test_remote_worker_keeps_an_accepted_tune_when_reopening_the_stream_fails(monkeypatch):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def refuse_second_setup(count):
        # The reopen right after the accepted tune fails; the next attempt works.
        if count == 2:
            raise RuntimeError("stream setup refused")

    chunks, messages, events = _run_remote_worker(
        monkeypatch,
        _retune_then_change_gain,
        set_frequency=tune_requests.append,
        on_setup=refuse_second_setup,
    )

    assert tune_requests == [100e6, 200e6]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    # The device retuned, so the recovered stream is labelled with the new frequency.
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 200e6, 200e6, 200e6]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 200e6, 200e6, 200e6]


def test_remote_worker_keeps_an_accepted_rate_when_reopening_the_stream_fails(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        # Change the rate during the first chunk, then send an unrelated change,
        # which must not set the device back to the old rate.
        if count == 1:
            configs.put({"sample_rate": 30e3})
        elif count == 4:
            configs.put({"gain": 30})
        elif count == 12:
            stopped.set()

    def refuse_second_setup(count):
        # The reopen right after the accepted rate change fails; the next attempt works.
        if count == 2:
            raise RuntimeError("stream setup refused")

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, on_setup=refuse_second_setup
    )

    # Once the change is made, nothing sets the old rate again.
    rates = [event[1] for event in events if event[0] == "rate"]
    assert rates[rates.index(30e3) :] == [30e3]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    assert chunks[-1]["sample_rate"] == 30e3


@pytest.mark.parametrize(
    "update", [{"center_freq": 200e6}, {"offset_freq": 5000}], ids=["center", "offset"]
)
def test_remote_worker_publishes_the_receiver_status_after_a_successful_retune(monkeypatch, update):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put(dict(update))
        elif count == 6:
            stopped.set()

    _chunks, messages, _events = _run_remote_worker(monkeypatch, on_read)

    types = [item["type"] for item in messages]
    assert "config-failed" not in types
    # One status at startup and one for the retune.
    assert types.count("receiver") == 2


def _return_error_code(count):
    return -1 if count == 2 else 0


def _raise_error(count):
    if count == 2:
        raise RuntimeError("activation refused")
    return 0


@pytest.mark.parametrize("on_activate", [_return_error_code, _raise_error])
def test_remote_worker_closes_a_stream_that_fails_to_activate_and_opens_another(
    monkeypatch, on_activate
):
    pytest.importorskip("SoapySDR")

    chunks, messages, events = _run_remote_worker(
        monkeypatch, _retune_then_change_gain, on_activate=on_activate
    )

    # Startup, the pause for the tune, the stream that failed to activate and was
    # closed again, the one that replaced it, and the shutdown. The fake refuses a
    # read from a closed stream, so the failed one was never read.
    stream_events = [event[0] for event in events if event[0] in ("open", "close")]
    assert stream_events == ["open", "close", "open", "close", "open", "close"]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 200e6, 200e6, 200e6]


def test_remote_worker_streams_the_configured_channel(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 0})
        elif count == 6:
            stopped.set()

    _chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, initial={"channel": 1, "stream_protocol": "tcp"}
    )

    # Opened on channel 1, then reopened on channel 0, with the transport kept.
    transport = {"remote:prot": "tcp"}
    assert [event for event in events if event[0] == "open"] == [
        ("open", [1], transport),
        ("open", [0], transport),
    ]
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_remote_worker_closes_the_stream_before_the_shutdown_pause(monkeypatch):
    pytest.importorskip("SoapySDR")

    _chunks, _messages, events = _run_remote_worker(
        monkeypatch, lambda _count, _configs, stopped: stopped.set()
    )

    # The device must not keep streaming, unread, through the pause.
    assert events.index(("close",)) < events.index(("sleep", 0.5))
