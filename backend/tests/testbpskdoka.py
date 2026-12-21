"""DOKA frames (CCSDS Reed-Solomon) must decode on the BPSK decoder at either carrier phase."""

import numpy as np
import pytest
from gnuradio.filter import firdes
from scipy.signal import upfirdn

from constants import FramingType
from demodulators.bpskdecoder import BPSKFlowgraph
from demodulators.deframerfactory import bpsk_sign_matters
from tests.testax100deframer import _ccsds_sequence
from tests.testbpskbatchedges import SAMPLES_PER_SYMBOL
from tests.testfskdoka import PAYLOAD_LENGTH, SYNCWORD, _codewords

BAUDRATE = 9600
SAMPLE_RATE = SAMPLES_PER_SYMBOL * BAUDRATE
LEAD_BITS = 2000
GAP_BITS = 400
FRAME_BITS = 8 * (len(SYNCWORD) + 255)


def _frames(count, seed):
    """Payloads and, for each, the bits of its frame: sync marker and scrambled codeword."""
    payloads = [
        np.random.default_rng(seed).bytes(PAYLOAD_LENGTH) for seed in range(seed, seed + count)
    ]
    scrambler = _ccsds_sequence(255)
    frames = [
        SYNCWORD + bytes(a ^ b for a, b in zip(codeword, scrambler))
        for codeword in _codewords(payloads)
    ]
    return payloads, [np.unpackbits(np.frombuffer(frame, dtype=np.uint8)) for frame in frames]


def _bpsk(frames, tail_bits=BAUDRATE):
    """The frames as BPSK, a 1 sent as +1, with random bits around them as a receiver sees them."""
    rng = np.random.default_rng(11)
    bits = [rng.integers(0, 2, LEAD_BITS)]
    for frame in frames:
        bits += [frame, rng.integers(0, 2, GAP_BITS)]
    # A run can end before it delivers a frame that stops right at the end of the samples.
    bits.append(rng.integers(0, 2, tail_bits))
    taps = firdes.root_raised_cosine(
        SAMPLES_PER_SYMBOL, SAMPLE_RATE, BAUDRATE, 0.35, 11 * SAMPLES_PER_SYMBOL
    )
    return upfirdn(taps, np.concatenate(bits) * 2.0 - 1.0, SAMPLES_PER_SYMBOL).astype(np.complex64)


def _frame_end(count):
    """The sample at which the given number of frames have been sent."""
    return (LEAD_BITS + count * (FRAME_BITS + GAP_BITS) - GAP_BITS) * SAMPLES_PER_SYMBOL


def _gap_after(count):
    """The sample in the middle of the gap that follows the given number of frames."""
    return _frame_end(count) + GAP_BITS // 2 * SAMPLES_PER_SYMBOL


def _decode(samples, batch_ends=()):
    """Decode the samples in one batch, or in batches that end at the given samples."""
    decoded = []
    flowgraph = BPSKFlowgraph(
        sample_rate=SAMPLE_RATE,
        callback=lambda payload, callsigns: decoded.append(payload),
        baudrate=BAUDRATE,
        framing=FramingType.DOKA,
    )
    for piece in np.split(samples, list(batch_ends)):
        flowgraph.process_samples(piece, 0, 0)
    flowgraph.flush_buffer()
    return decoded


def test_every_doka_frame_decodes_at_both_phases_of_the_carrier():
    payloads, frames = _frames(6, seed=20)
    samples = _bpsk(frames)

    # The receiver locks to one of the two signals with every symbol inverted.
    assert _decode(samples) == payloads
    assert _decode(-samples) == payloads


def test_doka_frames_decode_on_both_sides_of_a_half_cycle_step_of_the_carrier():
    payloads, frames = _frames(6, seed=30)
    samples = _bpsk(frames)
    # Half way through, between two frames, the carrier turns half a cycle.
    samples[_gap_after(3) :] *= -1

    # Each side has its own deframer, and the two do not hand over their frames in step.
    assert sorted(_decode(samples)) == sorted(payloads)


def test_each_doka_frame_is_delivered_once_when_the_carrier_turns_between_batches():
    payloads, frames = _frames(40, seed=40)
    samples = _bpsk(frames, tail_bits=2 * BAUDRATE)
    # Three batches, each starting with the last half second of the one before. A batch
    # ends 2000 symbols after a frame, so that frame lies whole in the samples the next
    # batch starts with, and must not be forwarded again.
    batch_ends = [_frame_end(count) + 2000 * SAMPLES_PER_SYMBOL for count in (18, 38)]
    assert batch_ends[0] >= 5 * SAMPLE_RATE and batch_ends[1] - batch_ends[0] >= 5 * SAMPLE_RATE
    # The carrier turns half a cycle between two frames, just after the first batch has ended.
    turn = _gap_after(19)
    assert batch_ends[0] < turn < batch_ends[0] + SAMPLE_RATE // 10
    samples[turn:] *= -1

    assert sorted(_decode(samples, batch_ends)) == sorted(payloads)


def test_a_doka_frame_that_ends_just_before_the_samples_do_is_decoded():
    payloads, frames = _frames(1, seed=60)
    # 400 symbols follow the frame. The deframer that finds no frame is done first, and
    # must not end the run before the other has delivered this one.
    samples = _bpsk(frames, tail_bits=0)

    for turn in (1, -1) * 5:
        assert _decode(turn * samples) == payloads


@pytest.mark.parametrize(
    "framing, expected",
    [
        (FramingType.DOKA, True),
        (FramingType.AX25, False),
        (FramingType.AX25_PLAIN, False),
        # A framing the BPSK decoder has no deframer for runs as AX.25.
        (FramingType.USP, False),
    ],
)
def test_only_the_doka_framing_reads_the_sign_of_a_symbol(framing, expected):
    assert bpsk_sign_matters(framing) is expected
