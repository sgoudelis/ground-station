import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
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
    receiver.frequency = 1090e6
    receiver.setFrequency = lambda _direction, _channel, value: setattr(
        receiver, "frequency", value
    )
    receiver.getFrequency = lambda *_args: receiver.frequency
    receiver.getGain = lambda *_args: 20
    receiver.listGains = lambda *_args: []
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
    monkeypatch,
    on_read,
    initial=None,
    set_frequency=None,
    on_setup=None,
    on_activate=None,
    configure_receiver=None,
    tuning_range=(0.0, 6e9),
    fft_queue=None,
):
    """Run the local worker against a fake device that delivers full chunks.

    `on_read(count, configs, stopped)` is called before each read. `set_frequency(value)`
    may raise to refuse a tune or return False to ignore it silently. `on_setup(count)` may
    raise to refuse the count-th stream setup, and `on_activate(count)` may raise or
    return an error code for the count-th activation. `fft_queue` receives the waterfall
    chunks. Returns the fake device, the demodulator chunks, the worker's messages and
    the ordered event log.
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

    def deactivate_stream(stream):
        assert stream is not None and stream not in closed
        events.append(("deactivate",))

    def close_stream(stream):
        assert stream is not None and stream not in closed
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

    def tune_device(_direction, _channel, value):
        if set_frequency is None or set_frequency(value) is not False:
            receiver.frequency = value

    receiver.setFrequency = tune_device
    receiver.getFrequency = lambda *_args: receiver.frequency
    ranges = []
    if tuning_range is not None:
        low, high = tuning_range
        ranges = [SimpleNamespace(minimum=lambda: low, maximum=lambda: high)]
    receiver.getFrequencyRange = lambda *_args: ranges
    receiver.getDriverKey = lambda: "hackrf"
    receiver.getHardwareKey = lambda: "HackRF One"
    receiver.getSettingInfo = lambda: []
    receiver.getGain = lambda *_args: 20
    receiver.listGains = lambda *_args: []
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.setupStream = setup_stream
    receiver.activateStream = activate_stream
    receiver.deactivateStream = deactivate_stream
    receiver.closeStream = close_stream
    receiver.readStream = read
    if configure_receiver is not None:
        configure_receiver(receiver)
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

    worker.soapysdr_local_worker_process(configs, messages, stopped, fft_queue, demod_queue)

    return receiver, list(demod_queue.queue), list(messages.queue), events


def _record_reads(buffers_read, fill=None):
    """Return a `configure_receiver` that notes the buffer each read goes into.

    `fill(read_count, count)` gives the samples the read delivers.
    """

    def configure_receiver(receiver):
        read = receiver.readStream

        def recorded(stream, buffers, count, **kwargs):
            buffers_read.append(buffers[0].base)
            result = read(stream, buffers, count, **kwargs)
            if fill is not None:
                buffers[0][:count] = fill(len(buffers_read), count)
            return result

        receiver.readStream = recorded

    return configure_receiver


def test_local_worker_reads_into_one_buffer_and_both_queues_share_each_chunk(monkeypatch):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module("workers.soapysdrlocalworker")
    buffers_read, delivered = [], []

    def fill(read_count, count):
        # A different signal on every read, so a chunk a later read changed would show.
        delivered.append((np.arange(count) * read_count).astype(np.complex64))
        return delivered[-1]

    def stop_after_three(count, _configs, stopped):
        if count == 3:
            stopped.set()

    fft_queue = queue.Queue()
    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch,
        stop_after_three,
        configure_receiver=_record_reads(buffers_read, fill),
        fft_queue=fft_queue,
    )
    frames = list(fft_queue.queue)

    assert len(chunks) == len(frames) == len(buffers_read) == 3
    assert all(buffer is buffers_read[0] for buffer in buffers_read)
    for chunk, frame, samples in zip(chunks, frames, delivered):
        # One array serves both queues, and the reads after it left it as it was published.
        assert chunk["samples"] is frame["samples"]
        assert np.array_equal(chunk["samples"], worker.remove_dc_offset(samples))
    assert not [item for item in messages if item["type"] == "error"]


def test_local_worker_reads_into_a_new_buffer_when_the_chunk_size_changes(monkeypatch):
    pytest.importorskip("SoapySDR")
    buffers_read = []

    def larger_fft_after_two(count, configs, stopped):
        if count == 2:
            configs.put({"fft_size": 2048})
        if count == 4:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, larger_fft_after_two, configure_receiver=_record_reads(buffers_read)
    )

    assert [len(chunk["samples"]) for chunk in chunks] == [1024, 1024, 2048, 2048]
    assert [len(buffer) for buffer in buffers_read] == [1024, 1024, 2048, 2048]
    assert buffers_read[0] is buffers_read[1]
    assert buffers_read[2] is buffers_read[3]
    assert not [item for item in messages if item["type"] == "error"]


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

    def tune(value):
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


@pytest.mark.parametrize("selection", ["auto", 6e6])
@pytest.mark.parametrize("failure", ["setup", "activation"])
def test_local_worker_restores_sdrplay_bandwidth_before_recovering_the_stream(
    monkeypatch, selection, failure
):
    pytest.importorskip("SoapySDR")
    bandwidth = {"actual": 1_536_000}
    filters_at_read = []

    def configure(receiver):
        def set_rate(_direction, _channel, rate):
            receiver.rate = rate
            # SDRplay resets the hardware filter whenever its sample rate changes.
            bandwidth["actual"] = 1_536_000

        receiver.setSampleRate = set_rate
        receiver.listBandwidths = lambda *_args: [1_536_000, 5e6, 6e6]
        receiver.getBandwidth = lambda *_args: bandwidth["actual"]
        receiver.setBandwidth = lambda _d, _c, value: bandwidth.update(actual=value)

    def on_setup(count):
        if failure == "setup" and count == 2:
            raise RuntimeError("stream setup refused")

    def on_activate(count):
        # A refused start is tried again with another LNA state, an error is not.
        if failure == "activation" and count == 2:
            raise RuntimeError("activation refused")
        return 0

    def on_read(count, configs, stopped):
        filters_at_read.append(bandwidth["actual"])
        if count == 1:
            configs.put({"sample_rate": 6e6})
        elif count == 2:
            configs.put({"gain": 30})
        elif count == 4:
            stopped.set()

    receiver, chunks, messages, _ = _run_local_worker(
        monkeypatch,
        on_read,
        configure_receiver=configure,
        on_setup=on_setup,
        on_activate=on_activate,
        initial={"driver": "sdrplay", "sample_rate": 4e6, "sdr_settings": {"bandwidth": selection}},
    )

    assert receiver.rate == chunks[-1]["sample_rate"] == 6e6
    assert filters_at_read == [5e6 if selection == "auto" else 6e6, 6e6, 6e6, 6e6]
    reports = [m["status"] for m in messages if m["type"] == "bandwidth"]
    assert [s["actual_hz"] for s in reports] == [filters_at_read[0], 6e6]
    assert [s["sample_rate"] for s in reports] == [4e6, 6e6]
    assert [m["type"] for m in messages].count("config-failed") == 1
    assert not [m for m in messages if m["type"] == "error"]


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


def test_local_worker_applies_settings_and_readbacks_to_the_destination_channel(monkeypatch):
    pytest.importorskip("SoapySDR")
    channels = {0: {"rate": 60e3, "frequency": 75e6}, 1: {}}

    def configure(receiver):
        # Independent channel state exposes accidental reuse of the previous
        # channel's settings. The driver also rounds rate and frequency requests.
        receiver.setSampleRate = lambda _d, c, r: channels[c].update(rate=r + 15e3)
        receiver.getSampleRate = lambda _d, c: channels[c]["rate"]
        receiver.setFrequency = lambda _d, c, f: channels[c].update(frequency=f + 25)
        receiver.getFrequency = lambda _d, c: channels[c]["frequency"]
        receiver.setGainMode = lambda _d, c, value: channels[c].update(agc=value)

        def set_gain(_d, channel, *args):
            key = "gain" if len(args) == 1 else args[0]
            channels[channel][key] = args[-1]

        receiver.setGain = set_gain
        receiver.getGain = lambda _d, c, *_args: channels[c].get("gain", 0)
        receiver.setAntenna = lambda _d, c, value: channels[c].update(antenna=value)
        receiver.setFrequencyCorrection = lambda _d, c, value: channels[c].update(ppm=value)
        receiver.hasDCOffsetMode = lambda *_args: True
        receiver.setDCOffsetMode = lambda _d, c, value: channels[c].update(dc=value)

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 0, "fft_size": 2048})
        elif count == 3:
            stopped.set()

    _, chunks, messages, events = _run_local_worker(
        monkeypatch,
        on_read,
        configure_receiver=configure,
        initial={
            "channel": 1,
            "gain": 20,
            "antenna": "RX",
            "offset_freq": 5000,
            "ppm_error": 2,
            "sdr_settings": {"gains": {"LNA": 7}},
        },
    )

    assert channels[0] == channels[1]
    assert channels[0] == {
        "rate": 30e3,
        "frequency": 100005025,
        "gain": 20,
        "agc": False,
        "antenna": "RX",
        "ppm": 2,
        "LNA": 7,
        "dc": True,
    }
    assert chunks[-1]["sample_rate"] == channels[0]["rate"]
    assert chunks[-1]["rf_center_freq_hz"] == channels[0]["frequency"]
    assert chunks[-1]["center_freq"] == 100e6
    assert chunks[-1]["offset_freq_hz"] == 5000
    assert len(chunks[-1]["samples"]) == 2048
    assert [event for event in events if event[0] == "open"] == [("open", [1]), ("open", [0])]
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


@pytest.mark.parametrize(
    "update, field, expected",
    [
        ({"center_freq": 300e6}, "center_freq", 300e6),
        ({"offset_freq": 5000}, "offset_freq_hz", 5000),
        ({"sample_rate": 30e3}, "sample_rate", 30e3),
        ({"channel": 1}, "center_freq", 200e6),
    ],
)
def test_local_worker_accepts_updates_while_stream_recovery_is_pending(
    monkeypatch, update, field, expected
):
    pytest.importorskip("SoapySDR")
    pending = []

    def on_setup(count):
        if count == 3:
            # The parent can submit another change before the stream recovers.
            pending[0].put({**update, "config_revision": 2})
        if count in (2, 3):
            raise RuntimeError("device temporarily refuses streams")

    def on_read(count, configs, stopped):
        if count == 1:
            pending.append(configs)
            configs.put({"center_freq": 200e6, "config_revision": 1})
        elif count == 3:
            stopped.set()

    _, chunks, messages, events = _run_local_worker(monkeypatch, on_read, on_setup=on_setup)

    # The fake rejects null/closed handles in deactivateStream and closeStream.
    assert [m["config_revision"] for m in messages if m["type"] == "config-applied"] == [2]
    assert [m["type"] for m in messages].count("config-failed") == 1
    assert chunks[-1][field] == expected
    if "channel" in update:
        assert ("open", [update["channel"]]) in events


def test_local_worker_keeps_the_previous_channel_when_destination_configuration_fails(monkeypatch):
    pytest.importorskip("SoapySDR")
    refused = []

    def configure(receiver):
        def set_rate(_direction, channel, rate):
            if channel == 0 and not refused:
                refused.append(channel)
                raise RuntimeError("destination channel refused the sample rate")
            receiver.rate = rate

        receiver.setSampleRate = set_rate

    def on_read(count, configs, stopped):
        if count <= 2:
            configs.put({"channel": 0})
        elif count == 4:
            stopped.set()

    _, chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=configure, initial={"channel": 1}
    )

    assert [event for event in events if event[0] == "open"] == [
        ("open", [1]),
        ("open", [1]),
        ("open", [0]),
    ]
    assert [m["type"] for m in messages].count("config-failed") == 1
    assert not [m for m in messages if m["type"] == "error"]
    assert all(chunk["center_freq"] == 100e6 for chunk in chunks)


def test_local_worker_closes_the_stream_before_the_shutdown_pause(monkeypatch):
    pytest.importorskip("SoapySDR")

    _receiver, _chunks, _messages, events = _run_local_worker(
        monkeypatch, lambda _count, _configs, stopped: stopped.set()
    )

    # The device must not keep streaming, unread, through the pause.
    assert events.index(("close",)) < events.index(("sleep", 0.5))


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
def test_local_worker_rejects_a_frequency_outside_the_device_range(
    monkeypatch, update, tuning_range
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put(dict(update))
        elif count == 3:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, set_frequency=tune_requests.append, tuning_range=tuning_range
    )

    # The device is never asked for the impossible frequency and the tuning is kept.
    assert tune_requests == [100e6]
    failures = [item for item in messages if item["type"] == "config-failed"]
    assert len(failures) == 1
    assert {(chunk["center_freq"], chunk["offset_freq_hz"]) for chunk in chunks} == {(100e6, 0)}


def test_local_worker_tunes_below_the_reported_minimum(monkeypatch):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 7e6})
        elif count == 3:
            stopped.set()

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, tuning_range=(24e6, 1.7e9)
    )

    assert receiver.frequency == 7e6
    assert chunks[-1]["center_freq"] == 7e6
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_local_worker_rejects_a_tune_the_device_silently_ignored(monkeypatch):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def tune(value):
        tune_requests.append(value)
        # The device keeps its old frequency for the second request without raising.
        return len(tune_requests) != 2

    def on_read(count, configs, stopped):
        if count <= 2:
            configs.put({"center_freq": 200e6})
        elif count == 4:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, set_frequency=tune
    )

    assert tune_requests == [100e6, 200e6, 200e6]
    assert [item["type"] for item in messages].count("config-failed") == 1
    # The old tuning is kept after the ignored request; the retry takes effect.
    values = [chunk["center_freq"] for chunk in chunks]
    assert values[1] == 100e6
    assert values[-1] == 200e6


@pytest.mark.parametrize("target", [9e12, 200e6], ids=["outside-range", "ignored"])
def test_local_worker_keeps_the_previous_channel_when_the_destination_cannot_tune(
    monkeypatch, target
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def tune(value):
        tune_requests.append(value)
        # The device keeps its old frequency for 200 MHz without raising.
        return value != 200e6

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"channel": 0, "center_freq": target})
        elif count == 3:
            stopped.set()

    _receiver, chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, set_frequency=tune, initial={"channel": 1}
    )

    assert 9e12 not in tune_requests
    assert [item["type"] for item in messages].count("config-failed") == 1
    # The stream reopens on the previous channel, with the previous tuning.
    assert [event for event in events if event[0] == "open"] == [("open", [1]), ("open", [1])]
    assert {chunk["center_freq"] for chunk in chunks} == {100e6}


def test_local_worker_fails_to_start_on_a_frequency_outside_the_device_range(monkeypatch):
    pytest.importorskip("SoapySDR")

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch,
        lambda _count, _configs, stopped: stopped.set(),
        initial={"center_freq": 9e12},
    )

    assert not chunks
    errors = [item["message"] for item in messages if item["type"] == "error"]
    assert len(errors) == 1
    assert "outside the device's tuning range" in errors[0]


@pytest.mark.parametrize(
    "update",
    [
        {"center_freq": 200e6},
        {"offset_freq": int(100e6)},
        {"channel": 0, "center_freq": 200e6},
    ],
)
@pytest.mark.parametrize("failure", ["clamp", "setter-raises", "readback-raises", "readback-nan"])
def test_local_worker_restores_hardware_before_resuming_a_rejected_tune(
    monkeypatch, update, failure
):
    pytest.importorskip("SoapySDR")
    tune_requests, received_frequencies = [], []
    devices = []

    def configure(receiver):
        devices.append(receiver)

        def tune(_direction, _channel, value):
            tune_requests.append(value)
            receiver.frequency = 201e6 if value == 200e6 else value
            if value == 200e6 and failure == "setter-raises":
                raise RuntimeError("Setter failed after moving the tuner")

        def read_frequency(*_args):
            if receiver.frequency == 201e6:
                if failure == "readback-raises":
                    raise RuntimeError("Readback temporarily unavailable")
                if failure == "readback-nan":
                    return float("nan")
            return receiver.frequency

        receiver.setFrequency = tune
        receiver.getFrequency = read_frequency

    def on_read(count, configs, stopped):
        received_frequencies.append(devices[0].frequency)
        if count == 1:
            configs.put({**update, "config_revision": 1})
        elif count == 2:
            # A later valid request must still work after restoring the old tuner.
            configs.put({"center_freq": 300e6, "config_revision": 2})
        elif count == 4:
            stopped.set()

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, initial={"channel": 1}, configure_receiver=configure
    )

    assert tune_requests == [100e6, 200e6, 100e6, 300e6]
    assert received_frequencies == [100e6, 100e6, 300e6, 300e6]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == received_frequencies
    assert receiver.frequency == 300e6
    failures = [item for item in messages if item["type"] == "config-failed"]
    assert len(failures) == 1
    assert failures[0]["config_revision"] == 1
    assert failures[0]["measured_config"] == {
        "center_freq": 100e6,
        "offset_freq": 0,
        "channel": 1,
        "sample_rate": 15e3,
    }
    assert failures[0]["receiver_status"]["frequency_hz"] == 100e6
    assert not [item for item in messages if item["type"] == "error"]


@pytest.mark.parametrize("failure", ["setter-raises", "ignored", "readback-raises"])
def test_local_worker_stops_without_reopening_rx_when_restoration_cannot_be_verified(
    monkeypatch, failure
):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def configure(receiver):
        def tune(_direction, _channel, value):
            tune_requests.append(value)
            if value == 200e6:
                receiver.frequency = 201e6
            elif len(tune_requests) == 3:
                if failure == "setter-raises":
                    raise RuntimeError("Restore failed")
                if failure != "ignored":
                    receiver.frequency = value
            else:
                receiver.frequency = value

        def read_frequency(*_args):
            if len(tune_requests) == 3 and failure == "readback-raises":
                raise RuntimeError("Cannot verify restored frequency")
            return receiver.frequency

        receiver.setFrequency = tune
        receiver.getFrequency = read_frequency

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 200e6})
        else:
            stopped.set()

    _receiver, chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=configure
    )

    assert tune_requests == [100e6, 200e6, 100e6]
    assert len(chunks) == 1
    assert [event for event in events if event[0] == "open"] == [("open", [0])]
    errors = [item["message"] for item in messages if item["type"] == "error"]
    assert len(errors) == 1
    assert "could not restore the previous tuning" in errors[0]
    assert messages[-1]["type"] == "terminated"


def test_local_worker_keeps_logical_settings_and_measured_rounding_after_restoration(monkeypatch):
    pytest.importorskip("SoapySDR")

    def configure(receiver):
        receiver.setFrequency = lambda _d, _c, value: setattr(
            receiver, "frequency", 301e6 if value == 300e6 else value + 25
        )

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"offset_freq": int(200e6)})
        elif count == 3:
            stopped.set()

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=configure
    )
    assert receiver.frequency == 100000050
    assert chunks[-1]["rf_center_freq_hz"] == receiver.frequency
    assert chunks[-1]["center_freq"] == 100e6
    assert chunks[-1]["offset_freq_hz"] == 0
    failure = next(item for item in messages if item["type"] == "config-failed")
    assert failure["measured_config"]["center_freq"] == 100e6
    assert failure["measured_config"]["offset_freq"] == 0
    assert failure["receiver_status"]["frequency_hz"] == receiver.frequency


@pytest.mark.parametrize("reopen_fails", [False, True])
def test_local_worker_tunes_the_final_center_and_offset_together(monkeypatch, reopen_fails):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            # The final RF target is 1 GHz. The intermediate 2 GHz is out of range.
            configs.put({"center_freq": 2e9, "offset_freq": -int(1e9)})
        elif count == 2:
            configs.put({"gain": 30})
        elif count == 4:
            stopped.set()

    def on_setup(count):
        if count == 2 and reopen_fails:
            raise RuntimeError("Temporary stream setup failure")

    receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch,
        on_read,
        set_frequency=tune_requests.append,
        tuning_range=(0, 1.7e9),
        on_setup=on_setup,
    )

    assert tune_requests == [100e6, 1e9]
    assert receiver.frequency == 1e9
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 2e9, 2e9, 2e9]
    assert [chunk["offset_freq_hz"] for chunk in chunks] == [0, -1e9, -1e9, -1e9]
    assert [chunk["rf_center_freq_hz"] for chunk in chunks] == [100e6, 1e9, 1e9, 1e9]
    assert [item["type"] for item in messages].count("config-failed") == int(reopen_fails)
    assert not [item for item in messages if item["type"] == "error"]


def test_local_worker_updates_logical_settings_when_the_combined_rf_target_is_unchanged(
    monkeypatch,
):
    pytest.importorskip("SoapySDR")

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": 200e6, "offset_freq": -int(100e6)})
        elif count == 3:
            stopped.set()

    receiver, chunks, messages, _events = _run_local_worker(monkeypatch, on_read)
    assert receiver.frequency == 100e6
    assert chunks[-1]["center_freq"] == 200e6
    assert chunks[-1]["offset_freq_hz"] == -100e6
    assert chunks[-1]["rf_center_freq_hz"] == 100e6
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), -float("inf")])
def test_local_worker_does_not_send_nonfinite_frequencies_to_the_device(monkeypatch, frequency):
    pytest.importorskip("SoapySDR")
    tune_requests = []

    def on_read(count, configs, stopped):
        if count == 1:
            configs.put({"center_freq": frequency})
        elif count == 3:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, set_frequency=tune_requests.append
    )
    assert tune_requests == [100e6]
    assert {chunk["center_freq"] for chunk in chunks} == {100e6}
    assert [item["type"] for item in messages].count("config-failed") == 1


def _inexact_rate(rates, refuse_first=None):
    """Make the fake report a rate a fraction of a hertz below the one requested.

    Every request is added to `rates`. The first request for `refuse_first` is refused.
    """

    def configure(receiver):
        def set_rate(_direction, _channel, rate):
            rates.append(rate)
            if rate == refuse_first and rates.count(rate) == 1:
                raise RuntimeError("rate refused")
            receiver.rate = rate

        receiver.setSampleRate = set_rate
        receiver.getSampleRate = lambda *_args: receiver.rate - 0.0075

    return configure


@pytest.mark.parametrize(
    "updates, rate_changes, streams_opened",
    [
        # Another setting changes and the rate is the one already requested.
        ([{"gain": 30}], [], 1),
        ([{"sample_rate": 15e3, "gain": 30}], [], 1),
        # A real rate change is applied once, and the new rate is the one remembered.
        ([{"sample_rate": 30e3}], [30e3], 2),
        ([{"sample_rate": 30e3}, {"gain": 30}], [30e3], 2),
        # A channel change sets the rate on the new channel and remembers it too.
        ([{"channel": 1, "sample_rate": 30e3}, {"gain": 30}], [30e3], 2),
    ],
)
def test_local_worker_restarts_the_stream_only_for_a_new_sample_rate(
    monkeypatch, updates, rate_changes, streams_opened
):
    pytest.importorskip("SoapySDR")
    rates = []

    def on_read(count, configs, stopped):
        if count == 1:
            # Rate requests made while starting are not counted.
            rates.clear()
        if count <= len(updates):
            configs.put(dict(updates[count - 1]))
        elif count == len(updates) + 2:
            stopped.set()

    _receiver, _chunks, messages, events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=_inexact_rate(rates)
    )

    assert rates == rate_changes
    assert len([event for event in events if event[0] == "open"]) == streams_opened
    assert not [item for item in messages if item["type"] in ("error", "config-failed")]


def test_local_worker_tries_a_refused_sample_rate_again_when_it_is_sent_again(monkeypatch):
    pytest.importorskip("SoapySDR")
    rates = []

    def on_read(count, configs, stopped):
        if count <= 2:
            configs.put({"sample_rate": 30e3})
        elif count == 4:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=_inexact_rate(rates, refuse_first=30e3)
    )

    assert rates[-2:] == [30e3, 30e3] and rates.count(30e3) == 2
    assert [item["type"] for item in messages].count("config-failed") == 1
    assert chunks[-1]["sample_rate"] == 30e3 - 0.0075


def test_local_worker_retries_a_rate_whose_readback_failed(monkeypatch):
    pytest.importorskip("SoapySDR")
    rates, failed = [], []

    def configure(receiver):
        _inexact_rate(rates)(receiver)
        read_rate = receiver.getSampleRate

        def readback(*args):
            if receiver.rate == 30e3 and not failed:
                failed.append(True)
                raise RuntimeError("rate readback failed")
            return read_rate(*args)

        receiver.getSampleRate = readback

    def on_read(count, configs, stopped):
        if count <= 2:
            configs.put({"sample_rate": 30e3, "config_revision": count})
        elif count == 4:
            stopped.set()

    _receiver, chunks, messages, _events = _run_local_worker(
        monkeypatch, on_read, configure_receiver=configure
    )

    assert [message["type"] for message in messages].count("config-failed") == 1
    assert [
        message["config_revision"] for message in messages if message["type"] == "config-applied"
    ] == [2]
    # A successful retry must repair IQ metadata, even though the first setter succeeded.
    assert chunks[-1]["sample_rate"] == 30e3 - 0.0075
    assert rates.count(30e3) == 2
