import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from hardware import uhdprobe
from pipeline.streaming.iqbroadcaster import IQBroadcaster
from workers import uhdworker


def test_worker_reports_discovered_serials_when_requested_one_is_missing(monkeypatch):
    found = [SimpleNamespace(to_string=lambda: "type=b200,serial=ABCD,addr=192.0.2.1")]
    monkeypatch.setattr(uhdworker, "uhd", SimpleNamespace(find=lambda _args: found))
    monkeypatch.setattr(uhdworker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put({"sdr_id": "usrp", "client_id": "viewer", "serial_number": "ABC"})
    data_queue = queue.Queue()

    uhdworker.uhd_worker_process(config_queue, data_queue, threading.Event())

    error = data_queue.get_nowait()
    assert error["type"] == "error"
    assert "UHD selecting device failed (serial=ABC)" in error["message"]
    assert "1 discovered device(s); available serials: ABCD" in error["message"]


def test_probe_reports_discovered_serials_when_requested_one_is_missing(monkeypatch):
    found = [SimpleNamespace(to_string=lambda: "type=b200,serial=ABCD,addr=192.0.2.1")]
    monkeypatch.setattr(uhdprobe, "uhd", SimpleNamespace(find=lambda _args: found))

    reply = uhdprobe.probe_local_uhd_usrp({"serial": "ABC"})

    assert reply["success"] is False
    assert "UHD selecting device failed (serial=ABC)" in reply["error"]
    assert "1 discovered device(s); available serials: ABCD" in reply["error"]


def test_probe_lets_an_interrupt_through_the_serial_check(monkeypatch):
    found = [SimpleNamespace(to_string=lambda: "type=b200,serial=ABC")]

    def interrupted(_name, _board):
        raise KeyboardInterrupt

    usrp = SimpleNamespace(
        get_pp_string=lambda: "serial=ABC",
        get_mboard_name=lambda: "B200",
        get_rx_subdev_name=lambda _channel: "A:A",
        get_mboard_sensor=interrupted,
    )
    fake_uhd = SimpleNamespace(
        find=lambda _args: found, usrp=SimpleNamespace(MultiUSRP=lambda _args: usrp)
    )
    monkeypatch.setattr(uhdprobe, "uhd", fake_uhd)

    # Ctrl-C while reading the serial must stop the probe, not fall back to another method.
    with pytest.raises(KeyboardInterrupt):
        uhdprobe.probe_local_uhd_usrp({"serial": "ABC"})


def test_worker_open_failure_keeps_native_exception(monkeypatch):
    def fail_open(_args):
        raise RuntimeError("No devices found for ----->\nDevice Address:")

    monkeypatch.setattr(
        uhdworker, "uhd", SimpleNamespace(usrp=SimpleNamespace(MultiUSRP=fail_open))
    )
    monkeypatch.setattr(uhdworker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put({"sdr_id": "usrp", "client_id": "viewer"})
    data_queue = queue.Queue()

    uhdworker.uhd_worker_process(config_queue, data_queue, threading.Event())

    error = data_queue.get_nowait()
    assert "UHD opening device failed" in error["message"]
    assert "RuntimeError: No devices found for ----->\nDevice Address:" in error["message"]


def test_native_worker_applies_explicit_controls_and_publishes_actual_settings(monkeypatch):
    stopped = threading.Event()
    configs, messages = queue.Queue(), queue.Queue()
    state = {
        "rate": 4e6,
        "frequency": 404e6,
        "gain": 15,
        "bandwidth": 56e6,
        "antenna": "TX/RX",
        "clock": "internal",
        "time": "internal",
    }
    bandwidth_requests, clock_requests = [], []

    def set_value(name):
        return lambda value, _channel=0: state.update({name: value})

    def set_bandwidth(value, _channel):
        bandwidth_requests.append(value)
        state["bandwidth"] = max(200_000, min(56e6, value))

    def set_clock(value, _board):
        clock_requests.append(value)
        state["clock"] = value

    def receive(buffer, _metadata, _timeout):
        buffer[:] = 0
        if configs.empty():
            # Deliver each change after the previous one reached the hardware;
            # preloading them would coalesce away the intermediate bandwidths.
            update = next(pending_configs, None)
            if update is None:
                stopped.set()
            else:
                configs.put(update)
        return buffer.shape[-1]

    streamer = SimpleNamespace(recv=receive, issue_stream_cmd=Mock())
    receiver = SimpleNamespace(
        get_pp_string=lambda: "B210",
        get_rx_stream=lambda _args: streamer,
        set_rx_antenna=set_value("antenna"),
        set_rx_gain=set_value("gain"),
        set_rx_freq=set_value("frequency"),
        set_rx_rate=set_value("rate"),
        set_rx_dc_offset=Mock(),
        set_rx_bandwidth=set_bandwidth,
        get_rx_rate=lambda _channel: state["rate"],
        get_rx_freq=lambda _channel: state["frequency"],
        get_rx_gain=lambda _channel: state["gain"],
        get_rx_antenna=lambda _channel: state["antenna"],
        get_rx_bandwidth=lambda _channel: state["bandwidth"],
        get_rx_bandwidth_range=lambda _channel: SimpleNamespace(
            start=lambda: 200_000, stop=lambda: 56e6, step=lambda: 0
        ),
        get_clock_sources=lambda _board: ["internal", "external"],
        get_time_sources=lambda _board: ["internal", "external"],
        get_clock_source=lambda _board: state["clock"],
        get_time_source=lambda _board: state["time"],
        set_clock_source=set_clock,
        set_time_source=set_value("time"),
    )
    fake_uhd = SimpleNamespace(
        usrp=SimpleNamespace(
            MultiUSRP=lambda _args: receiver, StreamArgs=lambda *_args: SimpleNamespace()
        ),
        types=SimpleNamespace(
            TuneRequest=lambda value: value,
            DeviceAddr=lambda value: value,
            StreamCMD=lambda mode: SimpleNamespace(mode=mode),
            StreamMode=SimpleNamespace(start_cont="start", stop_cont="stop"),
            RXMetadata=lambda: SimpleNamespace(error_code=0),
            RXMetadataErrorCode=SimpleNamespace(none=0, overflow=1),
        ),
    )
    monkeypatch.setattr(uhdworker, "uhd", fake_uhd)
    monkeypatch.setattr(uhdworker.time, "sleep", lambda _seconds: None)
    legacy = {
        "gains": {"PGA": 0},
        "clockSource": "external",
        "timeSource": "external",
        "bandwidth": 200_000,
    }
    configs.put(
        {
            "sdr_id": "radio",
            "sample_rate": 4e6,
            "gain": 15,
            "antenna": "TX/RX",
            "center_freq": 404e6,
            "sdr_settings": legacy,
        }
    )
    pending_configs = iter(
        [
            {
                "gain": 42,
                "sdr_settings": {
                    **legacy,
                    "uhd": {"clockSource": "external", "bandwidth": "auto"},
                },
            },
            {"sample_rate": 6e6},
            {
                "sdr_settings": {
                    **legacy,
                    "uhd": {"clockSource": "external", "bandwidth": "driver"},
                }
            },
        ]
    )
    uhdworker.uhd_worker_process(configs, messages, stopped)

    events = list(messages.queue)
    assert not [item for item in events if item["type"] in ("error", "config-failed")]
    assert bandwidth_requests == [4e6, 6e6, 56e6]
    assert clock_requests == ["external"]
    readbacks = [item["status"] for item in events if item["type"] == "receiver"]
    assert [item["bandwidth_hz"] for item in readbacks] == [56e6, 4e6, 6e6, 56e6]
    assert [item["sample_rate"] for item in readbacks] == [4e6, 4e6, 6e6, 6e6]
    assert readbacks[0]["gain_db"] == 15
    assert readbacks[0]["clock_source"] == "internal"
    assert readbacks[0]["bandwidth_hz"] == 56e6
    assert readbacks[-1]["gain_db"] == 42
    assert readbacks[-1]["antenna"] == "TX/RX"
    assert readbacks[-1]["clock_source"] == "external"
    assert readbacks[-1]["time_source"] == "internal"


def _run_streaming_worker(
    monkeypatch,
    receive,
    stopped,
    queue_factory=queue.Queue,
    configs=None,
    set_rx_freq=None,
    events=None,
    get_rx_freq=None,
    stream_command=None,
    allow_errors=False,
    messages=None,
    set_rx_rate=None,
    get_rx_rate=None,
):
    """Run the worker against a minimal fake USRP; returns (fft queue, demod queue, messages).

    `configs` lets a test feed updates while streaming, `set_rx_freq` and `get_rx_freq`
    replace the tuner and its readback, and `events` records stream commands and sleeps
    in the order they happen. `stream_command(mode)` may raise to refuse a stream command.
    """
    events = [] if events is None else events

    def record_stream_command(command):
        events.append(command.mode)
        if stream_command is not None:
            stream_command(command.mode)

    issue_stream_cmd = Mock(side_effect=record_stream_command)
    receiver = SimpleNamespace(
        get_pp_string=lambda: "B210",
        get_rx_stream=lambda _args: SimpleNamespace(
            recv=receive, issue_stream_cmd=issue_stream_cmd
        ),
        set_rx_antenna=Mock(),
        set_rx_gain=Mock(),
        set_rx_freq=set_rx_freq or Mock(),
        set_rx_rate=set_rx_rate or Mock(),
        set_rx_dc_offset=Mock(),
        set_rx_bandwidth=Mock(),
        get_rx_rate=get_rx_rate or (lambda _channel: 15e3),
        get_rx_freq=get_rx_freq or (lambda _channel: 100e6),
        get_rx_gain=lambda _channel: 10,
        get_rx_antenna=lambda _channel: "RX2",
        get_rx_bandwidth=lambda _channel: 56e6,
        get_rx_bandwidth_range=lambda _channel: SimpleNamespace(
            start=lambda: 200_000, stop=lambda: 56e6, step=lambda: 0
        ),
        get_clock_sources=lambda _board: ["internal"],
        get_time_sources=lambda _board: ["internal"],
        get_clock_source=lambda _board: "internal",
        get_time_source=lambda _board: "internal",
    )
    fake_uhd = SimpleNamespace(
        usrp=SimpleNamespace(
            MultiUSRP=lambda _args: receiver, StreamArgs=lambda *_args: SimpleNamespace()
        ),
        types=SimpleNamespace(
            TuneRequest=lambda value: value,
            DeviceAddr=lambda value: value,
            StreamCMD=lambda mode: SimpleNamespace(mode=mode),
            StreamMode=SimpleNamespace(start_cont="start", stop_cont="stop"),
            RXMetadata=lambda: SimpleNamespace(error_code=0),
            RXMetadataErrorCode=SimpleNamespace(none=0, overflow=1),
        ),
    )
    monkeypatch.setattr(uhdworker, "uhd", fake_uhd)
    monkeypatch.setattr(uhdworker.time, "sleep", lambda seconds: events.append(f"sleep {seconds}"))
    configs = queue.Queue() if configs is None else configs
    messages = queue.Queue() if messages is None else messages
    fft_queue, demod_queue = queue_factory(), queue_factory()
    # 15 kS/s with a 1024-point FFT gives 1024-sample chunks.
    configs.put({"sdr_id": "radio", "sample_rate": 15e3, "center_freq": 100e6, "fft_size": 1024})
    uhdworker.uhd_worker_process(configs, messages, stopped, fft_queue, demod_queue)
    if not allow_errors:
        assert not [item for item in messages.queue if item["type"] == "error"]
    return fft_queue, demod_queue, messages


def test_worker_keeps_every_sample_across_short_reads(monkeypatch):
    stopped = threading.Event()
    produced = 0
    # Short reads, including ones far below a packet, must all be kept in order.
    read_sizes = iter([700, 100, 1, 223, 1024, 5, 1019, 4096])

    def receive(buffer, _metadata, _timeout):
        nonlocal produced
        count = min(next(read_sizes, 4096), buffer.shape[-1])
        buffer[0, :count] = np.arange(produced, produced + count)
        produced += count
        if produced >= 3 * 1024:
            stopped.set()
        return count

    fft_queue, demod_queue, _messages = _run_streaming_worker(monkeypatch, receive, stopped)

    chunks = [item["samples"] for item in demod_queue.queue]
    assert [len(chunk) for chunk in chunks] == [1024, 1024, 1024]
    assert np.array_equal(np.concatenate(chunks).real, np.arange(3 * 1024))
    assert [item["stream_start_sample"] for item in demod_queue.queue] == [0, 1024, 2048]
    # Both consumers get the same array; nothing is copied per queue.
    for fft_item, demod_item in zip(fft_queue.queue, demod_queue.queue):
        assert fft_item["samples"] is demod_item["samples"]
        assert fft_item["samples"].flags.c_contiguous
        assert fft_item["config"]["fft_size"] == 1024


def test_worker_queues_a_chunk_as_the_last_step_before_the_next_read(monkeypatch):
    stopped = threading.Event()
    events = []

    class RecordingQueue(queue.Queue):
        def put_nowait(self, item):
            events.append("queue")
            super().put_nowait(item)

    def receive(buffer, _metadata, _timeout):
        events.append("read")
        if events.count("read") == 3:
            stopped.set()
        return buffer.shape[-1]

    real_zeros = np.zeros

    def recording_zeros(*args, **kwargs):
        events.append("allocate")
        return real_zeros(*args, **kwargs)

    monkeypatch.setattr(uhdworker.np, "zeros", recording_zeros)

    _run_streaming_worker(monkeypatch, receive, stopped, RecordingQueue)

    # Allocation releases the GIL, so a chunk queued before it would let the
    # queue feeder threads stall the start of the next read.
    assert events == [
        "allocate",
        "read",
        "allocate",
        "queue",
        "queue",
        "read",
        "allocate",
        "queue",
        "queue",
        "read",
        # The final chunk is flushed when the loop ends.
        "queue",
        "queue",
    ]


@pytest.mark.parametrize(
    "update, tuned_hz, chunk_field, chunk_value",
    [
        ({"center_freq": 200e6}, 200e6, "center_freq", 200e6),
        ({"offset_freq": 5e3}, 100e6 + 5e3, "offset_freq_hz", 5e3),
        ({"ppm_error": 2}, 100e6 * (1 + 2e-6), "center_freq", 100e6 * (1 + 2e-6)),
    ],
)
def test_failed_retune_resumes_the_stream_and_is_retried_when_sent_again(
    monkeypatch, update, tuned_hz, chunk_field, chunk_value
):
    stopped = threading.Event()
    configs, events, tune_requests = queue.Queue(), [], []
    reads = 0

    def tune(frequency, _channel):
        tune_requests.append(frequency)
        # The first retune is refused by the device; the startup tune and the retry work.
        if len(tune_requests) == 2:
            raise RuntimeError("tune refused")

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        reads += 1
        if reads <= 2:
            # The same request twice: refused before read 2, retried before read 3.
            configs.put(dict(update))
        elif reads == 4:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, demod_queue, messages = _run_streaming_worker(
        monkeypatch, receive, stopped, configs=configs, set_rx_freq=tune, events=events
    )

    assert tune_requests == [100e6, pytest.approx(tuned_hz), pytest.approx(tuned_hz)]
    # Every pause is followed by a restart, including the one around the refused
    # tune; the final stop is the shutdown.
    commands = [event for event in events if event in ("start", "stop")]
    assert commands == ["start", "stop", "start", "stop", "start", "stop"]
    assert [item["type"] for item in messages.queue].count("config-failed") == 1
    # Chunks keep the old tuning after the refusal and carry the new one after the retry.
    values = [item[chunk_field] for item in demod_queue.queue]
    assert values[1] != pytest.approx(chunk_value)
    assert values[-1] == pytest.approx(chunk_value)
    assert reads == 4


class RestartRefusingStream:
    """Tracks whether RX runs and refuses a number of restarts after the first pause."""

    def __init__(self, refusals):
        self.refusals = refusals
        self.running = False
        self.paused_once = False

    def command(self, mode):
        if mode == "stop":
            self.running = False
            self.paused_once = True
        elif self.paused_once and self.refusals > 0:
            self.refusals -= 1
            raise RuntimeError("stream command refused")
        else:
            self.running = True


def test_failed_stream_restart_is_retried_before_the_next_read(monkeypatch):
    stopped = threading.Event()
    configs, events = queue.Queue(), []
    stream = RestartRefusingStream(refusals=1)
    reads = 0

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        # Reading a stopped stream only times out; the worker must not get here.
        assert stream.running
        reads += 1
        if reads == 1:
            configs.put({"center_freq": 200e6})
        elif reads == 3:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, demod_queue, messages = _run_streaming_worker(
        monkeypatch, receive, stopped, configs=configs, events=events, stream_command=stream.command
    )

    # Startup, the pause, the refused restart, the retry that works, the shutdown.
    commands = [event for event in events if event in ("start", "stop")]
    assert commands == ["start", "stop", "start", "start", "stop"]
    # The tune itself was accepted, and the stream carries it once it is back.
    assert [item["type"] for item in messages.queue].count("config-applied") == 1
    assert [item["center_freq"] for item in demod_queue.queue] == [100e6, 200e6, 200e6]


def test_worker_stops_with_an_error_when_the_stream_cannot_be_restarted(monkeypatch):
    stopped = threading.Event()
    configs, events = queue.Queue(), []
    stream = RestartRefusingStream(refusals=1000)
    reads = 0

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        assert stream.running
        reads += 1
        configs.put({"center_freq": 200e6})
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, _demod_queue, messages = _run_streaming_worker(
        monkeypatch,
        receive,
        stopped,
        configs=configs,
        events=events,
        stream_command=stream.command,
        allow_errors=True,
    )

    assert stopped.is_set()
    assert reads == 1
    errors = [item["message"] for item in messages.queue if item["type"] == "error"]
    assert errors == [
        "UHD RX stream could not be restarted after 3 attempts. Streaming has been stopped."
    ]
    # One start at startup, then exactly three refused restarts after the pause.
    assert [event for event in events if event == "start"] == ["start"] * 4
    # RX never came back, so the tune was never acknowledged as applied.
    assert "config-applied" not in [item["type"] for item in messages.queue]


def test_config_is_acknowledged_only_once_the_stream_is_running_again(monkeypatch):
    stopped = threading.Event()
    configs, messages = queue.Queue(), queue.Queue()
    stream = RestartRefusingStream(refusals=1)
    acknowledged_at_start = []
    reads = 0

    def stream_command(mode):
        if mode == "start":
            # How many acknowledgements the parent has seen when RX is asked to start.
            types = [item["type"] for item in messages.queue]
            acknowledged_at_start.append(types.count("config-applied"))
        stream.command(mode)

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        reads += 1
        if reads == 1:
            configs.put({"center_freq": 200e6, "config_revision": 7})
        elif reads == 3:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _run_streaming_worker(
        monkeypatch,
        receive,
        stopped,
        configs=configs,
        stream_command=stream_command,
        messages=messages,
    )

    # Startup, the refused restart, the retry that works: none had been acknowledged.
    assert acknowledged_at_start == [0, 0, 0]
    applied = [item for item in messages.queue if item["type"] == "config-applied"]
    assert [item["config_revision"] for item in applied] == [7]


@pytest.mark.parametrize(
    "update",
    [{"center_freq": 200e6}, {"offset_freq": 1e6}, {"ppm_error": 2.0}],
    ids=["center", "offset", "ppm"],
)
def test_successful_retune_publishes_the_measured_receiver_status(monkeypatch, update):
    stopped = threading.Event()
    configs = queue.Queue()
    reads = 0

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        reads += 1
        if reads == 1:
            configs.put(update)
        elif reads == 3:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, _demod_queue, messages = _run_streaming_worker(
        monkeypatch, receive, stopped, configs=configs
    )

    types = [item["type"] for item in messages.queue]
    assert "config-failed" not in types
    # One status at startup and one for the retune.
    assert types.count("receiver") == 2


def test_tuning_is_tracked_when_the_readback_after_an_accepted_tune_fails(monkeypatch):
    stopped = threading.Event()
    configs, tune_requests = queue.Queue(), []
    device = {"frequency": 100e6, "failing_readbacks": 0}
    reads = 0

    def tune(frequency, _channel):
        tune_requests.append(frequency)
        device["frequency"] = frequency
        if len(tune_requests) == 2:
            # The retune is accepted; only the readback straight after it fails.
            device["failing_readbacks"] = 1

    def read_frequency(_channel):
        if device["failing_readbacks"]:
            device["failing_readbacks"] -= 1
            raise RuntimeError("readback failed")
        return device["frequency"]

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        reads += 1
        if reads == 1:
            configs.put({"center_freq": 200e6})
        elif reads == 2:
            # An unrelated change must not tune the device back to the old frequency.
            configs.put({"fft_size": 1024, "gain": 20})
        elif reads == 4:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, demod_queue, messages = _run_streaming_worker(
        monkeypatch,
        receive,
        stopped,
        configs=configs,
        set_rx_freq=tune,
        get_rx_freq=read_frequency,
    )

    failures = [item for item in messages.queue if item["type"] == "config-failed"]
    assert len(failures) == 1
    assert failures[0]["measured_config"]["center_freq"] == 200e6
    assert tune_requests == [100e6, 200e6]
    # The samples after the tune are labelled with the frequency the device is on.
    chunks = list(demod_queue.queue)
    assert [item["center_freq"] for item in chunks] == [100e6, 200e6, 200e6, 200e6]
    assert [item["rf_center_freq_hz"] for item in chunks] == [100e6, 200e6, 200e6, 200e6]


def test_shutdown_stops_the_stream_before_waiting_for_the_parent(monkeypatch):
    stopped = threading.Event()
    events = []

    def receive(buffer, _metadata, _timeout):
        stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _run_streaming_worker(monkeypatch, receive, stopped, events=events)

    # The device must not keep streaming, unread, through the one-second pause.
    assert events.index("stop") < events.index("sleep 1")


@pytest.mark.parametrize(
    "device_args, expected",
    [
        ("", "num_recv_frames=128"),
        (None, "num_recv_frames=128"),
        ("type=b200,name=MyB210", "type=b200,name=MyB210,num_recv_frames=128"),
        # A value that is already set is not replaced.
        ("type=b200,num_recv_frames=64", "type=b200,num_recv_frames=64"),
        ("type=b200, num_recv_frames = 256", "type=b200,num_recv_frames = 256"),
    ],
)
def test_receive_buffer_is_added_to_the_device_arguments(device_args, expected):
    assert uhdworker.with_receive_buffer(device_args) == expected


def test_worker_opens_the_device_with_the_receive_buffer(monkeypatch):
    opened = []

    def open_device(args):
        # Stop once the arguments the device was opened with are recorded.
        opened.append(args)
        raise RuntimeError("stop here")

    monkeypatch.setattr(
        uhdworker, "uhd", SimpleNamespace(usrp=SimpleNamespace(MultiUSRP=open_device))
    )
    monkeypatch.setattr(uhdworker.time, "sleep", lambda _seconds: None)
    configs: queue.Queue = queue.Queue()
    configs.put({"sdr_id": "radio", "sample_rate": 1e6, "center_freq": 100e6})

    uhdworker.uhd_worker_process(configs, queue.Queue(), threading.Event())

    assert opened == ["num_recv_frames=128"]


RATE = 15e3


def _scripted_receive(script, stopped, stop_after, timestamps=True):
    """A device that follows `script`, then streams on without a break.

    Each step is ("read", device position, count), ("overflow",) or ("error",), which
    is any other receiver error. Samples carry their device position, so a test can
    see which ones reached a chunk. The worker is stopped once `stop_after` samples
    were delivered.
    """
    steps = iter(script)
    state = {"position": 0, "delivered": 0}

    def receive(buffer, metadata, _timeout):
        step = next(steps, None)
        if step == ("overflow",):
            metadata.error_code = 1
            metadata.strerror = lambda: "overflow"
            return 0
        if step == ("error",):
            metadata.error_code = 2
            metadata.strerror = lambda: "timeout"
            return 0
        start = step[1] if step else state["position"]
        count = min(step[2] if step else buffer.shape[-1], buffer.shape[-1])
        state["position"] = start + count
        if timestamps:
            metadata.has_time_spec = True
            metadata.time_spec = SimpleNamespace(
                get_full_secs=lambda: int(start // RATE),
                get_frac_secs=lambda: (start % RATE) / RATE,
            )
        buffer[0, :count] = np.arange(start, start + count)
        state["delivered"] += count
        if state["delivered"] >= stop_after:
            stopped.set()
        return count

    return receive


def _chunk_summary(demod_queue, count):
    """(length, start index, first sample's device position, flagged, lost) per chunk."""
    return [
        (
            len(item["samples"]),
            item["stream_start_sample"],
            int(item["samples"][0].real),
            item.get("stream_discontinuity", False),
            item.get("stream_lost_samples"),
        )
        for item in list(demod_queue.queue)[:count]
    ]


def test_overflow_cuts_the_chunk_and_the_next_one_reports_the_loss(monkeypatch):
    stopped = threading.Event()
    # 600 samples, an overflow that drops 250, then an unbroken stream from 850.
    receive = _scripted_receive(
        [("read", 0, 600), ("overflow",), ("read", 850, 1024)], stopped, stop_after=600 + 2 * 1024
    )

    _fft_queue, demod_queue, _messages = _run_streaming_worker(monkeypatch, receive, stopped)

    # The chunk before the loss is delivered short and continuous. The one after it
    # starts 250 samples later in the stream and says so.
    assert _chunk_summary(demod_queue, 3) == [
        (600, 0, 0, False, None),
        (1024, 850, 850, True, 250),
        (1024, 1874, 1874, False, None),
    ]


def test_overflow_before_any_sample_of_a_chunk_delivers_no_short_chunk(monkeypatch):
    stopped = threading.Event()
    # A full chunk, then an overflow that drops 100 samples at the chunk boundary.
    receive = _scripted_receive(
        [("read", 0, 1024), ("overflow",), ("read", 1124, 1024)], stopped, stop_after=2 * 1024
    )

    _fft_queue, demod_queue, _messages = _run_streaming_worker(monkeypatch, receive, stopped)

    assert _chunk_summary(demod_queue, 2) == [
        (1024, 0, 0, False, None),
        (1024, 1124, 1124, True, 100),
    ]


def test_overflow_without_device_timestamps_is_flagged_with_an_unknown_loss(monkeypatch):
    stopped = threading.Event()
    receive = _scripted_receive(
        [("read", 0, 600), ("overflow",), ("read", 850, 1024)],
        stopped,
        stop_after=600 + 1024,
        timestamps=False,
    )

    _fft_queue, demod_queue, _messages = _run_streaming_worker(monkeypatch, receive, stopped)

    # The loss cannot be measured, so the index does not jump, but the cut and the
    # flag still tell consumers that the stream is not continuous here.
    assert _chunk_summary(demod_queue, 2) == [
        (600, 0, 0, False, None),
        (1024, 600, 850, True, 0),
    ]

    # Follow the real worker messages through fanout. Decoders consume the generic
    # discontinuity flag, since neither the index nor iq_sequence jumps here.
    broadcaster = IQBroadcaster(demod_queue, "radio")
    decoder_queue = broadcaster.subscribe("decoder:test", maxsize=3)
    broadcaster.start()
    try:
        received = [decoder_queue.get(timeout=5) for _ in range(2)]
    finally:
        broadcaster.stop()
        broadcaster.join(timeout=5)

    assert [message["iq_sequence"] for message in received] == [1, 2]
    assert [bool(message.get("discontinuity")) for message in received] == [False, True]
    assert broadcaster.stats["stream_discontinuities"] == 1


def _chunks_after(monkeypatch, script, count, stop_after, timestamps=True):
    stopped = threading.Event()
    receive = _scripted_receive(script, stopped, stop_after=stop_after, timestamps=timestamps)
    _fft_queue, demod_queue, _messages = _run_streaming_worker(monkeypatch, receive, stopped)
    return _chunk_summary(demod_queue, count)


def test_an_error_after_part_of_a_chunk_keeps_the_samples_read_before_it(monkeypatch):
    # 600 samples, an error, and the device streams on from 600 without a break.
    chunks = _chunks_after(monkeypatch, [("read", 0, 600), ("error",)], 3, 600 + 2 * 1024)

    # Nothing is thrown away and nothing is missing, so no chunk is flagged.
    assert chunks == [
        (600, 0, 0, False, None),
        (1024, 600, 600, False, None),
        (1024, 1624, 1624, False, None),
    ]


def test_samples_missing_after_an_error_are_measured_on_the_device_clock(monkeypatch):
    # 600 samples, an error, and the device goes on at 850: 250 samples are missing.
    script = [("read", 0, 600), ("error",), ("read", 850, 1024)]

    chunks = _chunks_after(monkeypatch, script, 3, 600 + 2 * 1024)

    assert chunks == [
        (600, 0, 0, False, None),
        (1024, 850, 850, True, 250),
        (1024, 1874, 1874, False, None),
    ]


@pytest.mark.parametrize(
    ("resumes_at", "second_chunk"),
    [(1124, (1024, 1124, 1124, True, 100)), (1024, (1024, 1024, 1024, False, None))],
)
def test_an_error_between_two_chunks_delivers_no_short_chunk(monkeypatch, resumes_at, second_chunk):
    script = [("read", 0, 1024), ("error",), ("read", resumes_at, 1024)]

    chunks = _chunks_after(monkeypatch, script, 2, 2 * 1024)

    assert chunks == [(1024, 0, 0, False, None), second_chunk]


def test_an_error_without_device_timestamps_keeps_the_samples_and_cannot_show_a_loss(
    monkeypatch,
):
    script = [("read", 0, 600), ("error",), ("read", 850, 1024)]

    chunks = _chunks_after(monkeypatch, script, 2, 600 + 1024, timestamps=False)

    # Unlike an overflow, the error does not say that samples are missing.
    assert chunks == [(600, 0, 0, False, None), (1024, 600, 850, False, None)]


def test_an_error_before_the_first_sample_of_the_stream_is_not_a_gap(monkeypatch):
    # The device clock does not start at zero, and there is no sample before to compare with.
    chunks = _chunks_after(monkeypatch, [("error",), ("read", 5000, 1024)], 1, 1024)

    assert chunks == [(1024, 0, 5000, False, None)]


@pytest.mark.parametrize("order", [[("error",), ("overflow",)], [("overflow",), ("error",)]])
def test_an_overflow_next_to_another_error_is_still_a_gap(monkeypatch, order):
    # The device goes on where it left off, so nothing can be measured as missing.
    script = [("read", 0, 600), *order, ("read", 600, 1024)]

    chunks = _chunks_after(monkeypatch, script, 2, 600 + 1024)

    assert chunks == [(600, 0, 0, False, None), (1024, 600, 600, True, 0)]


def test_the_device_clock_is_read_only_at_the_first_sample_after_an_error(monkeypatch):
    # An error with nothing missing, and later a jump of the device clock with no error.
    script = [("read", 0, 600), ("error",), ("read", 600, 1024), ("read", 1624, 500)]
    script.append(("read", 9000, 524))

    chunks = _chunks_after(monkeypatch, script, 4, 600 + 3 * 1024)

    # A jump that no error announced is inside a chunk. The stream index does not follow it.
    assert chunks == [
        (600, 0, 0, False, None),
        (1024, 600, 600, False, None),
        (1024, 1624, 1624, False, None),
        (1024, 2648, 9524, False, None),
    ]


def test_a_retune_pause_is_not_reported_as_a_loss(monkeypatch):
    stopped = threading.Event()
    configs = queue.Queue()
    reads = 0
    position = 0

    def receive(buffer, metadata, _timeout):
        nonlocal reads, position
        reads += 1
        if reads == 1:
            configs.put({"center_freq": 200e6})
        elif reads == 2:
            # The device clock ran on while RX was paused for the retune.
            position += 5000
        elif reads == 3:
            stopped.set()
        start, count = position, buffer.shape[-1]
        position += count
        metadata.has_time_spec = True
        metadata.time_spec = SimpleNamespace(
            get_full_secs=lambda: int(start // RATE), get_frac_secs=lambda: (start % RATE) / RATE
        )
        buffer[0, :count] = np.arange(start, start + count)
        return count

    _fft_queue, demod_queue, _messages = _run_streaming_worker(
        monkeypatch, receive, stopped, configs=configs
    )

    chunks = list(demod_queue.queue)
    assert [item["stream_start_sample"] for item in chunks] == [0, 1024, 2048]
    assert not [item for item in chunks if item.get("stream_discontinuity")]


def _inexact_rate(requests, refuse_first=None, fail_first_readback=None):
    """A rate setter and readback that report a fraction of a hertz below the request.

    Every request is added to `requests`. The first request for `refuse_first` is refused.
    The first readback at `fail_first_readback` raises after the setter succeeds.
    """
    accepted = [15e3]

    def set_rate(rate, _channel):
        requests.append(rate)
        if rate == refuse_first and requests.count(rate) == 1:
            raise RuntimeError("rate refused")
        accepted.append(rate)

    readback_failed = False

    def read_rate(_channel):
        nonlocal readback_failed
        if accepted[-1] == fail_first_readback and not readback_failed:
            readback_failed = True
            raise RuntimeError("rate readback failed")
        return accepted[-1] - 0.0075

    return set_rate, read_rate


def _run_with_updates(monkeypatch, updates, set_rate, get_rate, messages=None, chunks=None):
    """Send one update before each of the first reads, then stop. Returns the stream commands."""
    stopped = threading.Event()
    configs, events = queue.Queue(), []
    reads = 0

    def receive(buffer, _metadata, _timeout):
        nonlocal reads
        reads += 1
        if reads <= len(updates):
            configs.put(dict(updates[reads - 1]))
        elif reads == len(updates) + 2:
            stopped.set()
        buffer[:] = 0
        return buffer.shape[-1]

    _fft_queue, demod_queue, _messages = _run_streaming_worker(
        monkeypatch,
        receive,
        stopped,
        configs=configs,
        events=events,
        messages=messages,
        set_rx_rate=set_rate,
        get_rx_rate=get_rate,
    )
    if chunks is not None:
        chunks.extend(demod_queue.queue)
    return [event for event in events if event in ("start", "stop")]


@pytest.mark.parametrize(
    "updates, expected_rates, expected_commands",
    [
        # Another setting changes and the rate is the one already requested.
        ([{"gain": 30}], [15e3], ["start", "stop"]),
        ([{"sample_rate": 15e3, "gain": 30}], [15e3], ["start", "stop"]),
        # A real rate change is applied once, with the stream paused around it,
        # and the new rate is the one remembered.
        ([{"sample_rate": 30e3}], [15e3, 30e3], ["start", "stop", "start", "stop"]),
        ([{"sample_rate": 30e3}, {"gain": 30}], [15e3, 30e3], ["start", "stop", "start", "stop"]),
        # A reference change sets the rate itself, and it is not set a second time.
        (
            [{"sample_rate": 30e3, "sdr_settings": {"uhd": {"clockSource": "internal"}}}],
            [15e3, 30e3],
            ["start", "stop", "start", "stop"],
        ),
    ],
)
def test_stream_is_paused_only_for_a_new_sample_rate(
    monkeypatch, updates, expected_rates, expected_commands
):
    rate_requests = []

    commands = _run_with_updates(monkeypatch, updates, *_inexact_rate(rate_requests))

    assert rate_requests == expected_rates
    assert commands == expected_commands


def test_a_refused_sample_rate_is_tried_again_when_it_is_sent_again(monkeypatch):
    rate_requests = []
    messages = queue.Queue()

    _run_with_updates(
        monkeypatch,
        [{"sample_rate": 30e3}, {"sample_rate": 30e3}],
        *_inexact_rate(rate_requests, refuse_first=30e3),
        messages=messages,
    )

    assert rate_requests == [15e3, 30e3, 30e3]
    assert [item["type"] for item in messages.queue].count("config-failed") == 1


def test_a_rate_whose_readback_failed_is_retried(monkeypatch):
    rate_requests, chunks = [], []
    messages = queue.Queue()

    _run_with_updates(
        monkeypatch,
        [{"sample_rate": 30e3, "config_revision": 1}, {"sample_rate": 30e3, "config_revision": 2}],
        *_inexact_rate(rate_requests, fail_first_readback=30e3),
        messages=messages,
        chunks=chunks,
    )

    assert [message["type"] for message in messages.queue].count("config-failed") == 1
    assert [
        message["config_revision"]
        for message in messages.queue
        if message["type"] == "config-applied"
    ] == [2]
    assert chunks[-1]["sample_rate"] == 30e3 - 0.0075
    assert rate_requests == [15e3, 30e3, 30e3]
