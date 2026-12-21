"""DOKA frames (CCSDS concatenated coding) must decode on the FSK decoder, and nothing else."""

import time

import numpy as np
import pmt
import satellites
from gnuradio import gr

from constants import FramingType
from demodulators.fskdecoder import FSKFlowgraph, FSKMessageHandler
from tests.testax100deframer import _ccsds_sequence
from tests.testfskbatchedges import SAMPLES_PER_SYMBOL, _feed, _fsk

BAUDRATE = 9600
SYNCWORD = bytes.fromhex("1acffc1d")
PAYLOAD_LENGTH = 223


class _Collect(gr.basic_block):
    """Keep the payload of every message."""

    def __init__(self):
        gr.basic_block.__init__(self, name="collect", in_sig=[], out_sig=[])
        self.payloads = []
        self.message_port_register_in(pmt.intern("in"))
        self.set_msg_handler(pmt.intern("in"), self.keep)

    def keep(self, message):
        self.payloads.append(bytes(pmt.u8vector_elements(pmt.cdr(message))))


def _codewords(payloads):
    """CCSDS (255,223) Reed-Solomon codewords in the dual basis."""
    flowgraph, encoder, collect = gr.top_block(), satellites.encode_rs(True, 1), _Collect()
    flowgraph.msg_connect((encoder, "out"), (collect, "in"))
    flowgraph.start()
    for payload in payloads:
        message = pmt.cons(pmt.PMT_NIL, pmt.init_u8vector(len(payload), list(payload)))
        encoder.to_basic_block()._post(pmt.intern("in"), message)
    deadline = time.monotonic() + 10
    while len(collect.payloads) < len(payloads) and time.monotonic() < deadline:
        time.sleep(0.01)
    flowgraph.stop()
    flowgraph.wait()
    assert [len(codeword) for codeword in collect.payloads] == [255] * len(payloads)
    return collect.payloads


def _convolved(bits):
    """CCSDS rate 1/2 convolutional code, constraint length 7, with the second output inverted."""
    state, symbols = 0, []
    for bit in bits.tolist():
        state = ((state << 1) | bit) & 0x7F
        symbols += [bin(state & 0x4F).count("1") & 1, 1 ^ bin(state & 0x6D).count("1") & 1]
    return np.array(symbols)


def test_every_doka_frame_decodes_and_nothing_else():
    rng = np.random.default_rng(5)
    payloads = [rng.bytes(PAYLOAD_LENGTH) for _ in range(8)]
    scrambler = _ccsds_sequence(255)
    bits = [rng.integers(0, 2, 400)]
    for codeword in _codewords(payloads):
        frame = SYNCWORD + bytes(a ^ b for a, b in zip(codeword, scrambler))
        # Random bits between the frames, as a receiver sees them.
        bits += [np.unpackbits(np.frombuffer(frame, dtype=np.uint8)), rng.integers(0, 2, 400)]
    # A run can end before it delivers a frame that stops right at the end of the samples, so
    # leave two seconds after the last one.
    bits.append(rng.integers(0, 2, BAUDRATE))

    decoded = []
    flowgraph = FSKFlowgraph(
        sample_rate=SAMPLES_PER_SYMBOL * BAUDRATE,
        callback=lambda payload, callsigns: decoded.append(payload),
        baudrate=BAUDRATE,
        deviation=5000,
        framing=FramingType.DOKA,
    )
    _feed(flowgraph, _fsk(_convolved(np.concatenate(bits)), BAUDRATE, 5000))
    flowgraph.flush_buffer()

    assert decoded == payloads


def _frame_bits(payload):
    """The bits of one DOKA frame before the convolutional code."""
    frame = SYNCWORD + bytes(a ^ b for a, b in zip(_codewords([payload])[0], _ccsds_sequence(255)))
    return np.unpackbits(np.frombuffer(frame, dtype=np.uint8))


def test_a_doka_frame_that_ends_just_before_the_samples_do_is_decoded():
    rng = np.random.default_rng(6)
    payload = rng.bytes(PAYLOAD_LENGTH)
    # 600 symbols follow the frame. The deframer has two decoders that feed one output, and
    # the one that finds no frame is done before the other has delivered this one.
    bits = [rng.integers(0, 2, 400), _frame_bits(payload), rng.integers(0, 2, 300)]
    samples = _fsk(_convolved(np.concatenate(bits)), BAUDRATE, 5000)

    for _ in range(8):
        decoded = []
        flowgraph = FSKFlowgraph(
            sample_rate=SAMPLES_PER_SYMBOL * BAUDRATE,
            callback=lambda payload, callsigns: decoded.append(payload),
            baudrate=BAUDRATE,
            deviation=5000,
            framing=FramingType.DOKA,
        )
        _feed(flowgraph, samples)
        flowgraph.flush_buffer()
        assert decoded == [payload]


def test_messages_that_arrive_after_the_handler_stopped_are_handled_in_order():
    handled = []
    handler = FSKMessageHandler(
        lambda payload, callsigns: handled.append(payload), framing=FramingType.DOKA
    )
    for payload in (b"first", b"second"):
        message = pmt.cons(pmt.PMT_NIL, pmt.init_u8vector(len(payload), list(payload)))
        handler.to_basic_block()._post(pmt.intern("in"), message)

    handler.handle_remaining()
    assert handled == [b"first", b"second"]

    handler.handle_remaining()
    assert handled == [b"first", b"second"]
