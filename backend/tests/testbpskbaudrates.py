"""Decode AX.25 frames through the BPSK flowgraph at several baud rates."""

from types import SimpleNamespace

import numpy as np
import pytest
from gnuradio.filter import firdes
from scipy.signal import upfirdn

from demodulators.bpskdecoder import BPSKDecoder, BPSKFlowgraph, fll_bandwidth

FLAG = [0, 1, 1, 1, 1, 1, 1, 0]
SAMPLES_PER_SYMBOL = 8


def _crc16_x25(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def _address(call, last):
    return bytes(ord(letter) << 1 for letter in call.ljust(6)) + bytes([0x60 | last])


def _frames(count):
    rng = np.random.default_rng(7)
    header = _address("TEST", 0) + _address("N0CALL", 1) + b"\x03\xf0"
    return [header + bytes([index]) + rng.bytes(31) for index in range(count)]


def _line_bits(frames, g3ruh=True):
    """Return the bits a satellite sends: HDLC with bit stuffing, NRZI and G3RUH scrambling."""
    bits = FLAG * 100
    for frame in frames:
        crc = _crc16_x25(frame)
        ones = 0
        for byte in frame + bytes([crc & 0xFF, crc >> 8]):
            for position in range(8):
                bit = (byte >> position) & 1
                bits.append(bit)
                ones = ones + 1 if bit else 0
                if ones == 5:
                    bits.append(0)
                    ones = 0
        bits += FLAG * 30
    level = 0
    scrambled = [0] * 17
    for bit in bits:
        level ^= bit == 0
        scrambled.append(level ^ (scrambled[-12] ^ scrambled[-17] if g3ruh else 0))
    return np.array(scrambled[17:])


def _bpsk(frames, baudrate, ebn0_db=20, g3ruh=True):
    """Return root-raised-cosine BPSK at 8 samples per symbol, with noise around it."""
    sample_rate = SAMPLES_PER_SYMBOL * baudrate
    taps = firdes.root_raised_cosine(
        SAMPLES_PER_SYMBOL, sample_rate, baudrate, 0.35, 11 * SAMPLES_PER_SYMBOL
    )
    wave = upfirdn(taps, _line_bits(frames, g3ruh) * 2.0 - 1.0, SAMPLES_PER_SYMBOL)
    wave = np.concatenate([np.zeros(2000), wave, np.zeros(2000)])
    bit_energy = np.mean(wave[2000:-2000] ** 2) * SAMPLES_PER_SYMBOL
    sigma = np.sqrt(bit_energy / (2 * 10 ** (ebn0_db / 10)))
    rng = np.random.default_rng(11)
    noise = rng.standard_normal(len(wave)) + 1j * rng.standard_normal(len(wave))
    return (wave + sigma * noise).astype(np.complex64)


@pytest.mark.parametrize(
    "baudrate, expected", [(1200, 25), (2400, 50), (4800, 100), (9600, 200), (19200, 200)]
)
def test_fll_bandwidth_follows_the_baud_rate_up_to_9600(baudrate, expected):
    assert fll_bandwidth(baudrate) == expected


def test_metadata_reports_the_fll_bandwidth_in_use():
    metadata = BPSKDecoder._get_demodulator_params_metadata(SimpleNamespace(baudrate=1200))

    assert metadata["fll_bandwidth_hz"] == 25


@pytest.mark.integration
@pytest.mark.parametrize("baudrate", [1200, 2400, 4800, 9600, 19200])
def test_flowgraph_decodes_every_frame(baudrate):
    frames = _frames(6)
    decoded = []
    flowgraph = BPSKFlowgraph(
        sample_rate=SAMPLES_PER_SYMBOL * baudrate,
        callback=lambda payload, callsigns: decoded.append(payload),
        baudrate=baudrate,
    )

    samples = _bpsk(frames, baudrate)
    for start in range(0, len(samples), 4096):
        flowgraph.process_samples(samples[start : start + 4096], 0, 0)
    flowgraph.flush_buffer()

    assert decoded == [b"\x7e" + frame + b"\x7e" for frame in frames]
