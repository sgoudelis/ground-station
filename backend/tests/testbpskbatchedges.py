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
PACKET = b"\x7e" + HEADER + b"again" + b"\x7e"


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
    return _on_air(result, bits, bit_spans, seed, ebn0_db, offset_hz)


def repeated(starts, seconds=12, baudrate=9600):
    """Return a carrier of flags that sends the same frame at each start time, in seconds."""
    result = Transmission(baudrate=baudrate, sample_rate=SAMPLES_PER_SYMBOL * baudrate)
    frame_bits = _hdlc_bits(PACKET[1:-1])
    bits = []
    bit_spans = []
    for start in starts:
        bits += FLAG * ((int(start * baudrate) - len(bits)) // 8)
        bit_spans.append((len(bits), len(bits) + len(frame_bits)))
        bits += frame_bits
        result.frames.append(PACKET[1:-1])
    bits += FLAG * ((int(seconds * baudrate) - len(bits)) // 8)
    return _on_air(result, bits, bit_spans, seed=3, ebn0_db=20, offset_hz=0.0)


def _on_air(result, bits, bit_spans, seed, ebn0_db, offset_hz):
    """Fill in the IQ that carries the bits, and where each frame lies in it."""
    taps = firdes.root_raised_cosine(
        SAMPLES_PER_SYMBOL, result.sample_rate, result.baudrate, 0.35, 11 * SAMPLES_PER_SYMBOL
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

    def __init__(self, sample_rate, baudrate, batch_interval=5.0):
        self.batches = []
        self.decoded = []
        self.fed = 0
        super().__init__(
            sample_rate=sample_rate,
            callback=lambda payload, callsigns: self.decoded.append(
                (payload, len(self.batches) - 1)
            ),
            baudrate=baudrate,
            batch_interval=batch_interval,
        )

    def feed(self, samples):
        self.fed += len(samples)
        self.process_samples(samples, 0, 0)

    def _process_buffer(self, **kwargs):
        self.batches.append((self.fed - len(self.sample_buffer), self.fed))
        super()._process_buffer(**kwargs)


def decode_in_chunks(signal, chunk=CHUNK_SAMPLES, batch_interval=5.0):
    """Feed the IQ in chunks as the decoder process does, then flush at the end."""
    flowgraph = ObservedFlowgraph(signal.sample_rate, signal.baudrate, batch_interval)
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


@pytest.mark.integration
def test_every_frame_is_delivered_once_when_batches_overlap_by_more_than_a_step():
    # A 4 s overlap at 1200 baud with 1.5 s steps puts each frame in three or four batches.
    signal = transmission(1200, 48, (0.05, 0.5), 30)

    flowgraph = decode_in_chunks(signal, batch_interval=1.5)
    counts = delivery_counts(signal, flowgraph)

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


def test_without_a_callback_a_decoded_packet_goes_nowhere():
    flowgraph = BPSKFlowgraph(sample_rate=SAMPLES_PER_SYMBOL * 9600, callback=None)

    flowgraph._on_packet_decoded(b"\x7e" + HEADER + b"\x7e")


def _forwarded(monkeypatch, signal):
    """Decode in 5 s batches fed 0.1 s at a time, then flush.

    Returns what was forwarded and the samples of each flowgraph that ran.
    """
    runs = []
    vector_source = bpskdecoder.blocks.vector_source_c

    def recording_source(data, repeat):
        runs.append(np.array(data, dtype=np.complex64))
        return vector_source(data, repeat=repeat)

    monkeypatch.setattr(bpskdecoder.blocks, "vector_source_c", recording_source)
    flowgraph = ObservedFlowgraph(signal.sample_rate, signal.baudrate)
    _feed(flowgraph, signal.iq)
    flowgraph.flush_buffer()
    return [payload for payload, _batch in flowgraph.decoded], runs


# At 9600 baud the batches end after 5 s and 10 s, and each starts 0.5 s before the previous
# one ends: the second batch is 4.5 s to 10 s.
@pytest.mark.integration
def test_the_same_frame_sent_in_the_next_batch_is_forwarded_again(monkeypatch):
    signal = repeated([2.0, 7.0])

    forwarded, runs = _forwarded(monkeypatch, signal)

    assert forwarded == [PACKET] * 2
    # Three batches, and after the second the samples it shares with the first.
    first_end = len(runs[0])
    overlap = OVERLAP_SYMBOLS * SAMPLES_PER_SYMBOL
    assert len(runs) == 4
    assert np.array_equal(runs[2], signal.iq[first_end - overlap : first_end])


@pytest.mark.integration
def test_the_same_frame_sent_again_right_after_the_shared_samples_is_forwarded_again(
    monkeypatch,
):
    # The first lies in the samples the second batch shares with the first batch, so the
    # second batch decodes both and forwards one.
    forwarded, runs = _forwarded(monkeypatch, repeated([4.7, 7.0]))

    assert forwarded == [PACKET] * 2
    assert len(runs) == 4


@pytest.mark.integration
def test_a_frame_in_the_shared_samples_is_forwarded_once(monkeypatch):
    forwarded, runs = _forwarded(monkeypatch, repeated([4.7]))

    assert forwarded == [PACKET]
    assert len(runs) == 4


@pytest.mark.integration
def test_a_frame_cut_by_the_end_of_a_batch_is_forwarded_once(monkeypatch):
    signal = repeated([4.965])
    start, end = signal.spans[0]
    assert start < 5 * signal.sample_rate < end

    forwarded, runs = _forwarded(monkeypatch, signal)

    assert forwarded == [PACKET]
    # Nothing the first batch decoded comes again, so no samples are decoded a second time.
    assert len(runs) == 3


@pytest.mark.integration
def test_the_same_frame_sent_back_to_back_is_forwarded_each_time(monkeypatch):
    starts = np.arange(0.3, 11.5, 0.03)

    forwarded, _ = _forwarded(monkeypatch, repeated(starts))

    assert forwarded == [PACKET] * len(starts)


@pytest.mark.integration
def test_samples_without_a_packet_are_decoded_once(monkeypatch):
    forwarded, runs = _forwarded(monkeypatch, repeated([]))

    assert forwarded == []
    assert len(runs) == 3


FORWARDED = (PACKET, {"from": "N0CALL-0", "to": "TEST-0"})


def _scripted_flowgraph(monkeypatch, plan, baudrate=9600, batch_interval=5.0):
    """Return a real flowgraph whose run n does what plan[n] says, and what it forwards.

    "decodes" hands the real message handler one frame, as the deframer would. "fails"
    raises while the run is set up, and "decodes, then fails" after the frame was handed
    over. The plan that was followed is in flowgraph.followed.
    """
    frame = PACKET[1:-1]
    pdu = gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(frame), list(frame)))
    followed = []
    create = bpskdecoder.create_bpsk_demodulator

    def scripted_demodulator(**kwargs):
        followed.append(plan[len(followed)] if len(followed) < len(plan) else "not planned")
        if followed[-1] == "fails":
            raise RuntimeError("demodulator failed")
        return create(**kwargs)

    class ScriptedHandler(BPSKMessageHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if followed[-1].startswith("decodes"):
                self.handle_msg(pdu)
            if followed[-1].endswith("then fails"):
                raise RuntimeError("flowgraph failed")

    monkeypatch.setattr(bpskdecoder, "create_bpsk_demodulator", scripted_demodulator)
    monkeypatch.setattr(bpskdecoder, "BPSKMessageHandler", ScriptedHandler)
    forwarded = []
    flowgraph = BPSKFlowgraph(
        sample_rate=SAMPLES_PER_SYMBOL * baudrate,
        callback=lambda payload, callsigns: forwarded.append((payload, callsigns)),
        baudrate=baudrate,
        batch_interval=batch_interval,
    )
    flowgraph.followed = followed
    return flowgraph, forwarded


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["fails", "decodes, then fails"])
def test_a_packet_is_forwarded_when_the_decode_of_the_shared_samples_fails(monkeypatch, failure):
    # The second batch decodes the packet the first one forwarded. The run that would tell
    # whether it lies in the samples they share fails, so it counts as sent again.
    plan = ["decodes", "decodes", failure]
    flowgraph, forwarded = _scripted_flowgraph(monkeypatch, plan)
    noise = _noise(flowgraph.batch_interval, flowgraph.sample_rate)

    for _ in range(2):
        flowgraph.process_samples(noise, 0, 0)

    assert flowgraph.followed == plan
    assert forwarded == [FORWARDED, FORWARDED]
    # Only a batch that fails drops the samples kept for the next one.
    assert flowgraph.kept_samples == OVERLAP_SYMBOLS * SAMPLES_PER_SYMBOL


@pytest.mark.integration
def test_a_packet_decoded_before_its_batch_failed_is_forwarded(monkeypatch):
    plan = ["decodes, then fails"]
    flowgraph, forwarded = _scripted_flowgraph(monkeypatch, plan)

    flowgraph.process_samples(_noise(flowgraph.batch_interval, flowgraph.sample_rate), 0, 0)

    assert flowgraph.followed == plan
    assert forwarded == [FORWARDED]
    assert flowgraph.kept_samples == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "plan",
    [
        ["decodes", "fails", "decodes"],
        # The failed batch decoded the packet, so the samples it shares with the first are
        # decoded on their own and yield it as well.
        ["decodes", "decodes, then fails", "decodes", "decodes"],
    ],
)
def test_a_packet_sent_again_after_a_failed_batch_is_forwarded(monkeypatch, plan):
    # The failed batch drops the samples kept so far, so the batch after it shares none with
    # an earlier one and its packet is a new transmission. At 600 baud the overlap (8 s) is
    # longer than a batch interval, and the first batch would otherwise still reach the third.
    flowgraph, forwarded = _scripted_flowgraph(monkeypatch, plan, 600)
    noise = _noise(flowgraph.batch_interval, flowgraph.sample_rate)

    for _ in range(3):
        flowgraph.process_samples(noise, 0, 0)

    assert flowgraph.followed == plan
    assert forwarded == [FORWARDED, FORWARDED]


@pytest.mark.integration
def test_a_packet_sent_again_after_a_flush_is_forwarded(monkeypatch):
    # The flush decodes the kept tail once more with the new samples, and then the tail on
    # its own, which yields the packet too.
    plan = ["decodes", "decodes", "decodes", "decodes"]
    flowgraph, forwarded = _scripted_flowgraph(monkeypatch, plan, 600)
    noise = _noise(flowgraph.batch_interval, flowgraph.sample_rate)

    flowgraph.process_samples(noise, 0, 0)
    flowgraph.process_samples(noise[:100], 0, 0)
    flowgraph.flush_buffer()

    assert flowgraph.followed == plan[:3]
    assert forwarded == [FORWARDED]

    # The flush kept nothing, so the next batch shares no samples with it.
    flowgraph.process_samples(noise, 0, 0)

    assert flowgraph.followed == plan
    assert forwarded == [FORWARDED, FORWARDED]


@pytest.mark.integration
def test_a_batch_interval_of_zero_runs_a_batch_for_every_chunk(monkeypatch):
    # The second batch decodes the packet again, and so do the samples it shares with the first.
    plan = ["decodes", "decodes", "decodes", "idle"]
    flowgraph, forwarded = _scripted_flowgraph(monkeypatch, plan, 1200, batch_interval=0)
    chunk = _noise(1, flowgraph.sample_rate)[:1000]

    for _ in range(3):
        flowgraph.process_samples(chunk, 0, 0)

    assert flowgraph.followed == plan
    assert forwarded == [FORWARDED]
    assert flowgraph.kept_samples == 3000
