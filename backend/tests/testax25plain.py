"""Plain AX.25, sent without the G3RUH scrambler, decodes through the FSK and BPSK decoders.

gr-satellites has two AX.25 framings: "AX.25 G3RUH" and "AX.25", which has no scrambler.
Both were decoded with the G3RUH descrambler, so frames sent without it never decoded.
"""

import numpy as np
import pytest

from constants import FramingType
from crud.transmitters import add_transmitter
from pipeline.config.decoderconfigservice import DecoderConfigService
from telemetry.context import ParseContext

PLAIN, G3RUH = "ax25_plain", FramingType.AX25
CALLSIGNS = {"from": "N0CALL-0", "to": "TEST-0"}
FSK_RATE, FSK_BAUD, FSK_DEVIATION = 48_000, 9_600, 2_400


def _signals():
    pytest.importorskip("gnuradio")  # Present in the container image.
    import tests.testbpskbaudrates as signals

    return signals


def _fsk(bits):
    tones = np.repeat(np.where(bits == 1, FSK_DEVIATION, -FSK_DEVIATION), FSK_RATE // FSK_BAUD)
    phase = 2 * np.pi * np.cumsum(tones) / FSK_RATE
    noise = np.random.default_rng(3).normal(scale=0.05, size=(2, phase.size))
    return (np.exp(1j * phase) + noise[0] + 1j * noise[1]).astype(np.complex64)


@pytest.mark.parametrize(
    "framing, scrambled, decodes",
    [(PLAIN, False, True), (G3RUH, True, True), (G3RUH, False, False), (PLAIN, True, False)],
)
def test_each_ax25_framing_decodes_its_own_frames_through_the_fsk_decoder(
    framing, scrambled, decodes
):
    signals = _signals()
    from demodulators.fskdecoder import FSKFlowgraph

    frames = signals._frames(4)
    decoded = []
    flowgraph = FSKFlowgraph(
        FSK_RATE,
        lambda packet, callsigns: decoded.append((packet, callsigns)),
        baudrate=FSK_BAUD,
        deviation=FSK_DEVIATION,
        framing=framing,
    )

    flowgraph.process_samples(_fsk(signals._line_bits(frames, g3ruh=scrambled)), 0, 0)
    flowgraph.flush_buffer()

    expected = [(b"\x7e" + frame + b"\x7e", CALLSIGNS) for frame in frames]
    assert decoded == (expected if decodes else [])


@pytest.mark.integration
@pytest.mark.parametrize("framing, decodes", [(PLAIN, True), (G3RUH, False)])
def test_plain_ax25_decodes_through_the_bpsk_decoder(framing, decodes):
    signals = _signals()
    from demodulators.bpskdecoder import BPSKFlowgraph

    frames = signals._frames(4)
    decoded = []
    flowgraph = BPSKFlowgraph(
        sample_rate=signals.SAMPLES_PER_SYMBOL * 1200,
        callback=lambda packet, callsigns: decoded.append((packet, callsigns)),
        baudrate=1200,
        framing=framing,
    )

    samples = signals._bpsk(frames, 1200, g3ruh=False)
    for start in range(0, len(samples), 4096):
        flowgraph.process_samples(samples[start : start + 4096], 0, 0)
    flowgraph.flush_buffer()

    expected = [(b"\x7e" + frame + b"\x7e", CALLSIGNS) for frame in frames]
    assert decoded == (expected if decodes else [])


@pytest.mark.parametrize(
    "framing, wrapped, callsigns",
    [(PLAIN, True, CALLSIGNS), (G3RUH, True, CALLSIGNS), (FramingType.DOKA, False, None)],
)
def test_the_bpsk_decoder_wraps_and_names_only_ax25_frames(framing, wrapped, callsigns):
    frame = _signals()._frames(1)[0]
    from gnuradio import gr

    from demodulators.bpskdecoder import BPSKMessageHandler

    received = []
    handler = BPSKMessageHandler(lambda *packet: received.append(packet), framing=framing)
    handler.handle_msg(gr.pmt.cons(gr.pmt.PMT_NIL, gr.pmt.init_u8vector(len(frame), list(frame))))

    assert received == [(b"\x7e" + frame + b"\x7e" if wrapped else frame, callsigns)]


@pytest.mark.parametrize(
    "decoder, norad_id, baudrate, frequency, framing",
    [
        ("fsk", 56315, 9600, 436_050_000, PLAIN),  # NEUDOSE, "AX.25"
        ("bpsk", 32789, 1200, 145_867_000, PLAIN),  # DELFI-C3, "AX.25"
        ("fsk", 41474, 9600, 437_345_000, G3RUH),  # MINXSS, "AX.25 G3RUH"
        ("bpsk", 49275, 9600, 437_075_000, G3RUH),  # CUAVA-1, "AX.25 G3RUH"
    ],
)
def test_a_satellite_gets_the_ax25_framing_its_catalogue_entry_names(
    decoder, norad_id, baudrate, frequency, framing
):
    pytest.importorskip("satellites")  # The gr-satellites database is in the container image.
    config = DecoderConfigService().get_config(
        decoder,
        satellite={"norad_id": norad_id},
        transmitter={"baud": baudrate, "downlink_low": frequency},
    )

    assert config.config_source == "satellite_config"
    assert config.framing == framing


@pytest.mark.asyncio
async def test_a_transmitter_saved_with_plain_ax25_gets_it(db_session):
    saved = await add_transmitter(
        db_session,
        {
            "target_key": "mission:test",
            "description": "9k6 FSK downlink",
            "type": "Telemetry",
            "status": "active",
            "downlinkLow": 436050000,
            "mode": "FSK",
            "baud": 9600,
            "framing": "ax25_plain",
        },
    )
    assert saved["success"], saved.get("error")

    config = DecoderConfigService().get_config("fsk", transmitter=saved["data"])

    assert config.framing == PLAIN


def test_plain_ax25_packets_are_parsed_as_ax25():
    context = ParseContext.from_metadata({"decoder_config": {"framing": "ax25_plain"}})

    assert (context.protocol, context.hdlc_flags) == ("ax25", True)
