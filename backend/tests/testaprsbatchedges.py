"""Each APRS frame on the air is delivered once, wherever it falls against the batch windows."""

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pytest
from gnuradio import gr

from demodulators import aprsdecoder
from demodulators.aprsdecoder import APRSFlowgraph
from tests.testaprsdecoder import _bit_stuff, _crc_x25, _least_significant_bits
from tests.testaprsparser import _ax25_address

SAMPLE_RATE = 48_000
BAUDRATE = 1_200
FM_DEVIATION = 3_000
# An SDR block is about 1/15 s rounded up to a power of two, so after decimation to
# about 48 kS/s each process_samples() call carries roughly 0.13 s of IQ.
CHUNK_SAMPLES = 6_144
FLAG = _least_significant_bits(b"~")


@dataclass(frozen=True)
class PlacedFrame:
    index: int
    packet: bytes  # as the decoder reports it: flag, frame without FCS, flag
    length: int  # bytes on the air between the flags, FCS included
    open_flag_start: int  # first sample of the opening flag
    close_flag_end: int  # first sample after the closing flag


def ui_frame(index, length, rng):
    """Return (frame without FCS, frame with FCS) for a UI frame of `length` bytes."""
    header = (
        _ax25_address("APRS")
        + _ax25_address(f"T{index:03d}", ssid=index % 16, final=True)
        + b"\x03\xf0"
    )
    info = f">{index:04d} ".encode()
    info += bytes(rng.integers(0x20, 0x7F, length - 2 - len(header) - len(info), dtype=np.uint8))
    body = header + info
    return body, body + _crc_x25(body).to_bytes(2, "little")


def bit_to_sample(bit, sample_rate):
    return int(np.ceil(bit * sample_rate / BAUDRATE - 1e-9))


def aprs_stream(
    lengths,
    spacing,
    *,
    keyed,
    seed,
    sample_rate=SAMPLE_RATE,
    lead_in=1.0,
    tail=1.0,
    txdelay_flags=60,
    jitter=0.1,
    snr_db=25.0,
    starts=None,
    same_frame=False,
):
    """NBFM IQ carrying Bell 202 AX.25 frames whose data start `spacing` s apart (with jitter).

    keyed=False keeps the carrier up and fills the gaps with idle flags.
    keyed=True sends each frame as its own transmission (TXDELAY flags, frame, two
    tail flags) with only noise between transmissions. With half the default TXDELAY a run
    that starts just before a transmission can miss its frame, although another run over
    the same samples decodes it.
    starts gives the time each frame's data starts instead, in seconds, and same_frame
    sends one frame every time.
    """
    rng = np.random.default_rng(seed)
    bits: list[int] = []
    carrier: list[bool] = []
    placed = []
    for index, length in enumerate(lengths):
        if starts is None:
            start = lead_in + index * spacing + rng.uniform(-jitter, jitter)
        else:
            start = starts[index]
        target = int(round(start * BAUDRATE))
        if keyed:
            gap = target - 8 * txdelay_flags - len(bits)
            assert gap >= 0, "transmissions overlap"
            bits += [0] * gap
            carrier += [False] * gap
            preamble = FLAG * txdelay_flags
        else:
            preamble = FLAG * max((target - len(bits)) // 8, 1)
        bits += preamble
        carrier += [True] * len(preamble)
        open_bit = len(bits) - 8
        if same_frame:
            body, frame = ui_frame(0, int(length), np.random.default_rng(0))
        else:
            body, frame = ui_frame(index, int(length), rng)
        on_air = _bit_stuff(_least_significant_bits(frame)) + FLAG + (FLAG * 2 if keyed else [])
        bits += on_air
        carrier += [True] * len(on_air)
        close_bit = open_bit + 8 + len(_bit_stuff(_least_significant_bits(frame))) + 8
        placed.append(
            PlacedFrame(
                index=index,
                packet=b"~" + body + b"~",
                length=int(length),
                open_flag_start=bit_to_sample(open_bit, sample_rate),
                close_flag_end=bit_to_sample(close_bit, sample_rate),
            )
        )
    tail_bits = int(tail * BAUDRATE) // 8 * 8
    bits += [0] * tail_bits if keyed else FLAG * (tail_bits // 8)
    carrier += [not keyed] * tail_bits

    bit_array = np.asarray(bits, dtype=np.int64)
    on = np.asarray(carrier, dtype=bool)
    nrzi = np.cumsum(1 - bit_array) % 2
    sample_count = int(len(bits) * sample_rate / BAUDRATE)
    symbol = np.minimum(
        np.floor(np.arange(sample_count) * BAUDRATE / sample_rate).astype(np.int64), len(bits) - 1
    )
    tones = np.where(nrzi[symbol] == 1, 2200.0, 1200.0)
    keying = on[symbol].astype(np.float64)
    audio = np.sin(np.cumsum(2 * np.pi * tones / sample_rate)) * keying
    iq = keying * np.exp(1j * np.cumsum(2 * np.pi * FM_DEVIATION * audio / sample_rate))
    sigma = np.sqrt(10 ** (-snr_db / 10) / 2)
    iq = iq + sigma * (rng.standard_normal(sample_count) + 1j * rng.standard_normal(sample_count))
    return iq.astype(np.complex64), placed


def decode_in_batches(
    iq, sample_rate=SAMPLE_RATE, chunk=CHUNK_SAMPLES, flowgraph_class=APRSFlowgraph
):
    """Feed IQ the way APRSDecoder.run() does, then flush as it does on stop."""
    packets = []
    flowgraph = flowgraph_class(
        sample_rate=sample_rate,
        callback=lambda packet, _callsigns: packets.append(packet),
    )
    for start in range(0, len(iq), chunk):
        flowgraph.process_samples(iq[start : start + chunk])
    flowgraph.flush_buffer()
    return packets, flowgraph


@pytest.mark.parametrize(
    ("keyed", "spacing", "count", "seed"),
    [(False, 1.3, 24, 1), (True, 2.9, 12, 2)],
    ids=["idle-flags", "keyed-transmissions"],
)
def test_every_frame_is_delivered_exactly_once(keyed, spacing, count, seed):
    lengths = np.random.default_rng(seed).integers(30, 101, count)
    iq, placed = aprs_stream(lengths, spacing, keyed=keyed, seed=seed)

    packets, _ = decode_in_batches(iq)

    counts = Counter(packets)
    sent = {frame.packet: frame.index for frame in placed}
    duplicated = sorted(sent[packet] for packet, seen in counts.items() if seen > 1)
    lost = sorted(frame.index for frame in placed if not counts[frame.packet])
    unexpected = [packet for packet in counts if packet not in sent]
    assert {"duplicated": duplicated, "lost": lost, "unexpected": unexpected} == {
        "duplicated": [],
        "lost": [],
        "unexpected": [],
    }


def _noise(seconds, rng=None):
    rng = rng or np.random.default_rng(1)
    count = int(seconds * SAMPLE_RATE)
    return (0.1 * (rng.standard_normal(count) + 1j * rng.standard_normal(count))).astype(
        np.complex64
    )


def repeated(starts, seconds=13.0):
    """Return IQ that keys the same 40 byte frame at each start time, and the packet."""
    iq, placed = aprs_stream(
        [40] * len(starts),
        0,
        keyed=True,
        seed=4,
        starts=starts,
        same_frame=True,
        tail=seconds - starts[-1] - 0.3,
    )
    return iq, placed[0].packet


def forwarded(monkeypatch, iq):
    """Decode in 5 s batches fed 0.128 s at a time, then flush.

    Returns what was forwarded and the samples of each flowgraph that ran.
    """
    runs = []
    vector_source = aprsdecoder.blocks.vector_source_c

    def recording_source(data, repeat):
        runs.append(np.array(data, dtype=np.complex64))
        return vector_source(data, repeat=repeat)

    monkeypatch.setattr(aprsdecoder.blocks, "vector_source_c", recording_source)
    packets, _ = decode_in_batches(iq)
    return packets, runs


# With 0.128 s chunks the first batch is 0 s to 5.12 s. Each later batch starts 3 s before
# the previous one ends and adds 2.048 s: 2.12 s to 7.168 s, then 4.168 s to 9.216 s.
def test_the_same_frame_sent_in_the_next_batch_is_forwarded_again(monkeypatch):
    # The first is over before the second batch starts. The second lies after the samples
    # the first two batches share.
    iq, packet = repeated([1.0, 5.6])

    packets, runs = forwarded(monkeypatch, iq)

    assert packets == [packet] * 2
    # After the second batch come the samples it shares with the first.
    first_end = len(runs[0])
    second_start = first_end - 3 * SAMPLE_RATE
    assert np.array_equal(runs[1], iq[second_start : second_start + len(runs[1])])
    assert np.array_equal(runs[2], iq[second_start:first_end])


def test_the_same_frame_sent_again_right_after_the_shared_samples_is_forwarded_again(
    monkeypatch,
):
    # The first lies in the samples the second batch shares with the first batch, so the
    # second batch decodes both and forwards one.
    iq, packet = repeated([3.5, 5.6])

    packets, _ = forwarded(monkeypatch, iq)

    assert packets == [packet] * 2


@pytest.mark.parametrize("start", [3.5, 4.5], ids=["in-two-batches", "in-three-batches"])
def test_a_frame_in_the_shared_samples_is_forwarded_once(start, monkeypatch):
    iq, packet = repeated([start])

    packets, _ = forwarded(monkeypatch, iq)

    assert packets == [packet]


def test_a_frame_cut_by_the_end_of_a_batch_is_forwarded_once(monkeypatch):
    # The first batch ends inside the frame, and the second decodes it whole.
    iq, packet = repeated([5.0])

    packets, runs = forwarded(monkeypatch, iq)

    assert packets == [packet]
    # The second batch decodes nothing the first one did, so its shared samples are not
    # decoded again: the second run is the third batch.
    assert len(runs[1]) > 3 * SAMPLE_RATE


def test_the_same_frame_sent_back_to_back_is_forwarded_each_time(monkeypatch):
    iq, placed = aprs_stream([40] * 30, 0.4, keyed=False, seed=5, jitter=0, same_frame=True)

    packets, _ = forwarded(monkeypatch, iq)

    assert packets == [placed[0].packet] * 30


def test_samples_without_a_packet_are_decoded_once(monkeypatch):
    packets, runs = forwarded(monkeypatch, _noise(13.0))

    assert packets == []
    # 5.12 s, then three more steps of 2.048 s, then the flush.
    assert len(runs) == 5


BODY, _ = ui_frame(0, 40, np.random.default_rng(0))
FORWARDED = (b"~" + BODY + b"~", {"from": "T000-0", "to": "APRS-0"})


def scripted_flowgraph(plan, monkeypatch, batch_interval=5.0):
    """Return a real flowgraph whose run n does what plan[n] says.

    "decodes" hands the real message handler one frame, as the deframer would. "fails"
    raises while the run is set up, and "decodes, then fails" after the frame was handed
    over. Also returns what each run so far did and what reached the callback, as lists.
    """
    pdu = gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(BODY), list(BODY)))
    followed = []
    demodulator = aprsdecoder.afsk_demodulator

    def scripted_demodulator(**kwargs):
        followed.append(plan[len(followed)] if len(followed) < len(plan) else "not planned")
        if followed[-1] == "fails":
            raise RuntimeError("demodulator failed")
        return demodulator(**kwargs)

    class ScriptedHandler(aprsdecoder.APRSMessageHandler):
        def __init__(self, callback):
            super().__init__(callback)
            if followed[-1].startswith("decodes"):
                self.handle_msg(pdu)
            if followed[-1].endswith("then fails"):
                raise RuntimeError("flowgraph failed")

    monkeypatch.setattr(aprsdecoder, "afsk_demodulator", scripted_demodulator)
    monkeypatch.setattr(aprsdecoder, "APRSMessageHandler", ScriptedHandler)
    packets = []
    flowgraph = APRSFlowgraph(
        sample_rate=SAMPLE_RATE,
        callback=lambda packet, callsigns: packets.append((packet, callsigns)),
        batch_interval=batch_interval,
    )
    return flowgraph, followed, packets


def run_batches(flowgraph, count):
    """Feed noise for count batches of 5 s that keep 3 s."""
    rng = np.random.default_rng(1)
    flowgraph.process_samples(_noise(flowgraph.batch_interval, rng))
    for _ in range(count - 1):
        flowgraph.process_samples(_noise(flowgraph.batch_interval - flowgraph.OVERLAP_SECONDS, rng))


def test_a_frame_in_three_overlapping_batches_is_forwarded_once(monkeypatch):
    # The second and the third batch decode the packet again, and so do the samples each
    # shares with the batch before it.
    plan = ["decodes"] * 5
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch)

    run_batches(flowgraph, 3)

    assert followed == plan
    assert packets == [FORWARDED]


@pytest.mark.parametrize("failure", ["fails", "decodes, then fails"])
def test_a_packet_is_forwarded_when_the_decode_of_the_shared_samples_fails(failure, monkeypatch):
    # The second batch decodes the packet the first one forwarded. The run that would tell
    # whether it lies in the samples they share fails, so it counts as sent again.
    plan = ["decodes", "decodes", failure]
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch)

    run_batches(flowgraph, 2)

    assert followed == plan
    assert packets == [FORWARDED] * 2


def test_a_packet_decoded_before_its_batch_failed_is_forwarded(monkeypatch):
    # A failed batch keeps its samples, so the next one decodes the samples they share.
    plan = ["decodes, then fails", "decodes", "decodes"]
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch)

    run_batches(flowgraph, 2)

    assert followed == plan
    assert packets == [FORWARDED]


def test_a_frame_decoded_again_after_a_batch_without_it_is_forwarded_again(monkeypatch):
    # Only the previous batch counts, and it did not decode the packet.
    plan = ["decodes", "idle", "decodes"]
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch)

    run_batches(flowgraph, 3)

    assert followed == plan
    assert packets == [FORWARDED] * 2


@pytest.mark.parametrize("batch_interval", [2.0, 3.0])
def test_a_batch_no_longer_than_the_overlap_keeps_nothing_and_shares_no_packets(
    batch_interval, monkeypatch
):
    # Nothing is kept from a batch that is not longer than the overlap, so the same packet
    # in the next batch is a new transmission.
    plan = ["decodes", "decodes"]
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch, batch_interval)

    for _ in range(2):
        flowgraph.process_samples(_noise(batch_interval))
        assert len(flowgraph.sample_buffer) == 0

    assert followed == plan
    assert packets == [FORWARDED] * 2


def test_a_packet_sent_again_after_a_flush_is_forwarded(monkeypatch):
    # The flush decodes the kept 3 s once more with the new samples, and then the 3 s on
    # their own, which yield the packet too.
    plan = ["decodes"] * 6
    flowgraph, followed, packets = scripted_flowgraph(plan, monkeypatch)

    flowgraph.process_samples(_noise(5.0))
    flowgraph.process_samples(_noise(0.1))
    flowgraph.flush_buffer()

    assert followed == plan[:3]
    assert packets == [FORWARDED]

    # The flush kept nothing, so the next batch shares no samples with it.
    flowgraph.process_samples(_noise(5.0))

    assert followed == plan[:4]
    assert packets == [FORWARDED] * 2

    # The batch after that starts with the end of this one, where the packet is a repeat.
    flowgraph.process_samples(_noise(2.0))

    assert followed == plan
    assert packets == [FORWARDED] * 2
