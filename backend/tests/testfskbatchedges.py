"""Every AX.25 frame must decode exactly once, wherever the FSK flowgraph's batch boundaries fall."""

import numpy as np
import pytest
from gnuradio import gr

import demodulators.fskdecoder as fskdecoder
from demodulators.fskdecoder import FSKFlowgraph, FSKMessageHandler
from tests.testbpskbaudrates import FLAG, _address, _crc16_x25

SAMPLES_PER_SYMBOL = 8
CHUNK_SECONDS = 0.13  # about one receiver block after decimation
HEADER = _address("TEST", 0) + _address("N0CALL", 1) + b"\x03\xf0"
OVERLAP = 4800 * SAMPLES_PER_SYMBOL  # samples each batch shares with the one before it


def _frames(count, length):
    rng = np.random.default_rng(7)
    filler = length - len(HEADER) - 2
    return [HEADER + index.to_bytes(2, "big") + rng.bytes(filler) for index in range(count)]


def _flagged(frame):
    return b"\x7e" + frame + b"\x7e"


def _stuffed(frame):
    """Return the frame and its CRC as HDLC bits, least significant bit first, with bit stuffing."""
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


def _line_bits(frames, gap_flags):
    """Return the frames back to back with gap_flags flags between them, NRZI coded and G3RUH scrambled."""
    bits = FLAG * 100
    for frame in frames:
        bits += _stuffed(frame) + FLAG * gap_flags
    bits += FLAG * 100
    level = 0
    scrambled = [0] * 17
    for bit in bits:
        level ^= bit == 0
        scrambled.append(level ^ scrambled[-12] ^ scrambled[-17])
    return np.array(scrambled[17:])


def _fsk(bits, baudrate, deviation, snr_db=20, seed=11):
    """Return phase-continuous FSK at 8 samples per symbol: a 1 is +deviation, a 0 is -deviation."""
    sample_rate = SAMPLES_PER_SYMBOL * baudrate
    tones = np.repeat(np.where(bits == 1, deviation, -deviation), SAMPLES_PER_SYMBOL)
    wave = np.exp(2j * np.pi * np.cumsum(tones) / sample_rate)
    sigma = 10 ** (-snr_db / 20) / np.sqrt(2)
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(len(wave)) + 1j * rng.standard_normal(len(wave))
    return (wave + sigma * noise).astype(np.complex64)


def _noise(count):
    rng = np.random.default_rng(3)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def _flowgraph(baudrate, deviation, batch_interval=5.0, sample_rate=None):
    """Return a flowgraph and the list of payloads it forwards."""
    decoded = []
    flowgraph = FSKFlowgraph(
        sample_rate=sample_rate or SAMPLES_PER_SYMBOL * baudrate,
        callback=lambda payload, callsigns: decoded.append(payload),
        baudrate=baudrate,
        deviation=deviation,
        batch_interval=batch_interval,
        framing="ax25",
    )
    return flowgraph, decoded


def _feed(flowgraph, samples, batches=None):
    """Feed the samples in receiver-sized chunks, as FSKDecoder does.

    Returns how many samples had been fed when each new entry of batches was recorded.
    """
    ends = []
    chunk = int(CHUNK_SECONDS * flowgraph.sample_rate)
    for start in range(0, len(samples), chunk):
        flowgraph.process_samples(samples[start : start + chunk], 0, 0)
        if batches is not None and len(batches) > len(ends):
            ends.append(min(start + chunk, len(samples)))
    return ends


def _decode(samples, baudrate, deviation, batch_interval=5.0):
    """Feed the samples, then flush."""
    flowgraph, decoded = _flowgraph(baudrate, deviation, batch_interval)
    _feed(flowgraph, samples)
    flowgraph.flush_buffer()
    return decoded


def _record_batches(monkeypatch, flowgraph):
    """Record the samples each batch hands to GNU Radio and the count of new samples it logs."""
    batches = []
    vector_source = fskdecoder.blocks.vector_source_c

    def recording_source(data, repeat):
        batches.append((np.array(data, dtype=np.complex64), flowgraph.last_batch_samples))
        return vector_source(data, repeat=repeat)

    monkeypatch.setattr(fskdecoder.blocks, "vector_source_c", recording_source)
    return batches


def _assert_batches(batches, samples, ends):
    """Each batch must hold the samples up to its end, starting OVERLAP samples before the
    previous batch's end, or where the previous batch started if that is later."""
    starts = [0] + [max(0, end - OVERLAP) for end in ends[:-1]]
    assert len(batches) == len(ends)
    for (batch, _), start, end in zip(batches, starts, ends):
        assert np.array_equal(batch, samples[start:end])
    assert [new for _, new in batches] == list(np.diff([0] + ends))


def _index(payload):
    return int.from_bytes(payload[1 + len(HEADER) : 3 + len(HEADER)], "big")


# Frames sent back to back for about 30 seconds, so every 5 second batch boundary falls inside one.
CASES = [(1200, 600, 90, 48), (9600, 5000, 700, 48), (1200, 600, 14, 256)]


@pytest.mark.integration
@pytest.mark.parametrize("baudrate, deviation, count, length", CASES)
def test_one_batch_decodes_every_frame(baudrate, deviation, count, length):
    frames = _frames(count, length)
    samples = _fsk(_line_bits(frames, 2), baudrate, deviation)

    decoded = _decode(samples, baudrate, deviation, batch_interval=len(samples))

    assert decoded == [_flagged(frame) for frame in frames]


@pytest.mark.integration
@pytest.mark.parametrize("baudrate, deviation, count, length", CASES)
def test_frames_across_batch_boundaries_decode_exactly_once(baudrate, deviation, count, length):
    frames = _frames(count, length)
    samples = _fsk(_line_bits(frames, 2), baudrate, deviation)

    decoded = _decode(samples, baudrate, deviation)

    assert [_index(payload) for payload in decoded] == list(range(count))
    assert decoded == [_flagged(frame) for frame in frames]


@pytest.mark.integration
def test_frames_decode_exactly_once_when_batches_overlap_by_more_than_a_step():
    # A 4 s overlap at 1200 baud with 1.5 s steps puts each frame in three or four batches.
    frames = _frames(60, 48)
    samples = _fsk(_line_bits(frames, 2), 1200, 600)

    decoded = _decode(samples, 1200, 600, batch_interval=1.5)

    assert decoded == [_flagged(frame) for frame in frames]


@pytest.mark.integration
@pytest.mark.parametrize("baudrate, batch_interval", [(1200, 5.0), (9600, 5.0), (1200, 1.0)])
def test_a_batch_runs_for_each_batch_interval_of_new_samples_whatever_the_overlap(
    monkeypatch, baudrate, batch_interval
):
    flowgraph, _ = _flowgraph(baudrate, 600, batch_interval)
    batches = _record_batches(monkeypatch, flowgraph)
    sample_rate = SAMPLES_PER_SYMBOL * baudrate
    step = int(batch_interval * sample_rate)
    chunk = int(CHUNK_SECONDS * sample_rate)
    samples = _noise(int(12 * sample_rate))

    ends = _feed(flowgraph, samples, batches)
    flowgraph.flush_buffer()
    ends.append(len(samples))

    new = np.diff([0] + ends)
    assert all(step <= count < step + chunk for count in new[:-1])
    assert 0 < new[-1] < step
    _assert_batches(batches, samples, ends)

    # The flush keeps no tail: the next samples start a batch of their own.
    flowgraph.process_samples(samples[:chunk], 0, 0)
    flowgraph.flush_buffer()
    assert np.array_equal(batches[-1][0], samples[:chunk])


@pytest.mark.integration
@pytest.mark.parametrize(
    "baudrate, deviation, overlap_seconds", [(1200, 600, 4.0), (9600, 5000, 0.5)]
)
def test_the_overlap_is_the_same_number_of_symbols_at_any_baud_rate(
    monkeypatch, baudrate, deviation, overlap_seconds
):
    sample_rate = 76800
    flowgraph, _ = _flowgraph(baudrate, deviation, sample_rate=sample_rate)
    batches = _record_batches(monkeypatch, flowgraph)
    step = int(5.0 * sample_rate)
    samples = _noise(2 * step)

    flowgraph.process_samples(samples[:step], 0, 0)
    flowgraph.process_samples(samples[step:], 0, 0)

    overlap = int(overlap_seconds * sample_rate)
    assert len(batches) == 2
    assert np.array_equal(batches[1][0], samples[step - overlap :])


@pytest.mark.integration
def test_a_flush_with_no_new_samples_runs_no_batch_and_keeps_the_tail(monkeypatch):
    frames = _frames(16, 48)
    samples = _fsk(_line_bits(frames, 2), 1200, 600)
    flowgraph, decoded = _flowgraph(1200, 600)
    batches = _record_batches(monkeypatch, flowgraph)
    step = int(5.0 * SAMPLES_PER_SYMBOL * 1200)
    assert step < len(samples) < 2 * step

    flowgraph.process_samples(samples[:step], 0, 0)
    first = list(decoded)
    flowgraph.flush_buffer()

    assert len(batches) == 1
    assert 0 < len(first) < len(frames)
    assert decoded == first == [_flagged(frame) for frame in frames[: len(first)]]

    flowgraph.process_samples(samples[step:], 0, 0)
    flowgraph.flush_buffer()

    # The second batch starts with the tail. It decodes frames the first batch decoded, so
    # the tail is then decoded on its own to tell which of them lie in it.
    assert len(batches) == 3
    assert np.array_equal(batches[1][0], samples[step - OVERLAP :])
    assert np.array_equal(batches[2][0], samples[step - OVERLAP : step])
    assert decoded == [_flagged(frame) for frame in frames]


@pytest.mark.integration
def test_a_failed_batch_leaves_no_tail_and_the_next_batch_starts_afresh(monkeypatch):
    flowgraph, _ = _flowgraph(1200, 600)
    batches = _record_batches(monkeypatch, flowgraph)
    demodulator = fskdecoder.fsk_demodulator

    def failing_demodulator(*args, **kwargs):
        if len(batches) == 2:
            raise RuntimeError("demodulator failed")
        return demodulator(*args, **kwargs)

    monkeypatch.setattr(fskdecoder, "fsk_demodulator", failing_demodulator)
    sample_rate = SAMPLES_PER_SYMBOL * 1200
    step = int(5.0 * sample_rate)
    chunk = int(CHUNK_SECONDS * sample_rate)
    samples = _noise(int(17 * sample_rate))

    ends = _feed(flowgraph, samples, batches)
    flowgraph.flush_buffer()
    ends.append(len(samples))

    # The second batch fails. The third gets only the samples that came after it.
    assert len(batches) == 4
    assert np.array_equal(batches[0][0], samples[: ends[0]])
    assert np.array_equal(batches[1][0], samples[ends[0] - OVERLAP : ends[1]])
    assert np.array_equal(batches[2][0], samples[ends[1] : ends[2]])
    assert step <= ends[2] - ends[1] < step + chunk
    assert np.array_equal(batches[3][0], samples[ends[2] - OVERLAP :])


RATE = SAMPLES_PER_SYMBOL * 1200
LEAD = 100 * 8 * SAMPLES_PER_SYMBOL  # each transmission opens with 100 flags
(FRAME,) = _frames(1, 48)


def _sent_at(starts, seconds=12):
    """Return quiet noise in which the same frame is sent at each of the start times.

    With 0.13 s chunks the 5 s batches end after 5.07 s and 10.14 s, and each starts 4 s
    before the previous one ends: the second batch is 1.07 s to 10.14 s.
    """
    burst = _fsk(_line_bits([FRAME], 2), 1200, 600)
    samples = 0.05 * _noise(int(seconds * RATE))
    for start in starts:
        first = int(start * RATE) - LEAD
        samples[first : first + len(burst)] = burst
    return samples


def _forwarded(monkeypatch, samples):
    """Decode at 1200 baud in 5 s batches, then flush.

    Returns what was forwarded and the samples of each flowgraph that ran.
    """
    flowgraph, decoded = _flowgraph(1200, 600)
    batches = _record_batches(monkeypatch, flowgraph)
    _feed(flowgraph, samples)
    flowgraph.flush_buffer()
    return decoded, [batch for batch, _ in batches]


@pytest.mark.integration
def test_the_same_frame_sent_in_the_next_batch_is_forwarded_again(monkeypatch):
    # The first is over before the second batch starts. The second lies after the samples
    # the two batches share.
    samples = _sent_at([0.7, 5.3])

    decoded, runs = _forwarded(monkeypatch, samples)

    assert decoded == [_flagged(FRAME)] * 2
    # Three batches, and after the second the samples it shares with the first.
    first_end = len(runs[0])
    assert len(runs) == 4
    assert np.array_equal(runs[2], samples[first_end - OVERLAP : first_end])


@pytest.mark.integration
def test_the_same_frame_sent_again_right_after_the_shared_samples_is_forwarded_again(
    monkeypatch,
):
    # The first lies in the samples the second batch shares with the first batch, so the
    # second batch decodes both and forwards one.
    decoded, runs = _forwarded(monkeypatch, _sent_at([3.0, 5.3]))

    assert decoded == [_flagged(FRAME)] * 2
    assert len(runs) == 4


@pytest.mark.integration
def test_a_frame_in_the_shared_samples_is_forwarded_once(monkeypatch):
    decoded, runs = _forwarded(monkeypatch, _sent_at([3.0]))

    assert decoded == [_flagged(FRAME)]
    assert len(runs) == 4


@pytest.mark.integration
def test_a_frame_cut_by_the_end_of_a_batch_is_forwarded_once(monkeypatch):
    # The first batch ends inside the frame, and the second decodes it whole.
    decoded, runs = _forwarded(monkeypatch, _sent_at([4.9]))

    assert decoded == [_flagged(FRAME)]
    # Nothing the first batch decoded comes again, so no samples are decoded a second time.
    assert len(runs) == 3


@pytest.mark.integration
def test_the_same_frame_sent_back_to_back_is_forwarded_each_time(monkeypatch):
    samples = _fsk(_line_bits([FRAME] * 90, 2), 1200, 600)

    decoded, _ = _forwarded(monkeypatch, samples)

    assert decoded == [_flagged(FRAME)] * 90


@pytest.mark.integration
def test_samples_without_a_packet_are_decoded_once(monkeypatch):
    decoded, runs = _forwarded(monkeypatch, _sent_at([]))

    assert decoded == []
    assert len(runs) == 3


def _script(monkeypatch, plan, frame):
    """Make flowgraph run n do what plan[n] says, on the real flowgraph.

    "decodes" hands the real message handler the frame, as the deframer would. "fails early"
    raises before the deframer is built, "fails late" after it, and "decodes, then fails"
    after the frame was handed over. Returns the list of what each run so far did.
    """
    pdu = gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(frame), list(frame)))
    runs = []
    demodulator = fskdecoder.fsk_demodulator

    def scripted_demodulator(*args, **kwargs):
        runs.append(plan[len(runs)] if len(runs) < len(plan) else "not planned")
        if runs[-1] == "fails early":
            raise RuntimeError("demodulator failed")
        return demodulator(*args, **kwargs)

    class ScriptedHandler(FSKMessageHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if runs[-1].startswith("decodes"):
                self.handle_msg(pdu)
            if runs[-1].endswith(("fails late", "then fails")):
                raise RuntimeError("flowgraph failed")

    monkeypatch.setattr(fskdecoder, "fsk_demodulator", scripted_demodulator)
    monkeypatch.setattr(fskdecoder, "FSKMessageHandler", ScriptedHandler)
    return runs


def _scripted_flowgraph(monkeypatch, plan, batch_interval=5.0):
    """Return a 1200 baud flowgraph that follows the plan, what it forwards, and one batch
    interval of noise to feed it."""
    runs = _script(monkeypatch, plan, FRAME)
    forwarded = []
    flowgraph = FSKFlowgraph(
        sample_rate=RATE,
        callback=lambda payload, callsigns: forwarded.append((payload, callsigns)),
        baudrate=1200,
        deviation=600,
        batch_interval=batch_interval,
        framing="ax25",
    )
    noise = _noise(int(batch_interval * flowgraph.sample_rate))
    packet = (_flagged(FRAME), {"from": "N0CALL-0", "to": "TEST-0"})
    return flowgraph, forwarded, noise, packet, runs


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["fails early", "fails late", "decodes, then fails"])
def test_a_packet_is_forwarded_when_the_decode_of_the_shared_samples_fails(monkeypatch, failure):
    # The second batch decodes the packet the first one forwarded. The run that would tell
    # whether it lies in the samples they share fails, so it counts as sent again.
    plan = ["decodes", "decodes", failure]
    flowgraph, forwarded, noise, packet, runs = _scripted_flowgraph(monkeypatch, plan)

    for _ in range(2):
        flowgraph.process_samples(noise, 0, 0)

    assert runs == plan
    assert forwarded == [packet, packet]
    # Only a batch that fails drops the samples kept for the next one.
    assert flowgraph.kept_samples == OVERLAP


@pytest.mark.integration
def test_a_packet_decoded_before_its_batch_failed_is_forwarded(monkeypatch):
    plan = ["decodes, then fails"]
    flowgraph, forwarded, noise, packet, runs = _scripted_flowgraph(monkeypatch, plan)

    flowgraph.process_samples(noise, 0, 0)

    assert runs == plan
    assert forwarded == [packet]
    assert flowgraph.kept_samples == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "plan",
    [
        ["decodes", "fails early", "decodes"],
        ["decodes", "fails late", "decodes"],
        # The failed batch decoded the packet, so the samples it shares with the first are
        # decoded on their own and yield it as well.
        ["decodes", "decodes, then fails", "decodes", "decodes"],
    ],
)
def test_a_packet_sent_again_after_a_failed_batch_is_forwarded(monkeypatch, plan):
    # The failed batch drops the samples kept so far, so the batch after it shares none with
    # an earlier one and its packet is a new transmission.
    flowgraph, forwarded, noise, packet, runs = _scripted_flowgraph(monkeypatch, plan)

    for _ in range(3):
        flowgraph.process_samples(noise, 0, 0)

    assert runs == plan
    assert forwarded == [packet, packet]


@pytest.mark.integration
def test_a_packet_sent_again_after_a_flush_is_forwarded(monkeypatch):
    # The flush decodes the kept tail once more with the new samples, and then the tail on
    # its own, which yields the packet too.
    plan = ["decodes", "decodes", "decodes", "decodes"]
    flowgraph, forwarded, noise, packet, runs = _scripted_flowgraph(monkeypatch, plan)

    flowgraph.process_samples(noise, 0, 0)
    flowgraph.process_samples(noise[:100], 0, 0)
    flowgraph.flush_buffer()

    assert runs == plan[:3]
    assert forwarded == [packet]

    # The flush kept nothing, so the next batch shares no samples with it.
    flowgraph.process_samples(noise, 0, 0)

    assert runs == plan
    assert forwarded == [packet, packet]


@pytest.mark.integration
def test_a_batch_interval_of_zero_runs_a_batch_for_every_chunk(monkeypatch):
    # The second batch decodes the packet again, and so do the samples it shares with the first.
    plan = ["decodes", "decodes", "decodes", "idle"]
    flowgraph, forwarded, _, packet, runs = _scripted_flowgraph(monkeypatch, plan, 0)
    chunk = _noise(1000)

    for _ in range(3):
        flowgraph.process_samples(chunk, 0, 0)

    assert runs == plan
    assert forwarded == [packet]
    assert flowgraph.kept_samples == 3000
