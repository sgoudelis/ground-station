import socket
import struct
import tracemalloc

import numpy as np
import pytest

from workers import rtlsdrtcpclient
from workers.rtlsdrtcpclient import RtlSdrTcpClient


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class StallingServer:
    """rtl_tcp connection that plays a script: bytes to hand out, or None for a stall."""

    def __init__(self, clock, script):
        self.clock = clock
        self.script = list(script)
        self.header_sent = False

    def settimeout(self, _timeout):
        pass

    def gettimeout(self):
        return None

    def connect(self, _address):
        pass

    def recv(self, size):
        if not self.header_sent:
            self.header_sent = True
            return struct.pack("!4sII", b"RTL0", 5, 29)
        item = self.script.pop(0)
        if item is None:
            # Nothing arrives for longer than the client waits.
            self.clock.now += RtlSdrTcpClient.READ_TIMEOUT + 1
            raise socket.timeout("timed out")
        assert len(item) <= size
        return item

    def shutdown(self, _how):
        pass

    def close(self):
        pass


def _connected_client(monkeypatch, script):
    clock = FakeClock()
    server = StallingServer(clock, script)
    monkeypatch.setattr(rtlsdrtcpclient, "time", clock)
    monkeypatch.setattr("workers.rtlsdrtcpclient.socket.socket", lambda *_args: server)
    client = RtlSdrTcpClient("radio.local", 1234)
    client.connect()
    return client


def _expected(raw):
    values = (np.frombuffer(bytes(raw), dtype=np.uint8).astype(np.float32) - 127.5) / 127.5
    return (values[0::2] + 1j * values[1::2]).astype(np.complex64)


def test_read_timeout_does_not_swap_i_and_q(monkeypatch):
    stream = bytes(range(16))  # I bytes are even, Q bytes are odd
    # Three bytes arrive, then the server stalls for longer than the read timeout.
    client = _connected_client(monkeypatch, [stream[:3], None, stream[3:8], stream[8:16]])

    with pytest.raises(TimeoutError):
        client.read_samples(4)

    # The three bytes already taken are still the start of the next read.
    assert np.array_equal(client.read_samples(4), _expected(stream[:8]))
    assert np.array_equal(client.read_samples(4), _expected(stream[8:16]))


def test_bytes_left_from_a_lost_connection_are_not_reused(monkeypatch):
    stream = bytes(range(16))
    client = _connected_client(monkeypatch, [stream[:3], None, stream[8:16]])
    with pytest.raises(TimeoutError):
        client.read_samples(4)

    # A new connection is a new stream, so the old partial read must not lead it.
    client.close()
    replacement = StallingServer(rtlsdrtcpclient.time, [stream[8:16]])
    monkeypatch.setattr("workers.rtlsdrtcpclient.socket.socket", lambda *_args: replacement)

    assert np.array_equal(client.read_samples(4), _expected(stream[8:16]))


def test_partial_read_longer_than_the_next_request_is_kept_in_order(monkeypatch):
    stream = bytes(range(16))
    # Seven bytes arrive before the stall; the next request is for two samples only.
    client = _connected_client(monkeypatch, [stream[:7], None, stream[7:8], stream[8:16]])
    with pytest.raises(TimeoutError):
        client.read_samples(8)

    assert np.array_equal(client.read_samples(2), _expected(stream[:4]))
    assert np.array_equal(client.read_samples(2), _expected(stream[4:8]))
    assert np.array_equal(client.read_samples(4), _expected(stream[8:16]))


def test_samples_are_converted_without_large_temporary_arrays(monkeypatch):
    count = 262144  # one chunk at 2.4 MS/s
    # Every byte value first, then random bytes.
    stream = (
        bytes(range(256))
        + np.random.default_rng(1).integers(0, 256, 2 * count - 256, dtype=np.uint8).tobytes()
    )
    size = RtlSdrTcpClient.READ_CHUNK_SIZE
    client = _connected_client(
        monkeypatch, [stream[i : i + size] for i in range(0, len(stream), size)]
    )

    tracemalloc.start()
    try:
        samples = client.read_samples(count)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert np.array_equal(samples, _expected(stream))
    # The bytes read and the samples returned, and little else. The conversion used to
    # make several chunk-sized temporary arrays, which cost more time than the reading.
    assert peak < 1.5 * (len(stream) + samples.nbytes)
