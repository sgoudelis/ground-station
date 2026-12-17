"""Check that frames near the edges of BPSK batches are delivered exactly once."""

from dataclasses import dataclass, field

import numpy as np
import pytest
from gnuradio import gr
from gnuradio.filter import firdes
from scipy.signal import upfirdn

from demodulators import bpskdecoder
from demodulators.bpskdecoder import BPSKFlowgraph, BPSKMessageHandler
from tests.testbpskbaudrates import FLAG, SAMPLES_PER_SYMBOL, _address, _crc16_x25

LEAD_SAMPLES = 2000
CHUNK_SAMPLES = 4096
OVERLAP_SYMBOLS = 4800
HEADER = _address("TEST", 0) + _address("N0CALL", 1) + b"\x03\xf0"


def _frame(index, length, rng):
    """Return a distinct AX.25 frame of the given length without its CRC."""
    return HEADER + index.to_bytes(2, "big") + rng.bytes(length - len(HEADER) - 2)


def _hdlc_bits(frame):
    """Return the frame and its CRC, least significant bit first, with bit stuffing."""
    crc = _crc16_x25(frame)
    bits = []
    ones = 0
    for byte in frame + bytes([crc & 0xFF, crc >> 8]):
        for position in range(8):
            bit = (byte >> position) & 1
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    return bits


def _nrzi_g3ruh(bits):
    level = 0
    scrambled = [0] * 17
    for bit in bits:
        level ^= bit == 0
        scrambled.append(level ^ scrambled[-12] ^ scrambled[-17])
    return np.array(scrambled[17:], dtype=float)


@dataclass
class Transmission:
    """A continuous transmission: flags between frames, frame positions in samples."""

    baudrate: int
    sample_rate: int
    frames: list = field(default_factory=list)
    # (first address bit, end of the CRC) of each frame, in samples of ``iq``
    spans: list = field(default_factory=list)
    iq: np.ndarray = None


def transmission(
    baudrate,
    length,
    gap_seconds,
    seconds,
    *,
    seed=3,
    ebn0_db=20,
    offset_hz=0.0,
    preamble_seconds=0.3,
):
    """Return frames of ``length`` bytes separated by random runs of flags.

    Gaps are drawn from ``gap_seconds`` (low, high) with a fixed seed, so frames land at
    every position relative to the batch boundaries.
    """
    rng = np.random.default_rng(seed)
    bits = FLAG * max(1, round(preamble_seconds * baudrate / 8))
    result = Transmission(baudrate=baudrate, sample_rate=SAMPLES_PER_SYMBOL * baudrate)
    bit_spans = []
    while len(bits) < seconds * baudrate:
        frame = _frame(len(result.frames), length, rng)
        start = len(bits)
        bits += _hdlc_bits(frame)
        bit_spans.append((start, len(bits)))
        result.frames.append(frame)
        bits += FLAG * max(1, round(rng.uniform(*gap_seconds) * baudrate / 8))

    taps = firdes.root_raised_cosine(
        SAMPLES_PER_SYMBOL, result.sample_rate, baudrate, 0.35, 11 * SAMPLES_PER_SYMBOL
    )
    wave = upfirdn(taps, _nrzi_g3ruh(bits) * 2.0 - 1.0, SAMPLES_PER_SYMBOL)
    delay = LEAD_SAMPLES + (len(taps) - 1) // 2
    result.spans = [
        (delay + start * SAMPLES_PER_SYMBOL, delay + end * SAMPLES_PER_SYMBOL)
        for start, end in bit_spans
    ]
    wave = np.concatenate([np.zeros(LEAD_SAMPLES), wave, np.zeros(LEAD_SAMPLES)])
    bit_energy = np.mean(wave[LEAD_SAMPLES:-LEAD_SAMPLES] ** 2) * SAMPLES_PER_SYMBOL
    sigma = np.sqrt(bit_energy / (2 * 10 ** (ebn0_db / 10)))
    turn = np.exp(2j * np.pi * offset_hz * np.arange(len(wave)) / result.sample_rate + 1j)
    noise_rng = np.random.default_rng(seed + 100)
    noise = noise_rng.standard_normal(len(wave)) + 1j * noise_rng.standard_normal(len(wave))
    result.iq = (wave * turn + sigma * noise).astype(np.complex64)
    return result


class ObservedFlowgraph(BPSKFlowgraph):
    """The real flowgraph, recording which samples each batch covered."""

    def __init__(self, sample_rate, baudrate):
        self.batches = []
        self.decoded = []
        self.fed = 0
        super().__init__(
            sample_rate=sample_rate,
            callback=lambda payload, callsigns: self.decoded.append(
                (payload, len(self.batches) - 1)
            ),
            baudrate=baudrate,
        )

    def feed(self, samples):
        self.fed += len(samples)
        self.process_samples(samples, 0, 0)

    def _process_buffer(self, **kwargs):
        self.batches.append((self.fed - len(self.sample_buffer), self.fed))
        super()._process_buffer(**kwargs)


def decode_in_chunks(signal, chunk=CHUNK_SAMPLES):
    """Feed the IQ in chunks as the decoder process does, then flush at the end."""
    flowgraph = ObservedFlowgraph(signal.sample_rate, signal.baudrate)
    for start in range(0, len(signal.iq), chunk):
        flowgraph.feed(signal.iq[start : start + chunk])
    flowgraph.flush_buffer()
    return flowgraph


def delivery_counts(signal, flowgraph):
    index = {b"\x7e" + frame + b"\x7e": number for number, frame in enumerate(signal.frames)}
    counts = [0] * len(signal.frames)
    for payload, _batch in flowgraph.decoded:
        if payload in index:
            counts[index[payload]] += 1
    return counts


def describe(signal, flowgraph, counts):
    """List each frame not delivered exactly once, with the batch edges around it."""
    rate = signal.sample_rate
    lines = []
    for number, count in enumerate(counts):
        if count == 1:
            continue
        start, end = signal.spans[number]
        edges = [
            f"batch {k} {first / rate:.3f}-{last / rate:.3f} s"
            for k, (first, last) in enumerate(flowgraph.batches)
            if first < end and start < last
        ]
        lines.append(
            f"frame {number} at {start / rate:.3f}-{end / rate:.3f} s delivered {count}x "
            f"({', '.join(edges)})"
        )
    return lines


CASES = [
    pytest.param(9600, 48, (0.02, 0.2), 30, id="9600-48B"),
    pytest.param(9600, 256, (0.02, 0.3), 30, id="9600-256B"),
    pytest.param(1200, 48, (0.05, 0.5), 60, id="1200-48B"),
    pytest.param(1200, 256, (0.1, 1.0), 60, id="1200-256B"),
]


@pytest.mark.integration
@pytest.mark.parametrize("baudrate, length, gap_seconds, seconds", CASES)
def test_every_frame_is_delivered_once_across_batch_edges(baudrate, length, gap_seconds, seconds):
    signal = transmission(baudrate, length, gap_seconds, seconds)

    flowgraph = decode_in_chunks(signal)
    counts = delivery_counts(signal, flowgraph)

    assert len(flowgraph.batches) > 5
    assert counts == [1] * len(signal.frames), "\n".join(describe(signal, flowgraph, counts))


def _noise(seconds, sample_rate):
    rng = np.random.default_rng(5)
    count = int(seconds * sample_rate)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def _feed(flowgraph, samples):
    """Feed in chunks of 0.1 s, so a batch interval is a whole number of chunks."""
    chunk = int(flowgraph.sample_rate / 10)
    for start in range(0, len(samples), chunk):
        flowgraph.feed(samples[start : start + chunk])


@pytest.fixture(scope="module", params=[600, 1200, 9600])
def noise_batches(request):
    """Feed 16 s of noise and return the flowgraph with the samples each batch covered.

    At 600 baud the overlap (8 s) is longer than a batch interval.
    """
    baudrate = request.param
    flowgraph = ObservedFlowgraph(SAMPLES_PER_SYMBOL * baudrate, baudrate)
    _feed(flowgraph, _noise(16, flowgraph.sample_rate))
    return flowgraph


@pytest.mark.integration
def test_a_batch_runs_per_batch_interval_of_new_samples(noise_batches):
    step = int(noise_batches.sample_rate * noise_batches.batch_interval)
    ends = [last for _first, last in noise_batches.batches]

    assert ends == [step, 2 * step, 3 * step]


@pytest.mark.integration
def test_each_batch_starts_4800_symbols_before_the_previous_one_ends(noise_batches):
    overlap = OVERLAP_SYMBOLS * SAMPLES_PER_SYMBOL
    starts = [first for first, _last in noise_batches.batches]
    ends = [last for _first, last in noise_batches.batches]

    assert starts == [0] + [max(0, end - overlap) for end in ends[:-1]]


@pytest.mark.integration
def test_a_flush_without_new_samples_runs_no_batch_and_forwards_no_duplicate():
    signal = transmission(9600, 48, (0.02, 0.2), 6)
    flowgraph = ObservedFlowgraph(signal.sample_rate, signal.baudrate)
    flowgraph.feed(signal.iq[: int(signal.sample_rate * flowgraph.batch_interval)])
    decoded = list(flowgraph.decoded)

    flowgraph.flush_buffer()

    assert len(flowgraph.batches) == 1
    assert decoded
    assert flowgraph.decoded == decoded


@pytest.mark.integration
def test_a_flush_processes_the_new_samples_and_keeps_no_tail():
    flowgraph = ObservedFlowgraph(SAMPLES_PER_SYMBOL * 1200, 1200)
    flowgraph.feed(_noise(1, flowgraph.sample_rate))

    flowgraph.flush_buffer()

    assert flowgraph.batches == [(0, flowgraph.fed)]
    assert len(flowgraph.sample_buffer) == 0


@pytest.mark.integration
def test_after_a_failed_batch_batching_starts_again_from_the_new_samples(monkeypatch):
    create = bpskdecoder.create_bpsk_demodulator
    calls = []

    def fail_once(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("demodulator failed")
        return create(**kwargs)

    monkeypatch.setattr(bpskdecoder, "create_bpsk_demodulator", fail_once)
    flowgraph = ObservedFlowgraph(SAMPLES_PER_SYMBOL * 1200, 1200)
    step = int(flowgraph.sample_rate * flowgraph.batch_interval)

    _feed(flowgraph, _noise(16, flowgraph.sample_rate))

    overlap = OVERLAP_SYMBOLS * SAMPLES_PER_SYMBOL
    assert len(calls) == 3
    assert flowgraph.batches == [(0, step), (step, 2 * step), (2 * step - overlap, 3 * step)]


def _deliver(handler, frame):
    handler.handle_msg(gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(frame), list(frame))))


def test_a_packet_the_previous_batch_decoded_is_not_forwarded_again():
    forwarded = []
    flowgraph = BPSKFlowgraph(
        sample_rate=SAMPLES_PER_SYMBOL * 9600,
        callback=lambda payload, callsigns: forwarded.append(payload),
    )
    handler = BPSKMessageHandler(flowgraph._on_packet_decoded)
    first, second = HEADER + b"first", HEADER + b"second"

    flowgraph.packet_filter.start_batch()
    _deliver(handler, first)
    flowgraph.packet_filter.start_batch()
    _deliver(handler, first)
    _deliver(handler, second)

    assert forwarded == [b"\x7e" + first + b"\x7e", b"\x7e" + second + b"\x7e"]


def test_without_a_callback_a_decoded_packet_goes_nowhere():
    flowgraph = BPSKFlowgraph(sample_rate=SAMPLES_PER_SYMBOL * 9600, callback=None)

    flowgraph._on_packet_decoded(b"\x7e" + HEADER + b"\x7e")


@pytest.mark.parametrize("baudrate, forwarded", [(9600, [b"a", b"a"]), (600, [b"a"])])
def test_a_packet_two_batches_back_is_dropped_while_that_batch_still_overlaps(baudrate, forwarded):
    # At 600 baud the overlap (8 s) is longer than a batch interval, so each batch shares
    # samples with the two before it. At 9600 baud it shares samples with one.
    received = []
    flowgraph = BPSKFlowgraph(
        sample_rate=SAMPLES_PER_SYMBOL * baudrate,
        callback=lambda payload, callsigns: received.append(payload),
        baudrate=baudrate,
    )

    for batch in ([b"a"], [], [b"a"]):
        flowgraph.packet_filter.start_batch()
        for packet in batch:
            flowgraph._on_packet_decoded(packet)

    assert received == forwarded
