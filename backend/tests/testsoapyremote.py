import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

pytestmark = pytest.mark.unit

# The remote transport hands samples over in pieces of this size, unrelated to the chunk size.
PIECE = 714


def _run_remote_worker(
    monkeypatch,
    on_read,
    initial=None,
    set_frequency=None,
    on_setup=None,
    on_activate=None,
    on_deactivate=None,
    on_close=None,
    tuning_range=(0.0, 6e9),
    configure_receiver=None,
    rate_error=0.0,
    refuse_first_rate=None,
    fail_first_rate_readback=None,
    fft_queue=None,
    dc_removal=None,
):
    """Run the remote worker against a fake device that streams a sample counter.

    `on_read(count, configs, stopped)` is called before each read. `set_frequency(value)`
    may raise to refuse a tune or return False to ignore it silently. `on_setup(count)`
    may raise to refuse the count-th stream setup, and `on_activate(count)` may raise or
    return an error code for the count-th activation. Stop and close callbacks can refuse
    cleanup before it takes effect. `configure_receiver(receiver, channel_state)` may
    replace parts of the fake device.
    `fail_first_rate_readback` raises once after that sample rate is accepted.
    `fft_queue` receives the waterfall chunks. `dc_removal` replaces the stand-in for
    the worker's DC removal. Returns the demodulator chunks, worker messages and ordered
    event log.
    """
    worker = importlib.import_module("workers.soapysdrremoteworker")
    stopped = threading.Event()
    configs, messages, demod_queue = queue.Queue(), queue.Queue(), queue.Queue()
    events, closed, reads = [], [], []
    position = [0]
    setups, activations, deactivations, closures = [], [], [], []
    streams, live, active, channel_states = {}, set(), set(), {}

    def channel_state(channel):
        # Every channel starts with independent defaults. Switching streams must
        # configure those defaults before claiming the previous channel's tuning.
        return channel_states.setdefault(
            channel,
            {
                "sample_rate": 30e3,
                "frequency": 90e6,
                "gain": 0,
                "agc": True,
                "antenna": "DEFAULT",
                "ppm_error": 0,
            },
        )

    def setup_stream(_direction, _format, channels, args):
        setups.append(1)
        if on_setup is not None:
            on_setup(len(setups))
        if live:
            if len(setups) >= 6:
                stopped.set()
            raise RuntimeError("device permits only one allocated stream")
        stream = object()
        streams[stream] = channels[0] if channels else 0
        live.add(stream)
        events.append(("open", list(channels), dict(args)))
        return stream

    def activate_stream(stream):
        activations.append(1)
        code = on_activate(len(activations)) if on_activate is not None else 0
        if code == 0:
            active.add(stream)
        return code

    def deactivate_stream(stream):
        deactivations.append(1)
        if on_deactivate is not None:
            on_deactivate(len(deactivations))
        active.discard(stream)

    def close_stream(stream):
        closures.append(1)
        if on_close is not None:
            on_close(len(closures))
        active.discard(stream)
        live.remove(stream)
        closed.append(stream)
        events.append(("close",))

    def read(stream, buffers, count, **_kwargs):
        reads.append(1)
        on_read(len(reads), configs, stopped)
        if len(reads) >= 200:
            # Bound the test: a worker that keeps failing must fail, not hang.
            stopped.set()
        # Reading a closed stream is a use of a released native handle.
        assert stream is not None and stream in live and stream in active
        channel = streams[stream]
        events.append(("read", channel, dict(channel_state(channel))))
        # Like the driver: return at most one piece and keep the rest for the next read.
        taken = min(count, PIECE)
        buffers[0][:taken] = np.arange(position[0], position[0] + taken)
        position[0] += taken
        return SimpleNamespace(ret=taken)

    receiver = Mock()

    def tune_device(_direction, channel, value):
        if set_frequency is None or set_frequency(value) is not False:
            channel_state(channel)["frequency"] = value

    def set_rate(_direction, channel, rate):
        events.append(("rate", rate))
        if rate == refuse_first_rate and events.count(("rate", rate)) == 1:
            raise RuntimeError("rate refused")
        channel_state(channel)["sample_rate"] = rate

    def set_gain(_direction, channel, *args):
        key = "gain" if len(args) == 1 else args[0]
        channel_state(channel)[key] = args[-1]

    def set_gain_mode(_direction, channel, enabled):
        channel_state(channel)["agc"] = enabled

    def set_antenna(_direction, channel, name):
        channel_state(channel)["antenna"] = name

    def set_correction(_direction, channel, value):
        channel_state(channel)["ppm_error"] = value

    receiver.setSampleRate = set_rate
    readback_failed = False

    def read_rate(_direction, channel):
        nonlocal readback_failed
        rate = channel_state(channel)["sample_rate"]
        if rate == fail_first_rate_readback and not readback_failed:
            readback_failed = True
            raise RuntimeError("rate readback failed")
        # `rate_error` models a device that reports a rate slightly off the request.
        return rate - rate_error

    receiver.getSampleRate = read_rate
    receiver.setFrequency = tune_device
    receiver.getFrequency = lambda _direction, channel: channel_state(channel)["frequency"]
    ranges = []
    if tuning_range is not None:
        low, high = tuning_range
        ranges = [SimpleNamespace(minimum=lambda: low, maximum=lambda: high)]
    receiver.getFrequencyRange = lambda *_args: ranges
    receiver.getDriverKey = lambda: "remote"
    receiver.getHardwareKey = lambda: "HackRF One"
    receiver.getSettingInfo = lambda: []
    receiver.setGain = set_gain
    receiver.getGain = lambda _direction, channel: channel_state(channel)["gain"]
    receiver.listGains = lambda *_args: []
    receiver.setGainMode = set_gain_mode
    receiver.getGainMode = lambda _direction, channel: channel_state(channel)["agc"]
    receiver.setAntenna = set_antenna
    receiver.getAntenna = lambda _direction, channel: channel_state(channel)["antenna"]
    receiver.setFrequencyCorrection = set_correction
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.getStreamMTU = lambda _stream: PIECE
    receiver.setupStream = setup_stream
    receiver.activateStream = activate_stream
    receiver.deactivateStream = deactivate_stream
    receiver.closeStream = close_stream
    receiver.readStream = read
    if configure_receiver is not None:
        configure_receiver(receiver, channel_state)
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "ERROR")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: events.append(("sleep", seconds)))
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    # Keep the counter values intact so the published stream can be checked. Like the
    # real one, the stand-in returns a new array.
    monkeypatch.setattr(worker, "remove_dc_offset", dc_removal or (lambda samples: samples.copy()))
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

    worker.soapysdr_remote_worker_process(configs, messages, stopped, fft_queue, demod_queue)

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


def _record_reads(buffers_read, squared=False):
    """Return a `configure_receiver` that notes the buffer each read goes into.

    With `squared`, each sample is the square of its position instead.
    """

    def configure_receiver(receiver, _channel_state):
        read = receiver.readStream

        def recorded(stream, buffers, count, **kwargs):
            buffers_read.append(buffers[0].base)
            result = read(stream, buffers, count, **kwargs)
            if squared:
                buffers[0][: result.ret] **= 2
            return result

        receiver.readStream = recorded

    return configure_receiver


def test_remote_worker_reads_into_one_buffer_and_both_queues_share_each_chunk(monkeypatch):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module("workers.soapysdrremoteworker")
    buffers_read = []

    def on_read(count, _configs, stopped):
        # Two reads fill a chunk (714 + 310). Stop once three chunks are complete.
        if count == 6:
            stopped.set()

    fft_queue = queue.Queue()
    chunks, messages, _events = _run_remote_worker(
        monkeypatch,
        on_read,
        # Squares keep their shape through DC removal, so each chunk differs from the next.
        configure_receiver=_record_reads(buffers_read, squared=True),
        fft_queue=fft_queue,
        dc_removal=worker.remove_dc_offset,
    )
    frames = list(fft_queue.queue)

    assert len(chunks) == len(frames) == 3
    assert len(buffers_read) == 6
    assert all(buffer is buffers_read[0] for buffer in buffers_read)
    for index, (chunk, frame) in enumerate(zip(chunks, frames)):
        # One array serves both queues, and the reads after it left it as it was published.
        assert chunk["samples"] is frame["samples"]
        squares = (np.arange(index * 1024, (index + 1) * 1024) ** 2).astype(np.complex64)
        assert np.array_equal(chunk["samples"], worker.remove_dc_offset(squares))
    assert not [item for item in messages if item["type"] == "error"]


def test_remote_worker_reads_into_a_new_buffer_when_the_chunk_size_changes(monkeypatch):
    pytest.importorskip("SoapySDR")
    buffers_read = []

    def larger_fft_after_one_chunk(count, configs, stopped):
        if count == 2:
            configs.put({"fft_size": 2048})
        # One chunk of 1024 (714 + 310), then two of 2048 (714 + 714 + 620 each).
        if count == 8:
            stopped.set()

    chunks, messages, _events = _run_remote_worker(
        monkeypatch, larger_fft_after_one_chunk, configure_receiver=_record_reads(buffers_read)
    )

    assert [len(chunk["samples"]) for chunk in chunks] == [1024, 2048, 2048]
    published = np.concatenate([chunk["samples"] for chunk in chunks])
    assert np.array_equal(published.real, np.arange(5 * 1024))
    assert [len(buffer) for buffer in buffers_read] == [1024] * 2 + [2048] * 6
    assert buffers_read[0] is buffers_read[1]
    assert all(buffer is buffers_read[2] for buffer in buffers_read[2:])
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


@pytest.mark.parametrize("operation", ["retune", "channel", "shutdown"])
def test_deactivation_failure_still_closes_the_handle(monkeypatch, operation):
    pytest.importorskip("SoapySDR")

    def refuse_first_stop(count):
        if count == 1:
            raise RuntimeError("transient deactivation failure")

    def on_read(count, configs, stopped):
        if operation == "shutdown":
            stopped.set()
        elif count == 1:
            configs.put({"center_freq": 200e6} if operation == "retune" else {"channel": 1})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, on_deactivate=refuse_first_stop
    )

    assert not [item for item in messages if item["type"] in ("error", "config-failed")]
    stream_events = [event[0] for event in events if event[0] in ("open", "close")]
    assert stream_events == (
        ["open", "close"] if operation == "shutdown" else ["open", "close", "open", "close"]
    )
    assert events.index(("close",)) < events.index(("sleep", 0.5))
    if operation != "shutdown":
        assert len(chunks) == 4
        assert chunks[-1]["center_freq"] == (200e6 if operation == "retune" else 100e6)


def test_transient_close_failure_is_retried_before_opening_a_replacement(monkeypatch):
    pytest.importorskip("SoapySDR")

    def refuse_first_close(count):
        if count == 1:
            raise RuntimeError("transient close failure")

    def on_read(count, configs, stopped):
        if count in (1, 3):
            configs.put({"center_freq": 200e6})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(monkeypatch, on_read, on_close=refuse_first_close)

    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 100e6, 200e6, 200e6]
    stream_events = [event[0] for event in events if event[0] in ("open", "close")]
    assert stream_events == ["open", "close", "open", "close", "open", "close"]


def test_switching_independent_channels_applies_settings_before_capture(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 1})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch,
        on_read,
        initial={
            "channel": 0,
            "gain": 30,
            "antenna": "RX",
            "soapy_agc": False,
            "ppm_error": 2.5,
            "sdr_settings": {"gains": {"LNA": 12}},
        },
    )

    # Channel 1 starts at 90 MHz / 30 kS/s with AGC enabled and zero gain.
    # Each real read must agree with the 100 MHz / 15 kS/s chunk metadata.
    captures = [event[2] for event in events if event[0] == "read" and event[1] == 1]
    assert captures
    for state in captures:
        assert state == {
            "frequency": 100e6,
            "sample_rate": 15e3,
            "gain": 30,
            "agc": False,
            "antenna": "RX",
            "ppm_error": 2.5,
            "LNA": 12,
        }
    assert all(chunk["center_freq"] == chunk["rf_center_freq_hz"] == 100e6 for chunk in chunks)
    assert all(chunk["sample_rate"] == 15e3 for chunk in chunks)
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_failed_channel_tune_preserves_the_new_channels_measured_state(monkeypatch):
    pytest.importorskip("SoapySDR")
    tunes = []

    def refuse_channel_tune(value):
        tunes.append(value)
        if len(tunes) == 2:
            raise RuntimeError("channel tune refused")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 1})
        elif count == 3:
            configs.put({"gain": 30})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, initial={"channel": 0}, set_frequency=refuse_channel_tune
    )

    # The refused tune leaves channel 1 at 90 MHz. An unrelated update retries
    # the requested tuning on that channel, without selecting channel 0 again.
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 90e6, 100e6, 100e6]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 90e6, 100e6, 100e6]
    assert [event[1] for event in events if event[0] == "open"] == [[0], [1], [1]]
    last_capture = [event[2] for event in events if event[0] == "read"][-1]
    assert last_capture["gain"] == 30
    assert last_capture["agc"] is False
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]


def _device_frequencies(events):
    """The frequency the device was on at each read."""
    return [event[2]["frequency"] for event in events if event[0] == "read"]


@pytest.mark.parametrize(
    "update, tuning_range",
    [
        ({"center_freq": 9e12}, (0.0, 6e9)),
        ({"center_freq": -5e6}, (0.0, 6e9)),
        ({"offset_freq": int(7e9)}, (0.0, 6e9)),
        # Negative frequencies are refused even when the device reports no range.
        ({"center_freq": -5e6}, None),
    ],
)
def test_remote_worker_rejects_a_frequency_outside_the_device_range(
    monkeypatch, update, tuning_range
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put(dict(update))
        elif count == 6:
            stopped.set()

    chunks, messages, _events = _run_remote_worker(
        monkeypatch, on_read, set_frequency=tune_requests.append, tuning_range=tuning_range
    )

    # The server is never asked for the impossible frequency and the tuning is kept.
    assert tune_requests == [100e6]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert {(chunk["center_freq"], chunk["offset_freq_hz"]) for chunk in chunks} == {(100e6, 0)}


def test_remote_worker_tunes_below_the_reported_minimum(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 7e6})
        elif count == 6:
            stopped.set()

    chunks, messages, events = _run_remote_worker(monkeypatch, on_read, tuning_range=(24e6, 1.7e9))

    assert _device_frequencies(events)[-1] == 7e6
    assert chunks[-1]["center_freq"] == 7e6
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_remote_worker_rejects_a_tune_the_device_silently_ignored(monkeypatch):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def tune(value):
        tune_requests.append(value)
        # The device keeps its old frequency for the second request without raising.
        return len(tune_requests) != 2

    def on_read(count, configs, stopped):
        if count in (1, 3):
            configs.put({"center_freq": 200e6})
        elif count == 8:
            stopped.set()

    chunks, messages, _events = _run_remote_worker(monkeypatch, on_read, set_frequency=tune)

    assert tune_requests == [100e6, 200e6, 200e6]
    assert [item["type"] for item in messages].count("config-failed") == 1
    # The old tuning is kept after the ignored request, and the retry takes effect.
    values = [chunk["center_freq"] for chunk in chunks]
    assert values[1] == 100e6
    assert values[-1] == 200e6


def test_remote_worker_fails_to_start_on_a_frequency_outside_the_device_range(monkeypatch):
    pytest.importorskip("SoapySDR")

    chunks, messages, _events = _run_remote_worker(
        monkeypatch,
        lambda _count, _configs, stopped: stopped.set(),
        initial={"center_freq": 9e12},
    )

    assert not chunks
    errors = [item["message"] for item in messages if item["type"] == "error"]
    assert len(errors) == 1
    assert "outside the device's tuning range" in errors[0]


@pytest.mark.parametrize("update", [{"center_freq": 200e6}, {"offset_freq": int(100e6)}])
@pytest.mark.parametrize("failure", ["clamp", "setter-raises", "readback-raises", "readback-nan"])
def test_remote_worker_restores_hardware_before_resuming_a_rejected_tune(
    monkeypatch, update, failure
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def configure(receiver, channel_state):
        def tune(_direction, channel, value):
            tune_requests.append(value)
            # The device lands 1 MHz off the 200 MHz it was asked for.
            channel_state(channel)["frequency"] = 201e6 if value == 200e6 else value
            if value == 200e6 and failure == "setter-raises":
                raise RuntimeError("Setter failed after moving the tuner")

        def read_frequency(_direction, channel):
            frequency = channel_state(channel)["frequency"]
            if frequency == 201e6 and failure == "readback-raises":
                raise RuntimeError("Readback temporarily unavailable")
            if frequency == 201e6 and failure == "readback-nan":
                return float("nan")
            return frequency

        receiver.setFrequency = tune
        receiver.getFrequency = read_frequency

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({**update, "config_revision": 1})
        elif count == 3:
            # A later valid request must still work after restoring the old tuning.
            configs.put({"center_freq": 300e6, "config_revision": 2})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, configure_receiver=configure
    )

    assert tune_requests == [100e6, 200e6, 100e6, 300e6]
    # No read saw the frequency the device was left on by the rejected tune.
    assert _device_frequencies(events) == [100e6] * 4 + [300e6] * 4
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 100e6, 300e6, 300e6]
    failures = [item for item in messages if item["type"] == "config-failed"]
    assert len(failures) == 1
    assert failures[0]["config_revision"] == 1
    assert failures[0]["measured_config"] == {
        "center_freq": 100e6,
        "offset_freq": 0,
        "channel": 0,
        "sample_rate": 15e3,
    }
    assert failures[0]["receiver_status"]["frequency_hz"] == 100e6
    assert not [item for item in messages if item["type"] == "error"]


@pytest.mark.parametrize("failure", ["setter-raises", "ignored", "readback-raises"])
def test_remote_worker_stops_without_reopening_rx_when_restoration_cannot_be_verified(
    monkeypatch, failure
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def configure(receiver, channel_state):
        def tune(_direction, channel, value):
            tune_requests.append(value)
            if value == 200e6:
                channel_state(channel)["frequency"] = 201e6
            elif len(tune_requests) == 3:
                if failure == "setter-raises":
                    raise RuntimeError("Restore failed")
                if failure != "ignored":
                    channel_state(channel)["frequency"] = value
            else:
                channel_state(channel)["frequency"] = value

        def read_frequency(_direction, channel):
            if len(tune_requests) == 3 and failure == "readback-raises":
                raise RuntimeError("Cannot verify restored frequency")
            return channel_state(channel)["frequency"]

        receiver.setFrequency = tune
        receiver.getFrequency = read_frequency

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 200e6})
        elif count >= 6:
            # Bound the test: a worker that kept streaming must fail, not hang.
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, configure_receiver=configure
    )

    assert tune_requests == [100e6, 200e6, 100e6]
    assert len(chunks) == 1
    assert len([event for event in events if event[0] == "open"]) == 1
    errors = [item["message"] for item in messages if item["type"] == "error"]
    assert len(errors) == 1
    assert "could not restore the previous tuning" in errors[0]
    assert messages[-1]["type"] == "terminated"


def test_remote_worker_keeps_logical_settings_and_measured_rounding_after_restoration(
    monkeypatch,
):
    pytest.importorskip("SoapySDR")

    def configure(receiver, channel_state):
        def tune(_direction, channel, value):
            # The device rounds every tune by 25 Hz and lands 1 MHz off 300 MHz.
            channel_state(channel)["frequency"] = 301e6 if value == 300e6 else value + 25

        receiver.setFrequency = tune

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"offset_freq": int(200e6)})
        elif count == 6:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, configure_receiver=configure
    )

    assert _device_frequencies(events)[-1] == 100000050
    assert chunks[-1]["rf_center_freq_hz"] == 100000050
    assert chunks[-1]["center_freq"] == 100e6
    assert chunks[-1]["offset_freq_hz"] == 0
    failure = next(item for item in messages if item["type"] == "config-failed")
    assert failure["measured_config"]["center_freq"] == 100e6
    assert failure["measured_config"]["offset_freq"] == 0
    assert failure["receiver_status"]["frequency_hz"] == 100000050


@pytest.mark.parametrize("reopen_fails", [False, True])
def test_remote_worker_tunes_the_final_center_and_offset_together(monkeypatch, reopen_fails):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            # The final RF target is 1 GHz. The intermediate 2 GHz is out of range.
            configs.put({"center_freq": 2e9, "offset_freq": -int(1e9)})
        elif count == 3:
            configs.put({"gain": 30})
        elif count == 8:
            stopped.set()

    def on_setup(count):
        if count == 2 and reopen_fails:
            raise RuntimeError("Temporary stream setup failure")

    chunks, messages, events = _run_remote_worker(
        monkeypatch,
        on_read,
        set_frequency=tune_requests.append,
        tuning_range=(0, 1.7e9),
        on_setup=on_setup,
    )

    assert tune_requests == [100e6, 1e9]
    assert _device_frequencies(events)[-1] == 1e9
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 2e9, 2e9, 2e9]
    assert [chunk["offset_freq_hz"] for chunk in chunks] == [0, -1e9, -1e9, -1e9]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 1e9, 1e9, 1e9]
    assert [item["type"] for item in messages].count("config-failed") == int(reopen_fails)
    assert not [item for item in messages if item["type"] == "error"]


def test_remote_worker_updates_logical_settings_when_the_combined_rf_target_is_unchanged(
    monkeypatch,
):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 200e6, "offset_freq": -int(100e6)})
        elif count == 6:
            stopped.set()

    chunks, messages, events = _run_remote_worker(monkeypatch, on_read)

    assert _device_frequencies(events)[-1] == 100e6
    assert chunks[-1]["center_freq"] == 200e6
    assert chunks[-1]["offset_freq_hz"] == -100e6
    assert chunks[-1]["rf_center_freq_hz"] == 100e6
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), -float("inf")])
def test_remote_worker_does_not_send_nonfinite_frequencies_to_the_server(monkeypatch, frequency):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": frequency})
        elif count == 6:
            stopped.set()

    chunks, messages, _events = _run_remote_worker(
        monkeypatch, on_read, set_frequency=tune_requests.append
    )

    assert tune_requests == [100e6]
    assert {chunk["center_freq"] for chunk in chunks} == {100e6}
    assert [item["type"] for item in messages].count("config-failed") == 1


def test_remote_worker_tunes_a_new_channel_that_already_reports_the_requested_frequency(
    monkeypatch,
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def configure(_receiver, channel_state):
        channel_state(1)["frequency"] = 100e6

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 1})
        elif count == 6:
            stopped.set()

    _chunks, messages, _events = _run_remote_worker(
        monkeypatch,
        on_read,
        initial={"channel": 0},
        set_frequency=tune_requests.append,
        configure_receiver=configure,
    )

    # A channel switch applies the complete setup, and the tune is checked like any other.
    assert tune_requests == [100e6, 100e6]
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def _rates_while_streaming(events):
    """The rates requested after the stream first opened."""
    first_open = next(index for index, event in enumerate(events) if event[0] == "open")
    return [event[1] for event in events[first_open:] if event[0] == "rate"]


@pytest.mark.parametrize(
    "updates, rate_changes",
    [
        # Another setting changes and the rate is the one already requested.
        ([{"gain": 30}], []),
        ([{"sample_rate": 15e3, "gain": 30}], []),
        # A real rate change is applied once, and the new rate is the one remembered.
        ([{"sample_rate": 30e3}], [30e3]),
        ([{"sample_rate": 30e3}, {"gain": 30}], [30e3]),
    ],
)
def test_remote_worker_restarts_the_stream_only_for_a_new_sample_rate(
    monkeypatch, updates, rate_changes
):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        # A chunk takes at least two reads. Updates sent on odd reads arrive one at a time.
        if count % 2 == 1 and count // 2 < len(updates):
            configs.put(dict(updates[count // 2]))
        elif count == 2 * len(updates) + 4:
            stopped.set()

    # The fake reports a rate a fraction of a hertz below the one requested.
    _chunks, messages, events = _run_remote_worker(monkeypatch, on_read, rate_error=0.0075)

    assert _rates_while_streaming(events) == rate_changes
    # The stream is opened, and the filter applied, when starting and once per rate change.
    assert len([event for event in events if event[0] == "open"]) == 1 + len(rate_changes)
    assert [item["type"] for item in messages].count("bandwidth") == 1 + len(rate_changes)
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_remote_worker_tries_a_refused_sample_rate_again_when_it_is_sent_again(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count in (1, 3):
            configs.put({"sample_rate": 30e3})
        elif count == 8:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, rate_error=0.0075, refuse_first_rate=30e3
    )

    assert _rates_while_streaming(events) == [30e3, 30e3]
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert chunks[-1]["sample_rate"] == 30e3 - 0.0075


def test_remote_worker_retries_a_rate_whose_readback_failed(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count in (1, 3):
            configs.put({"sample_rate": 30e3, "config_revision": count})
        elif count == 9:
            stopped.set()

    chunks, messages, events = _run_remote_worker(
        monkeypatch, on_read, rate_error=0.0075, fail_first_rate_readback=30e3
    )

    assert [message["type"] for message in messages].count("config-failed") == 1
    assert [
        message["config_revision"] for message in messages if message["type"] == "config-applied"
    ] == [3]
    assert chunks[-1]["sample_rate"] == 30e3 - 0.0075
    assert _rates_while_streaming(events) == [30e3, 30e3]
