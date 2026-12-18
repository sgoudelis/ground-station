"""AX100 frames decode through the FSK decoder.

The AX100 deframer reads its own options, and the decoder's options lack one of them,
so every batch of an AX100 decoder ended in an error and nothing was decoded. The
decoder's options also set a sync word threshold of 13 bits, meant for USP.
"""

import logging

import numpy as np
import pytest

from constants import FramingType

pytestmark = pytest.mark.unit

SAMPLE_RATE = 48_000
BAUDRATE = 9_600
DEVIATION = 5_000
SYNCWORD = bytes.fromhex("930b51de")
PAYLOAD = bytes(range(1, 61))

# Golay (24,12) parity rows, as gr-satellites encodes the AX100 length field.
GOLAY_ROWS = (
    0x8008ED, 0x4001DB, 0x2003B5, 0x100769, 0x80ED1, 0x40DA3,
    0x20B47, 0x1068F, 0x8D1D, 0x4A3B, 0x2477, 0x1FFE,
)  # fmt: skip


def _golay24(value):
    parity = 0
    for row in GOLAY_ROWS:
        parity = (parity << 1) | (bin(row & value).count("1") & 1)
    return (parity << 12) | value


def _ccsds_sequence(length):
    """The CCSDS randomizer, h(x) = x^8 + x^7 + x^5 + x^3 + 1, seeded with ones."""
    state = [1] * 8
    bits = []
    for _ in range(length * 8):
        bits.append(state[0])
        state = state[1:] + [state[7] ^ state[5] ^ state[3] ^ state[0]]
    return np.packbits(bits).tobytes()


def _rs_parity(data):
    """CCSDS (255,223) Reed-Solomon parity in the conventional basis."""
    exp, log = [0] * 510, [0] * 256
    value = 1
    for power in range(255):
        exp[power] = exp[power + 255] = value
        log[value] = power
        value <<= 1
        if value & 0x100:
            value ^= 0x187

    def multiply(a, b):
        return exp[log[a] + log[b]] if a and b else 0

    generator = [1]
    for index in range(32):
        root = exp[(11 * (112 + index)) % 255]
        generator = [
            high ^ multiply(low, root) for high, low in zip(generator + [0], [0] + generator)
        ]
    parity = [0] * 32
    for byte in data:
        feedback = byte ^ parity[0]
        parity = [
            rest ^ multiply(coefficient, feedback)
            for rest, coefficient in zip(parity[1:] + [0], generator[1:])
        ]
    return bytes(parity)


def _asm_frame(payload, sync=SYNCWORD):
    codeword = payload + _rs_parity(payload)
    length_field = _golay24(len(codeword) | 0x200 | 0x400)  # scrambled, Reed-Solomon
    scrambled = bytes(a ^ b for a, b in zip(codeword, _ccsds_sequence(len(codeword))))
    return sync + length_field.to_bytes(3, "big") + scrambled


def _rs_frame(payload, sync=SYNCWORD):
    codeword = payload + _rs_parity(payload)
    return sync + bytes([len(codeword) + 1]) + codeword


FRAMES = {FramingType.AX100_ASM: _asm_frame, FramingType.AX100_RS: _rs_frame}


def _g3ruh(bits):
    from gnuradio import blocks, digital, gr

    flowgraph = gr.top_block()
    sink = blocks.vector_sink_b()
    flowgraph.connect(
        blocks.vector_source_b(bits.tolist()), digital.scrambler_bb(0x21, 0, 16), sink
    )
    flowgraph.run()
    return np.array(sink.data(), dtype=np.uint8)


def _iq(frame, framing):
    # Idle bytes before the frame, and enough after it to fill the deframer's packet.
    stream = b"\x55" * 32 + frame + b"\x55" * 280
    bits = np.unpackbits(np.frombuffer(stream, dtype=np.uint8))
    if framing == FramingType.AX100_RS:
        bits = _g3ruh(bits)
    tones = np.repeat(np.where(bits == 1, DEVIATION, -DEVIATION), SAMPLE_RATE // BAUDRATE)
    phase = 2 * np.pi * np.cumsum(tones) / SAMPLE_RATE
    noise = np.random.default_rng(7).normal(scale=0.05, size=(2, phase.size))
    return (np.exp(1j * phase) + noise[0] + 1j * noise[1]).astype(np.complex64)


def _decode(iq, framing):
    pytest.importorskip("gnuradio")  # Present in the container image.
    from demodulators.fskdecoder import FSKFlowgraph

    packets = []
    flowgraph = FSKFlowgraph(
        SAMPLE_RATE,
        lambda packet, _callsigns: packets.append(packet),
        baudrate=BAUDRATE,
        deviation=DEVIATION,
        framing=framing,
        logger=logging.getLogger("ax100-test"),
    )
    flowgraph.process_samples(iq, 0, 0)
    flowgraph.flush_buffer()
    return packets


@pytest.mark.parametrize("framing", FRAMES)
def test_an_ax100_frame_decodes_through_the_fsk_decoder(framing, caplog):
    caplog.set_level(logging.INFO, logger="ax100-test")
    pytest.importorskip("gnuradio")

    packets = _decode(_iq(FRAMES[framing](PAYLOAD), framing), framing)

    assert packets == [PAYLOAD]
    assert "Error processing buffer" not in caplog.text


@pytest.mark.parametrize("framing", FRAMES)
@pytest.mark.parametrize("bit_errors, decoded", [(4, True), (5, False)])
def test_the_ax100_sync_word_allows_four_bit_errors(framing, bit_errors, decoded):
    pytest.importorskip("gnuradio")
    sync = int.from_bytes(SYNCWORD, "big") ^ ((1 << bit_errors) - 1)

    frame = FRAMES[framing](PAYLOAD, sync=sync.to_bytes(4, "big"))
    packets = _decode(_iq(frame, framing), framing)

    assert packets == ([PAYLOAD] if decoded else [])


@pytest.mark.parametrize(
    "norad_id, baudrate, frequency, framing",
    [
        (43721, 9600, 437_350_000, FramingType.AX100_ASM),  # FACSAT-1
        (40949, 19200, 437_250_000, FramingType.AX100_RS),  # GOMX-3
    ],
)
def test_a_satellite_with_ax100_framing_gets_the_ax100_deframer(
    norad_id, baudrate, frequency, framing
):
    pytest.importorskip("satellites")  # The gr-satellites database is in the container image.
    from pipeline.config.decoderconfigservice import DecoderConfigService

    config = DecoderConfigService().get_config(
        "fsk",
        satellite={"norad_id": norad_id},
        transmitter={"baud": baudrate, "downlink_low": frequency},
    )

    assert config.config_source == "satellite_config"
    assert config.framing == framing
