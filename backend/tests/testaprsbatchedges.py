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
    txdelay_flags=30,
    jitter=0.1,
    snr_db=25.0,
):
    """NBFM IQ carrying Bell 202 AX.25 frames whose data start `spacing` s apart (with jitter).

    keyed=False keeps the carrier up and fills the gaps with idle flags.
    keyed=True sends each frame as its own transmission (TXDELAY flags, frame, two
    tail flags) with only noise between transmissions.
    """
    rng = np.random.default_rng(seed)
    bits: list[int] = []
    carrier: list[bool] = []
    placed = []
    for index, length in enumerate(lengths):
        target = int(round((lead_in + index * spacing + rng.uniform(-jitter, jitter)) * BAUDRATE))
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


def forwarded_count(decoded_in, monkeypatch):
    """Run real 5 s batches that keep 3 s, with a scripted frame in some of them.

    Batch n hands the real message handler one frame when decoded_in[n] is True, as
    the deframer would. Returns how often that frame reaches the callback.
    """
    body, _ = ui_frame(0, 40, np.random.default_rng(0))
    pdu = gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(body), list(body)))
    handlers = []

    class ScriptedHandler(aprsdecoder.APRSMessageHandler):
        def __init__(self, callback):
            super().__init__(callback)
            handlers.append(self)
            if decoded_in[len(handlers) - 1]:
                self.handle_msg(pdu)

    monkeypatch.setattr(aprsdecoder, "APRSMessageHandler", ScriptedHandler)
    rng = np.random.default_rng(1)

    def noise(seconds):
        count = int(seconds * SAMPLE_RATE)
        return (0.1 * (rng.standard_normal(count) + 1j * rng.standard_normal(count))).astype(
            np.complex64
        )

    packets = []
    flowgraph = APRSFlowgraph(
        sample_rate=SAMPLE_RATE, callback=lambda packet, _callsigns: packets.append(packet)
    )
    flowgraph.process_samples(noise(flowgraph.batch_interval))
    for _ in decoded_in[1:]:
        flowgraph.process_samples(noise(flowgraph.batch_interval - flowgraph.OVERLAP_SECONDS))

    assert len(handlers) == len(decoded_in)
    return packets.count(b"~" + body + b"~")


@pytest.mark.parametrize(
    "decoded_in",
    [[True, True, True], [True, False, True]],
    ids=["in-three-windows", "missed-in-the-middle-window"],
)
def test_a_frame_in_three_overlapping_windows_is_forwarded_once(decoded_in, monkeypatch):
    assert forwarded_count(decoded_in, monkeypatch) == 1


def test_a_frame_decoded_again_once_no_window_overlaps_the_first_is_forwarded_again(monkeypatch):
    # Batch 3 starts 6 s after batch 0, which ends after 5 s: a new transmission.
    assert forwarded_count([True, False, False, True], monkeypatch) == 2
