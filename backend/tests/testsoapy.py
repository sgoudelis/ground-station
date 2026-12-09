import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "module_name,function_name,config,expected_context,native_error",
    [
        (
            "workers.soapysdrlocalworker",
            "soapysdr_local_worker_process",
            {"sdr_id": "local", "client_id": "viewer", "driver": "rtlsdr", "serial_number": "ABC"},
            "driver=rtlsdr, serial=ABC",
            RuntimeError("No matching devices found"),
        ),
        (
            "workers.soapysdrremoteworker",
            "soapysdr_remote_worker_process",
            {
                "sdr_id": "remote",
                "client_id": "viewer",
                "host": "radio.local",
                "port": 55132,
                "driver": "rtlsdr",
                "serial_number": "ABC",
            },
            "endpoint=radio.local:55132, driver=rtlsdr, serial=ABC",
            ConnectionRefusedError("Connection refused"),
        ),
    ],
)
def test_soapy_worker_open_failure_preserves_native_text_and_device_context(
    monkeypatch, module_name, function_name, config, expected_context, native_error
):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module(module_name)

    def fail_open(_args):
        raise native_error

    monkeypatch.setattr(worker, "SoapySDR", SimpleNamespace(Device=fail_open))
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put(config)
    data_queue = queue.Queue()

    getattr(worker, function_name)(config_queue, data_queue, threading.Event())

    error = data_queue.get_nowait()
    assert error["type"] == "error"
    assert expected_context in error["message"]
    assert f"{type(native_error).__name__}: {native_error}" in error["message"]


@pytest.mark.parametrize(
    "module_name,function_name,details,expected_context",
    [
        (
            "hardware.soapysdrlocalprobe",
            "probe_local_soapy_sdr",
            {"driver": "rtlsdr", "serial": "ABC"},
            "driver=rtlsdr, serial=ABC",
        ),
        (
            "hardware.soapysdrremoteprobe",
            "probe_remote_soapy_sdr",
            {"host": "radio.local", "port": 55132, "driver": "rtlsdr", "serial": "ABC"},
            "endpoint=radio.local:55132, driver=rtlsdr, serial=ABC",
        ),
    ],
)
def test_soapy_probe_error_returns_device_context(
    monkeypatch, module_name, function_name, details, expected_context
):
    pytest.importorskip("SoapySDR")
    probe = importlib.import_module(module_name)

    def fail_open(_args):
        raise RuntimeError("No matching devices found")

    monkeypatch.setattr(probe, "SoapySDR", SimpleNamespace(Device=fail_open))

    reply = getattr(probe, function_name)(details)

    assert reply["success"] is False
    assert expected_context in reply["error"]
    assert "RuntimeError: No matching devices found" in reply["error"]


def test_local_worker_applies_configuration_while_every_read_fails(monkeypatch):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module("workers.soapysdrlocalworker")
    stopped = threading.Event()
    configs, messages = queue.Queue(), queue.Queue()
    reads = []

    def read(*_args, **_kwargs):
        reads.append(1)
        if len(reads) == 1:
            # Arrives after streaming began, so only the outer loop can apply it.
            configs.put({"center_freq": 1089e6, "config_revision": 1})
        if len(reads) >= 40:
            # Bound the test: a worker stuck in the read loop must fail, not hang.
            stopped.set()
        return SimpleNamespace(ret=-1)  # SOAPY_SDR_TIMEOUT on every read

    receiver = Mock()
    receiver.rate = 2e6
    receiver.setSampleRate = lambda _direction, _channel, rate: setattr(receiver, "rate", rate)
    receiver.getSampleRate = lambda *_args: receiver.rate
    receiver.getDriverKey = lambda: "rtlsdr"
    receiver.getHardwareKey = lambda: "R820T"
    receiver.getSettingInfo = lambda: []
    receiver.getFrequency = lambda *_args: 1090e6
    receiver.getGain = lambda *_args: 20
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.setupStream = Mock(return_value=object())
    receiver.readStream = read
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "TIMEOUT")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    configs.put({"sdr_id": "radio", "driver": "rtlsdr", "sample_rate": 2e6})

    worker.soapysdr_local_worker_process(configs, messages, stopped)

    applied = [item for item in messages.queue if item["type"] == "config-applied"]
    assert [item["config_revision"] for item in applied] == [1]


def _run_local_worker(
    monkeypatch, on_read, initial=None, set_frequency=None, on_setup=None, on_activate=None
):
    """Run the local worker against a fake device that delivers full chunks.

    `on_read(count, configs, stopped)` is called before each read. `on_setup(count)` may
    raise to refuse the count-th stream setup, and `on_activate(count)` may raise or
    return an error code for the count-th activation. Returns the fake device, the
    demodulator chunks, the worker's messages and the ordered event log.
    """
    worker = importlib.import_module("workers.soapysdrlocalworker")
    stopped = threading.Event()
    configs, messages, demod_queue = queue.Queue(), queue.Queue(), queue.Queue()
    events, closed, reads = [], [], []
    setups, activations = [], []

    def setup_stream(_direction, _format, channels=(0,)):
        setups.append(1)
        if on_setup is not None:
            on_setup(len(setups))
        stream = object()
        events.append(("open", list(channels)))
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
        if len(reads) >= 50:
            # Bound the test: a worker that keeps failing must fail, not hang.
            stopped.set()
        # Reading a closed stream is a use of a released native handle.
        assert stream is not None and stream not in closed
        buffers[0][:count] = 0
        return SimpleNamespace(ret=count)

    receiver = Mock()
    receiver.rate = 15e3
    receiver.frequency = 0.0
    receiver.setSampleRate = lambda _direction, _channel, rate: setattr(receiver, "rate", rate)
    receiver.getSampleRate = lambda *_args: receiver.rate
    receiver.setFrequency = set_frequency or (
        lambda _direction, _channel, value: setattr(receiver, "frequency", value)
    )
    receiver.getFrequency = lambda *_args: receiver.frequency
    receiver.getDriverKey = lambda: "hackrf"
    receiver.getHardwareKey = lambda: "HackRF One"
    receiver.getSettingInfo = lambda: []
    receiver.getGain = lambda *_args: 20
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.setupStream = setup_stream
    receiver.activateStream = activate_stream
    receiver.closeStream = close_stream
    receiver.readStream = read
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "ERROR")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: events.append(("sleep", seconds)))
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    # 15 kS/s with a 1024-point FFT gives 1024-sample chunks.
    configs.put(
        {
            "sdr_id": "radio",
            "driver": "hackrf",
            "sample_rate": 15e3,
            "center_freq": 100e6,
            "fft_size": 1024,
            **(initial or {}),
        }
    )

    worker.soapysdr_local_worker_process(configs, messages, stopped, None, demod_queue)

    return receiver, list(demod_queue.queue), list(messages.queue), events


@pytest.mark.parametrize(
    "update, tuned_hz, chunk_field, chunk_value",
    [
        ({"center_freq": 200e6}, 200e6, "center_freq", 200e6),
        ({"offset_freq": 5000}, 100e6 + 5000, "offset_freq_hz", 5000),
    ],
)
def test_local_worker_reopens_the_stream_after_a_refused_retune_and_retries_it(
    monkeypatch, update, tuned_hz, chunk_field, chunk_value
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def tune(_direction, _channel, value):
        tune_requests.append(value)
        # The first retune is refused by the device; the startup tune and the retry work.
        if len(tune_requests) == 2:
            raise RuntimeError("tune refused")

    def on_read(count, configs, stopped):
        if count <= 2:
            # The same request twice: refused before read 2, retried before read 3.
            configs.put(dict(update))
        elif count == 4:
            stopped.set()

    _receiver, chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, set_frequency=tune
    )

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
    # Retune during the first chunk, then send an unrelated change, which must not
    # tune the device back.
    if count == 1:
        configs.put({"center_freq": 200e6})
    elif count == 2:
        configs.put({"gain": 30})
    elif count == 4:
        stopped.set()


def test_local_worker_keeps_an_accepted_tune_when_reopening_the_stream_fails(monkeypatch):
    pytest.importorskip("SoapySDR")

    def refuse_second_setup(count):
        # The reopen right after the accepted tune fails; the next attempt works.
        if count == 2:
            raise RuntimeError("stream setup refused")

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, _retune_then_change_gain, on_setup=refuse_second_setup
    )

    assert receiver.frequency == 200e6
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    # The device retuned, so the recovered stream is labelled with the new frequency.
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 200e6, 200e6, 200e6]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 200e6, 200e6, 200e6]


def test_local_worker_keeps_an_accepted_rate_when_reopening_the_stream_fails(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        # Change the rate during the first chunk, then send an unrelated change,
        # which must not set the device back to the old rate.
        if count == 1:
            configs.put({"sample_rate": 30e3})
        elif count == 2:
            configs.put({"gain": 30})
        elif count == 4:
            stopped.set()

    def refuse_second_setup(count):
        # The reopen right after the accepted rate change fails; the next attempt works.
        if count == 2:
            raise RuntimeError("stream setup refused")

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, on_setup=refuse_second_setup
    )

    assert receiver.rate == 30e3
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert not [item for item in messages if item["type"] == "error"]
    assert [chunk["sample_rate"] for chunk in chunks] == [15e3, 30e3, 30e3, 30e3]


@pytest.mark.parametrize(
    "update", [{"center_freq": 200e6}, {"offset_freq": 5000}], ids=["center", "offset"]
)
def test_local_worker_publishes_the_receiver_status_after_a_successful_retune(monkeypatch, update):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put(dict(update))
        elif count == 3:
            stopped.set()

    _receiver, _chunks, messages, _events = _run_local_worker(monkeypatch, on_read)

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
def test_local_worker_closes_a_stream_that_fails_to_activate_and_opens_another(
    monkeypatch, on_activate
):
    pytest.importorskip("SoapySDR")

    _receiver, chunks, messages, events = _run_local_worker(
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


def test_local_worker_streams_the_configured_channel(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 0})
        elif count == 3:
            stopped.set()

    _receiver, _chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, initial={"channel": 1}
    )

    # Opened on channel 1, then reopened on channel 0 when the channel changed.
    assert [event for event in events if event[0] == "open"] == [("open", [1]), ("open", [0])]
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_local_worker_closes_the_stream_before_the_shutdown_pause(monkeypatch):
    pytest.importorskip("SoapySDR")

    _receiver, _chunks, _messages, events = _run_local_worker(
        monkeypatch, lambda _count, _configs, stopped: stopped.set()
    )

    # The device must not keep streaming, unread, through the pause.
    assert events.index(("close",)) < events.index(("sleep", 0.5))
