import struct

import numpy as np
import pytest

from workers.rtlsdrtcpclient import RtlSdrTcpClient


class FakeServerSocket:
    """One connection to an rtl_tcp server; `fail_after` reads end it with a reset."""

    def __init__(self, fail_after=None):
        self.sent = []
        self.reads = 0
        self.fail_after = fail_after
        self.header_sent = False
        self.closed = False

    def settimeout(self, _timeout):
        pass

    def gettimeout(self):
        return None

    def connect(self, _address):
        pass

    def sendall(self, data):
        self.sent.append(struct.unpack(">BI", data))

    def recv(self, size):
        if not self.header_sent:
            self.header_sent = True
            return struct.pack("!4sII", b"RTL0", 5, 29)
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise ConnectionResetError("Connection reset by peer")
        return bytes(size)

    def shutdown(self, _how):
        pass

    def close(self):
        self.closed = True


def _client_with_connections(monkeypatch, connections):
    remaining = list(connections)
    monkeypatch.setattr("workers.rtlsdrtcpclient.socket.socket", lambda *_args: remaining.pop(0))
    client = RtlSdrTcpClient("radio.local", 1234)
    client.connect()
    return client


def test_settings_are_sent_again_after_the_connection_is_lost(monkeypatch):
    first, second = FakeServerSocket(fail_after=1), FakeServerSocket()
    client = _client_with_connections(monkeypatch, [first, second])
    client.center_freq = 145.8e6
    client.sample_rate = 1.024e6
    client.set_manual_gain_enabled(True)
    client.gain = 25.4
    client.set_bias_tee(True)

    assert len(client.read_samples(1024)) == 1024
    with pytest.raises(IOError):
        client.read_samples(1024)

    # The next read reconnects; a restarted server would otherwise stay on its defaults.
    samples = client.read_samples(1024)

    assert first.closed
    assert samples.dtype == np.complex64 and len(samples) == 1024
    # Sample rate and frequency first, gain mode before gain.
    assert second.sent == [(0x02, 1024000), (0x01, 145800000), (0x03, 1), (0x04, 254), (0x0E, 1)]
    assert client.center_freq == 145.8e6
    assert client.sample_rate == 1.024e6
    assert client.gain == 25.4
    assert client.gain_mode_manual is True
    assert client.bias_tee is True


def test_only_the_latest_value_of_a_setting_is_sent_again(monkeypatch):
    first, second = FakeServerSocket(fail_after=0), FakeServerSocket()
    client = _client_with_connections(monkeypatch, [first, second])
    client.center_freq = 100e6
    client.center_freq = 437.5e6

    with pytest.raises(IOError):
        client.read_samples(1024)
    client.read_samples(1024)

    assert second.sent == [(0x01, 437500000)]


def test_first_connection_sends_nothing_by_itself(monkeypatch):
    first = FakeServerSocket()
    client = _client_with_connections(monkeypatch, [first])

    client.read_samples(1024)

    assert first.sent == []


def test_settings_are_sent_again_after_an_explicit_close_and_connect(monkeypatch):
    first, second = FakeServerSocket(), FakeServerSocket()
    client = _client_with_connections(monkeypatch, [first, second])
    client.center_freq = 145.8e6
    client.sample_rate = 1.024e6

    client.close()
    assert client.connect() is True

    # No read or command was needed to trigger the replay.
    assert first.closed
    assert second.sent == [(0x02, 1024000), (0x01, 145800000)]
    assert client.center_freq == 145.8e6
    assert client.sample_rate == 1.024e6
