import queue
import struct
import threading

import numpy as np
import pytest

from tests.testrtltcp import FakeServerSocket
from workers import rtlsdrworker
from workers.rtlsdrtcpclient import RtlSdrTcpClient


def _replace_worker_pause(monkeypatch, on_pause):
    """Call `on_pause` where the worker would pause.

    `time.sleep` is the same function for every thread in the process. A thread that
    another test left running keeps its real pause, so it is not taken for the worker.
    """
    worker_thread = threading.get_ident()
    real_sleep = rtlsdrworker.time.sleep

    def pause(seconds):
        if threading.get_ident() == worker_thread:
            on_pause()
        else:
            real_sleep(seconds)

    monkeypatch.setattr(rtlsdrworker.time, "sleep", pause)


@pytest.mark.parametrize("connection_type", ["usb", "tcp"])
def test_worker_open_failure_keeps_native_error_and_device_context(monkeypatch, connection_type):
    if connection_type == "usb":
        from rtlsdr.rtlsdr import LibUSBError

        native_error = LibUSBError(-6, "Could not open SDR")

        def fail_open(**_kwargs):
            raise native_error

        monkeypatch.setattr(rtlsdrworker, "UsbRtlSdr", fail_open)
        config = {"connection_type": "usb", "serial_number": "00000001"}
        expected = "RTL-SDR USB opening device failed (serial=00000001)"
        native_text = "LIBUSB_ERROR_BUSY (-6): Resource busy"
    else:
        native_error = ConnectionRefusedError(111, "Connection refused")

        class RefusedClient:
            def __init__(self, **_kwargs):
                pass

            def connect(self):
                raise native_error

        monkeypatch.setattr(rtlsdrworker, "RtlSdrTcpClient", RefusedClient)
        config = {"connection_type": "tcp", "host": "radio.local", "port": 1234}
        expected = "RTL-SDR TCP opening device failed (endpoint=radio.local:1234)"
        native_text = "ConnectionRefusedError: [Errno 111] Connection refused"

    monkeypatch.setattr(rtlsdrworker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put({"sdr_id": "rtl", "client_id": "viewer", **config})
    data_queue = queue.Queue()

    rtlsdrworker.rtlsdr_worker_process(config_queue, data_queue, threading.Event())

    error = data_queue.get_nowait()
    assert error["type"] == "error"
    assert expected in error["message"]
    assert native_text in error["message"]


def test_worker_read_failure_keeps_usb_code_and_serial(monkeypatch):
    from rtlsdr.rtlsdr import LibUSBError

    stop_event = threading.Event()

    class FailingDevice:
        def set_manual_gain_enabled(self, _enabled):
            pass

        def set_agc_mode(self, _enabled):
            pass

        def set_bias_tee(self, _enabled):
            pass

        def read_bytes_async(self, _callback, _num_bytes):
            raise LibUSBError(-4, "Could not read samples")

        def close(self):
            pass

    monkeypatch.setattr(rtlsdrworker, "UsbRtlSdr", lambda **_kwargs: FailingDevice())
    # The worker pauses after reporting a read failure; stop it there.
    _replace_worker_pause(monkeypatch, stop_event.set)
    config_queue = queue.Queue()
    config_queue.put(
        {
            "sdr_id": "rtl",
            "client_id": "viewer",
            "connection_type": "usb",
            "serial_number": "00000001",
        }
    )
    data_queue = queue.Queue()

    rtlsdrworker.rtlsdr_worker_process(config_queue, data_queue, stop_event)

    errors = [message for message in list(data_queue.queue) if message["type"] == "error"]
    assert len(errors) == 1
    assert "RTL-SDR USB reading samples failed (serial=00000001)" in errors[0]["message"]
    assert "LIBUSB_ERROR_NO_DEVICE (-4): No such device" in errors[0]["message"]


def test_tcp_client_rejects_wrong_protocol_header(monkeypatch):
    class WrongServer:
        def __init__(self):
            self.closed = False

        def settimeout(self, _timeout):
            pass

        def connect(self, _address):
            pass

        def recv(self, _size):
            return struct.pack("!4sII", b"HTTP", 0, 0)

        def close(self):
            self.closed = True

    socket = WrongServer()
    monkeypatch.setattr("workers.rtlsdrtcpclient.socket.socket", lambda *_args: socket)
    client = RtlSdrTcpClient("radio.local", 1234)

    with pytest.raises(ValueError, match="expected b'RTL0', received b'HTTP'"):
        client.connect()

    assert socket.closed


@pytest.fixture(autouse=True)
def buffer_resets(monkeypatch):
    """The fake devices have no native handle; record the buffer resets instead."""
    resets: list = []
    monkeypatch.setattr(rtlsdrworker, "reset_usb_buffer", resets.append)
    return resets


@pytest.fixture(autouse=True)
def usb_io(monkeypatch):
    monkeypatch.setattr(
        rtlsdrworker,
        "read_usb_async",
        lambda sdr, callback, size: sdr.read_bytes_async(callback, size),
    )
    monkeypatch.setattr(
        rtlsdrworker.rtlsdr.librtlsdr, "rtlsdr_cancel_async", lambda sdr: sdr.cancel_async()
    )


def _counter_bytes(count, start=0):
    """Bytes counting up modulo 256, like the dongle's test mode."""
    return (np.arange(start, start + count) % 256).astype(np.uint8).tobytes()


class FakeUsbDevice:
    """Delivers the given blocks through the asynchronous reader, then idles until cancelled."""

    def __init__(self, blocks, events=None):
        self.dev_p = self
        self.blocks = blocks
        self.events = events if events is not None else []
        self.cancelled = threading.Event()
        self.sample_rate = 0.0
        self.center_freq = 0.0
        self.gain = 0.0

    def read_bytes_async(self, callback, num_bytes):
        self.block_bytes = num_bytes
        callback(b"\xff" * num_bytes)
        for block in self.blocks:
            callback(block)
        self.cancelled.wait(5)

    def cancel_async(self):
        self.events.append("cancel")
        self.cancelled.set()
        return 0

    def set_manual_gain_enabled(self, _enabled):
        pass

    def set_agc_mode(self, _enabled):
        pass

    def set_bias_tee(self, _enabled):
        pass

    def close(self):
        self.events.append("close")


class StagedUsbDevice(FakeUsbDevice):
    """Delivers its batches of blocks one at a time, each when the test releases it."""

    def __init__(self, batches, events=None):
        super().__init__([], events)
        self.batches = batches
        self.releases = [threading.Event() for _ in batches]
        self.delivered = [threading.Event() for _ in batches]
        self.releases[0].set()

    def read_bytes_async(self, callback, num_bytes):
        callback(b"\xff" * num_bytes)
        for batch, release, delivered in zip(self.batches, self.releases, self.delivered):
            release.wait(5)
            for block in batch:
                callback(block)
            delivered.set()
        self.cancelled.wait(5)

    def deliver(self, index):
        self.releases[index].set()
        assert self.delivered[index].wait(5)


def _started_reader(device):
    reader = rtlsdrworker.UsbSampleReader(device)
    reader.start()
    return reader


def test_bytes_to_iq_scales_like_the_library():
    iq = rtlsdrworker.bytes_to_iq(bytes([0, 255, 255, 0]), 4)

    assert iq.dtype == np.complex64
    assert iq.tolist() == [complex(-1, 1), complex(1, -1)]


def test_usb_reader_joins_blocks_into_contiguous_chunks():
    stream = _counter_bytes(1200)
    device = FakeUsbDevice([stream[:500], stream[500:1000], stream[1000:]])
    reader = _started_reader(device)

    # Chunk boundaries do not line up with block boundaries.
    chunks = [reader.read(200), reader.read(200), reader.read(200)]
    reader.stop()

    assert device.block_bytes == rtlsdrworker.USB_BLOCK_BYTES
    assert np.array_equal(np.concatenate(chunks), rtlsdrworker.bytes_to_iq(stream, 1200))


def test_usb_reader_starts_after_the_first_usb_block():
    stream = _counter_bytes(400)
    reader = _started_reader(FakeUsbDevice([stream]))
    try:
        assert np.array_equal(reader.read(200), rtlsdrworker.bytes_to_iq(stream, 400))
        assert reader.take_gap() == 0
        assert reader.lost_samples == 0
    finally:
        assert reader.stop()


def test_usb_reader_returns_nothing_until_a_whole_chunk_has_arrived():
    device = FakeUsbDevice([_counter_bytes(100)])
    reader = _started_reader(device)

    assert reader.read(200, timeout=0.05) is None
    reader.stop()


def test_usb_reader_counts_the_samples_it_has_to_discard(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "MAX_PENDING_BLOCKS", 2)
    device = FakeUsbDevice([_counter_bytes(100)] * 5)
    reader = _started_reader(device)

    # Nothing takes the blocks, so only the first two fit.
    assert reader.read(1000, timeout=0.2) is None
    reader.stop()

    assert reader.lost_samples == 150


def test_usb_reader_reports_where_samples_were_dropped(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "MAX_PENDING_BLOCKS", 2)
    # Blocks of 200 samples. Only the first two of the first batch fit; the next two
    # (400 samples) are dropped, and the fifth arrives once there is room again.
    stream = _counter_bytes(5 * 400)
    blocks = [stream[start : start + 400] for start in range(0, len(stream), 400)]
    device = StagedUsbDevice([blocks[:4], blocks[4:]])
    reader = _started_reader(device)
    assert device.delivered[0].wait(5)

    first = reader.read(150)
    first_gap = reader.take_gap()
    device.deliver(1)
    second = reader.read(150)
    second_gap = reader.take_gap()
    third = reader.read(150)
    third_gap = reader.take_gap()
    reader.stop()

    # The first two chunks come from before the hole and are contiguous.
    assert (first_gap, second_gap) == (0, 0)
    assert np.array_equal(np.concatenate([first, second]), rtlsdrworker.bytes_to_iq(stream, 600))
    # 100 samples were left before the hole, too few for a chunk; they go with the 400
    # dropped ones, and the third chunk starts on the block after the hole.
    assert third_gap == 500
    assert np.array_equal(third, rtlsdrworker.bytes_to_iq(blocks[4], 300))
    assert reader.lost_samples == 500
    assert reader.take_gap() == 0


def test_usb_reader_empties_the_device_buffer_before_the_read_starts(buffer_resets):
    seen = []

    class RecordingDevice(FakeUsbDevice):
        def read_bytes_async(self, callback, num_bytes):
            seen.append(list(buffer_resets))
            super().read_bytes_async(callback, num_bytes)

    device = RecordingDevice([_counter_bytes(400)])
    reader = _started_reader(device)
    reader.read(100)
    reader.stop()

    # Without the reset the stream starts with whatever the dongle buffered since open.
    assert seen == [[device]]


def test_usb_reader_stop_reports_a_thread_that_does_not_end(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "READER_STOP_TIMEOUT", 0.05)

    class StuckDevice(FakeUsbDevice):
        def cancel_async(self):
            self.events.append("cancel")
            return 0

    device = StuckDevice([_counter_bytes(400)])
    reader = _started_reader(device)
    reader.read(100)

    assert reader.stop() is False
    # Let the reader thread go, after which a stop succeeds.
    device.cancelled.set()
    reader._thread.join(5)
    assert reader.stop() is True


def test_usb_reader_drops_buffered_samples_when_drained():
    device = FakeUsbDevice([_counter_bytes(600)])
    reader = _started_reader(device)

    assert len(reader.read(100)) == 100
    reader.drain()

    assert reader.read(100, timeout=0.05) is None
    reader.stop()


def test_usb_reader_keeps_overflow_markers_and_discarded_samples_when_drained(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "MAX_PENDING_BLOCKS", 2)
    block = _counter_bytes(400)
    device = StagedUsbDevice([[block] * 3, [block], [block]])
    reader = _started_reader(device)
    try:
        assert device.delivered[0].wait(5)
        assert len(reader.read(150)) == 150
        device.deliver(1)

        reader.drain()
        device.deliver(2)

        assert len(reader.read(200)) == 200
        assert reader.take_gap() == 50 + 200 + 200 + 200
        assert reader.lost_samples == 200
    finally:
        assert reader.stop()


def test_usb_reader_shutdown_during_buffer_reset_does_not_cancel_or_start_a_read(monkeypatch):
    reset_started = threading.Event()
    finish_reset = threading.Event()

    def slow_reset(_sdr):
        reset_started.set()
        finish_reset.wait(5)

    monkeypatch.setattr(rtlsdrworker, "reset_usb_buffer", slow_reset)
    monkeypatch.setattr(rtlsdrworker, "READER_STOP_TIMEOUT", 0.05)
    device = FakeUsbDevice([])
    reader = _started_reader(device)
    try:
        assert reset_started.wait(5)
        assert reader.stop() is False
    finally:
        finish_reset.set()
        reader._thread.join(5)

    assert reader.stop()
    assert not hasattr(device, "block_bytes")
    assert device.events == []


def test_usb_reader_retries_cancel_when_the_native_read_is_not_ready(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "READER_STOP_TIMEOUT", 0.5)
    read_entered = threading.Event()
    attempts = []

    class StartingDevice(FakeUsbDevice):
        def read_bytes_async(self, _callback, _num_bytes):
            read_entered.set()
            self.cancelled.wait(5)

        def cancel_async(self):
            attempts.append(1)
            if len(attempts) == 1:
                return -2
            return super().cancel_async()

    device = StartingDevice([])
    reader = _started_reader(device)
    assert read_entered.wait(5)
    try:
        assert reader.stop()
        assert len(attempts) == 2
    finally:
        device.cancelled.set()


def test_usb_reader_reports_a_stream_that_ended_on_its_own():
    class EndedDevice(FakeUsbDevice):
        def read_bytes_async(self, _callback, _num_bytes):
            return

    reader = _started_reader(EndedDevice([]))

    with pytest.raises(IOError, match="ended unexpectedly"):
        reader.read(100, timeout=0.05)


def _run_usb_worker(
    monkeypatch,
    device,
    chunks_wanted,
    events,
    on_chunk=None,
    config_queue=None,
    demod_queue=None,
    start_config=None,
):
    """Run the worker on a fake USB device until it has published the wanted chunks.

    `on_chunk(count)` is called after each published chunk. `demod_queue` receives the
    demodulator chunks. `start_config` is added to the configuration the worker starts with.
    """
    stop_event = threading.Event()

    class StoppingQueue(queue.Queue):
        def put_nowait(self, item):
            super().put_nowait(item)
            if on_chunk is not None:
                on_chunk(self.qsize())
            if self.qsize() == chunks_wanted:
                stop_event.set()

    monkeypatch.setattr(rtlsdrworker, "UsbRtlSdr", lambda **_kwargs: device)
    _replace_worker_pause(monkeypatch, lambda: events.append("sleep"))
    if config_queue is None:
        config_queue = queue.Queue()
    # 30 kS/s gives chunks of 2048 samples.
    config_queue.put(
        {
            "sdr_id": "rtl",
            "client_id": "viewer",
            "connection_type": "usb",
            "serial_number": "00000001",
            "sample_rate": 30000,
            "fft_size": 1024,
            **(start_config or {}),
        }
    )
    data_queue: queue.Queue = queue.Queue()
    iq_queue = StoppingQueue()

    rtlsdrworker.rtlsdr_worker_process(config_queue, data_queue, stop_event, iq_queue, demod_queue)

    return list(iq_queue.queue), list(data_queue.queue)


def test_worker_publishes_usb_samples_without_gaps(monkeypatch):
    stream = _counter_bytes(3 * 4096)
    blocks = [stream[start : start + 3000] for start in range(0, len(stream), 3000)]
    device = FakeUsbDevice(blocks)
    monkeypatch.setattr(rtlsdrworker, "remove_dc_offset", lambda samples: samples)

    chunks, messages = _run_usb_worker(monkeypatch, device, 3, [])

    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 2048, 4096]
    published = np.concatenate([chunk["samples"] for chunk in chunks])
    assert np.array_equal(published, rtlsdrworker.bytes_to_iq(stream, len(stream)))
    assert not [message for message in messages if message["type"] == "error"]


def test_worker_gives_both_queues_the_same_chunk(monkeypatch):
    stream = _counter_bytes(2 * 4096, start=7)
    blocks = [stream[start : start + 4096] for start in range(0, len(stream), 4096)]
    demod_queue = queue.Queue()

    frames, messages = _run_usb_worker(
        monkeypatch, FakeUsbDevice(blocks), 2, [], demod_queue=demod_queue
    )
    chunks = list(demod_queue.queue)

    assert len(frames) == len(chunks) == 2
    for frame, chunk, block in zip(frames, chunks, blocks):
        assert frame["samples"] is chunk["samples"]
        expected = rtlsdrworker.remove_dc_offset(rtlsdrworker.bytes_to_iq(block, len(block)))
        assert np.array_equal(chunk["samples"], expected)
    assert not [message for message in messages if message["type"] == "error"]


@pytest.mark.parametrize(
    "change, error",
    [
        ({"sample_rate": 60000}, "Could not set sample rate"),
        ({"center_freq": 200e6}, "Could not set center_freq"),
        ({"offset_freq": 5000}, "Could not set center_freq"),
        ({"tuner_agc": False, "gain": 30}, "Could not set gain"),
    ],
)
def test_rejected_usb_setting_keeps_the_reader_and_last_accepted_configuration(
    monkeypatch, change, error
):
    configs = queue.Queue()
    events = []
    block = _counter_bytes(4096)
    native = rtlsdrworker.rtlsdr.librtlsdr

    class DeviceWithNativeSettings(rtlsdrworker.UsbRtlSdr):
        def __init__(self):
            self.dev_p = FakeUsbDevice([block, block], events)
            self.device_opened = True
            self.gain_values = [254, 300]

        def read_bytes_async(self, callback, size):
            self.dev_p.read_bytes_async(callback, size)
            events.append("reader returned")

    # Exercise pyrtlsdr's real setting methods. Each rejected native call tries
    # to close the device itself before raising LibUSBError.
    def accept_only(accepted):
        def set_value(_device, value):
            return 0 if value == accepted else -2

        return set_value

    monkeypatch.setattr(native, "rtlsdr_set_sample_rate", accept_only(30000))
    monkeypatch.setattr(native, "rtlsdr_get_sample_rate", lambda _device: 30000)
    monkeypatch.setattr(native, "rtlsdr_set_center_freq", accept_only(100000000))
    monkeypatch.setattr(native, "rtlsdr_get_center_freq", lambda _device: 100000000)
    monkeypatch.setattr(native, "rtlsdr_set_tuner_gain_mode", lambda _device, _mode: 0)
    monkeypatch.setattr(native, "rtlsdr_set_tuner_gain", accept_only(254))
    monkeypatch.setattr(native, "rtlsdr_get_tuner_gain", lambda _device: 254)
    monkeypatch.setattr(native, "rtlsdr_set_agc_mode", lambda _device, _enabled: 0)
    monkeypatch.setattr(native, "rtlsdr_set_bias_tee", lambda _device, _enabled: 0)
    monkeypatch.setattr(native, "rtlsdr_close", lambda _device: events.append("close"))

    def update_after_first_chunk(count):
        if count == 1:
            configs.put(change)

    device = DeviceWithNativeSettings()
    chunks, messages = _run_usb_worker(
        monkeypatch, device, 2, events, on_chunk=update_after_first_chunk, config_queue=configs
    )

    errors = [message["message"] for message in messages if message["type"] == "error"]
    assert len(errors) == 1
    assert error in errors[0]
    assert events == ["cancel", "reader returned", "sleep", "close"]
    assert [chunk["sample_rate"] for chunk in chunks] == [30000, 30000]
    assert [chunk["center_freq"] for chunk in chunks] == [100e6, 100e6]
    assert [chunk["offset_freq_hz"] for chunk in chunks] == [0, 0]
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 2048]


def test_worker_leaves_a_hole_in_the_numbering_where_samples_were_dropped(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "MAX_PENDING_BLOCKS", 2)
    monkeypatch.setattr(rtlsdrworker, "remove_dc_offset", lambda samples: samples)
    # One block per chunk of 2048 samples. Blocks three and four find the queue full.
    stream = _counter_bytes(5 * 4096)
    blocks = [stream[start : start + 4096] for start in range(0, len(stream), 4096)]
    device = StagedUsbDevice([blocks[:4], blocks[4:]])

    # Hold the worker back until the first batch has arrived, so the drop is certain.
    start_reader = rtlsdrworker.UsbSampleReader.start

    def start_and_wait(reader):
        start_reader(reader)
        assert device.delivered[0].wait(5)

    monkeypatch.setattr(rtlsdrworker.UsbSampleReader, "start", start_and_wait)

    # The fifth block arrives after the two buffered chunks have gone out.
    def release_after_two(count):
        if count == 2:
            device.deliver(1)

    chunks, messages = _run_usb_worker(monkeypatch, device, 3, [], on_chunk=release_after_two)

    assert [chunk["stream_chunk_id"] for chunk in chunks] == [0, 1, 2]
    # 4096 samples are missing between the second chunk and the third.
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 2048, 8192]
    assert np.array_equal(chunks[2]["samples"], rtlsdrworker.bytes_to_iq(blocks[4], 4096))
    assert not [message for message in messages if message["type"] == "error"]


def test_worker_does_not_close_the_device_while_the_reader_is_still_running(monkeypatch):
    monkeypatch.setattr(rtlsdrworker, "READER_STOP_TIMEOUT", 0.05)
    events: list = []

    class StuckDevice(FakeUsbDevice):
        def cancel_async(self):
            self.events.append("cancel")
            return 0

    device = StuckDevice([_counter_bytes(4096)], events)

    _run_usb_worker(monkeypatch, device, 1, events)
    device.cancelled.set()

    # Closing would free the USB handle under the thread that is still reading it.
    assert events == ["cancel", "sleep"]


def test_worker_stops_the_usb_stream_before_the_shutdown_pause(monkeypatch):
    events: list = []
    device = FakeUsbDevice([_counter_bytes(4096)], events)

    _run_usb_worker(monkeypatch, device, 1, events)

    assert events == ["cancel", "sleep", "close"]


def test_a_pause_in_another_thread_is_not_taken_for_the_workers(monkeypatch):
    events: list = []
    device = FakeUsbDevice([_counter_bytes(4096)], events)
    done = threading.Event()
    paused = threading.Event()
    waits: list = []

    def bystander():
        # Stands for a thread that another test left running.
        while not done.is_set():
            started = rtlsdrworker.time.monotonic()
            rtlsdrworker.time.sleep(0.02)
            waits.append(rtlsdrworker.time.monotonic() - started)
            paused.set()

    def wait_for_the_bystander(_count):
        paused.clear()
        assert paused.wait(5)

    thread = threading.Thread(target=bystander, daemon=True)
    thread.start()
    try:
        _run_usb_worker(monkeypatch, device, 1, events, on_chunk=wait_for_the_bystander)
    finally:
        done.set()
        thread.join(5)

    assert events == ["cancel", "sleep", "close"]
    # The other thread kept its real pause.
    assert min(waits) >= 0.01


def test_worker_reads_rtl_tcp_without_the_usb_reader(monkeypatch):
    stop_event = threading.Event()
    reads = []

    class TcpDevice:
        sample_rate = 0.0
        center_freq = 0.0
        gain = 0.0

        def __init__(self, **_kwargs):
            pass

        def connect(self):
            return True

        def set_manual_gain_enabled(self, _enabled):
            pass

        def set_agc_mode(self, _enabled):
            pass

        def set_bias_tee(self, _enabled):
            pass

        def read_samples(self, count):
            reads.append(count)
            stop_event.set()
            return np.zeros(count, dtype=np.complex64)

        def close(self):
            pass

    monkeypatch.setattr(rtlsdrworker, "RtlSdrTcpClient", TcpDevice)
    monkeypatch.setattr(rtlsdrworker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put(
        {"sdr_id": "rtl", "connection_type": "tcp", "sample_rate": 30000, "fft_size": 1024}
    )
    iq_queue: queue.Queue = queue.Queue()

    rtlsdrworker.rtlsdr_worker_process(config_queue, queue.Queue(), stop_event, iq_queue)

    assert reads == [2048]
    assert iq_queue.qsize() == 1


@pytest.mark.parametrize(
    "switches, expected",
    [
        # Switching to manual gain sets the gain to 0 dB, so the chosen gain has to come last.
        # pyrtlsdr switches once more by itself before it sets a gain.
        ({}, [("gain mode", 1), ("gain mode", 1), ("gain", 254), ("rtl agc", 0), ("bias tee", 0)]),
        ({"tuner_agc": True}, [("gain mode", 0), ("rtl agc", 0), ("bias tee", 0)]),
        (
            {"rtl_agc": True, "bias_t": True},
            [("gain mode", 1), ("gain mode", 1), ("gain", 254), ("rtl agc", 1), ("bias tee", 1)],
        ),
    ],
)
def test_usb_worker_starts_with_the_chosen_switches(monkeypatch, switches, expected):
    events = []
    calls = []
    block = _counter_bytes(4096)
    native = rtlsdrworker.rtlsdr.librtlsdr

    class DeviceWithNativeSettings(rtlsdrworker.UsbRtlSdr):
        def __init__(self):
            self.dev_p = FakeUsbDevice([block], events)
            self.device_opened = True
            self.gain_values = [254, 300]

        def read_bytes_async(self, callback, size):
            self.dev_p.read_bytes_async(callback, size)

    def record(name):
        def set_value(_device, value):
            calls.append((name, value))
            return 0

        return set_value

    # Exercise pyrtlsdr's real setting methods down to the native calls.
    monkeypatch.setattr(native, "rtlsdr_set_sample_rate", lambda _device, _rate: 0)
    monkeypatch.setattr(native, "rtlsdr_get_sample_rate", lambda _device: 30000)
    monkeypatch.setattr(native, "rtlsdr_set_center_freq", lambda _device, _freq: 0)
    monkeypatch.setattr(native, "rtlsdr_get_center_freq", lambda _device: 100000000)
    monkeypatch.setattr(native, "rtlsdr_get_tuner_gain", lambda _device: 254)
    monkeypatch.setattr(native, "rtlsdr_set_tuner_gain_mode", record("gain mode"))
    monkeypatch.setattr(native, "rtlsdr_set_tuner_gain", record("gain"))
    monkeypatch.setattr(native, "rtlsdr_set_agc_mode", record("rtl agc"))
    monkeypatch.setattr(native, "rtlsdr_set_bias_tee", record("bias tee"))
    monkeypatch.setattr(native, "rtlsdr_close", lambda _device: None)

    _run_usb_worker(monkeypatch, DeviceWithNativeSettings(), 1, events, start_config=switches)

    assert calls == expected


@pytest.mark.parametrize(
    "switches, expected",
    [
        # rtl_tcp keeps every switch from the previous connection, so all are sent. Switching to
        # manual gain sets the gain to 0 dB there as well.
        ({}, [(0x03, 1), (0x04, 254), (0x08, 0), (0x0E, 0)]),
        ({"tuner_agc": True, "rtl_agc": True, "bias_t": True}, [(0x03, 0), (0x08, 1), (0x0E, 1)]),
    ],
)
def test_rtl_tcp_worker_starts_with_the_chosen_switches(monkeypatch, switches, expected):
    server = FakeServerSocket()
    monkeypatch.setattr("workers.rtlsdrtcpclient.socket.socket", lambda *_args: server)
    monkeypatch.setattr(rtlsdrworker.time, "sleep", lambda _seconds: None)
    stop_event = threading.Event()

    class StoppingQueue(queue.Queue):
        def put_nowait(self, item):
            super().put_nowait(item)
            stop_event.set()

    config_queue = queue.Queue()
    config_queue.put(
        {
            "sdr_id": "rtl",
            "connection_type": "tcp",
            "host": "radio.local",
            "port": 1234,
            "center_freq": 100e6,
            "sample_rate": 30000,
            "fft_size": 1024,
            **switches,
        }
    )

    rtlsdrworker.rtlsdr_worker_process(config_queue, queue.Queue(), stop_event, StoppingQueue())

    assert server.sent == [(0x01, 100000000), (0x02, 30000), *expected]


@pytest.mark.parametrize(
    "config, expected",
    [
        ({}, {}),
        ({"serial_number": 0}, {}),
        ({"serial_number": ""}, {}),
        ({"serial_number": None}, {}),
        ({"serial_number": "00000001"}, {"serial_number": "00000001"}),
        ({"serial_number": 77}, {"serial_number": "77"}),
    ],
)
def test_usb_device_without_a_serial_opens_the_first_dongle(monkeypatch, config, expected):
    opened = []

    def open_device(**kwargs):
        # Stop once the way the device was opened has been recorded.
        opened.append(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(rtlsdrworker, "UsbRtlSdr", open_device)
    monkeypatch.setattr(rtlsdrworker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put({"sdr_id": "rtl", "client_id": "viewer", "connection_type": "usb", **config})

    rtlsdrworker.rtlsdr_worker_process(config_queue, queue.Queue(), threading.Event())

    # A missing serial must not reach the library as the number 0, which it rejects.
    assert opened == [expected]


class InexactRateDevice(FakeUsbDevice):
    """Reports a rate a fraction of a hertz above the one requested.

    Every request is kept in `rate_requests`. The first request for `refuse_first` is refused.
    The first readback at `fail_first_readback` raises after the setter succeeds.
    """

    def __init__(self, blocks, refuse_first=None, fail_first_readback=None):
        self.rate_requests = []
        self.refuse_first = refuse_first
        self.fail_first_readback = fail_first_readback
        self.readback_failed = False
        super().__init__(blocks)
        # The base class sets a placeholder rate, which is not a request from the worker.
        self.rate_requests.clear()

    @property
    def sample_rate(self):
        if self._rate == self.fail_first_readback and not self.readback_failed:
            self.readback_failed = True
            raise RuntimeError("rate readback failed")
        return self._rate + 0.4

    @sample_rate.setter
    def sample_rate(self, value):
        self.rate_requests.append(value)
        if value == self.refuse_first and self.rate_requests.count(value) == 1:
            raise RuntimeError("rate refused")
        self._rate = value


def _run_with_waiting_updates(monkeypatch, device, updates):
    """Run the worker at 30 kS/s with `updates` already waiting behind its configuration.

    Stops at the first published chunk, or after a bounded number of reads so that a
    worker which discarded its samples fails instead of hanging. Returns the chunks
    and the worker's messages.
    """
    stop_event = threading.Event()

    class StoppingQueue(queue.Queue):
        def put_nowait(self, item):
            super().put_nowait(item)
            stop_event.set()

    real_read = rtlsdrworker.UsbSampleReader.read
    reads = []

    def bounded_read(reader, num_samples, timeout=0.05):
        reads.append(1)
        if len(reads) >= 20:
            stop_event.set()
        return real_read(reader, num_samples, timeout)

    monkeypatch.setattr(rtlsdrworker, "UsbRtlSdr", lambda **_kwargs: device)
    monkeypatch.setattr(rtlsdrworker.UsbSampleReader, "read", bounded_read)
    monkeypatch.setattr(rtlsdrworker.time, "sleep", lambda _seconds: None)
    config = {
        "sdr_id": "rtl",
        "connection_type": "usb",
        "serial_number": "00000001",
        "sample_rate": 30000,
        "fft_size": 1024,
    }
    config_queue: queue.Queue = queue.Queue()
    config_queue.put(dict(config))
    for update in updates:
        config_queue.put({**config, **update})
    data_queue: queue.Queue = queue.Queue()
    iq_queue = StoppingQueue()

    rtlsdrworker.rtlsdr_worker_process(config_queue, data_queue, stop_event, iq_queue)

    return list(iq_queue.queue), list(data_queue.queue)


def test_worker_keeps_buffered_samples_when_the_sample_rate_is_unchanged(monkeypatch):
    device = InexactRateDevice([_counter_bytes(4096)])

    # An update that repeats the rate already in use, as every settings change does.
    chunks, _messages = _run_with_waiting_updates(monkeypatch, device, [{}])

    assert device.rate_requests == [30000]
    # The one chunk the device delivered was published instead of being discarded.
    assert len(chunks) == 1


def test_worker_sets_a_new_sample_rate_once(monkeypatch):
    device = InexactRateDevice([])

    _run_with_waiting_updates(
        monkeypatch, device, [{"sample_rate": 60000}, {"sample_rate": 60000, "gain": 30}]
    )

    assert device.rate_requests == [30000, 60000]


def test_worker_tries_a_refused_sample_rate_again_when_it_is_sent_again(monkeypatch):
    device = InexactRateDevice([], refuse_first=60000)

    _chunks, messages = _run_with_waiting_updates(
        monkeypatch, device, [{"sample_rate": 60000}, {"sample_rate": 60000}]
    )

    assert device.rate_requests == [30000, 60000, 60000]
    assert [message["type"] for message in messages].count("error") == 1


def test_worker_retries_a_rate_whose_readback_failed(monkeypatch):
    device = InexactRateDevice([], fail_first_readback=60000)

    _chunks, messages = _run_with_waiting_updates(
        monkeypatch, device, [{"sample_rate": 60000}, {"sample_rate": 60000}]
    )

    # Readback failed before buffer resizing and draining; the retry must finish both.
    assert device.rate_requests == [30000, 60000, 60000]
    assert [message["type"] for message in messages].count("error") == 1
