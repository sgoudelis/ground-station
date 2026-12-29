"""The packet decoders' configuration, from the satellite, the transmitter and the overrides."""

import pytest

from pipeline.config import packetconfig
from pipeline.config.decoderconfig import DecoderConfig
from pipeline.config.packetconfig import PacketConfig

SATELLITE = {"norad_id": 99999, "name": "Test"}


@pytest.fixture
def lookup(monkeypatch):
    """Answer the gr-satellites lookup with the given parameters, or fail it."""

    def answer(parameters=None, error=None):
        def get_decoder_parameters(**_kwargs):
            if error is not None:
                raise error
            return parameters

        monkeypatch.setattr(
            packetconfig.satellite_configs(), "get_decoder_parameters", get_decoder_parameters
        )

    return answer


@pytest.mark.parametrize("baud", [0, -1200, None, "-"])
def test_aprs_runs_at_1200_baud_without_a_usable_transmitter_rate(baud):
    config = PacketConfig("aprs")({}, {"baud": baud}, {})

    assert config.baudrate == 1200


@pytest.mark.parametrize(
    "mode, baudrate",
    [("APT", 0), ("AFSK", 1200), ("GNSS", 0), ("BPSK", 9600), ("GMSK", 9600), ("CW", 9600)],
)
def test_a_transmitter_without_a_rate_gets_the_default_of_its_mode(mode, baudrate):
    assert PacketConfig("fsk")({}, {"mode": mode}, {}).baudrate == baudrate
    assert PacketConfig("fsk")({}, {"mode": mode, "baud": "-"}, {}).baudrate == baudrate


@pytest.mark.parametrize("given, deviation", [("1200", 600), ("fast", 5000)])
def test_an_override_rate_sets_the_default_deviation_when_it_is_a_number(given, deviation):
    config = PacketConfig("fsk")({}, {"mode": "GFSK"}, {"baudrate": given})

    # The override itself is kept as given. The default deviation comes from the rate it
    # reads as, or from the transmitter's mode when it is not a number.
    assert (config.baudrate, config.deviation) == (given, deviation)


@pytest.mark.parametrize(
    "baudrate, deviation", [(1200, 600), (2400, 1200), (4800, 2400), (9600, 5000), (19200, 9600)]
)
def test_an_fsk_deviation_without_metadata_follows_the_rate(baudrate, deviation):
    assert PacketConfig("fsk")({}, {"baud": baudrate}, {}).deviation == deviation


def test_a_transmitter_may_leave_the_deviation_empty():
    assert PacketConfig("fsk")({}, {"baud": 9600, "deviation": None}, {}).deviation is None


@pytest.mark.parametrize(
    "mode, description, framing",
    [
        ("", "GEOSCAN telemetry", "geoscan"),
        ("FSK", "USP beacon", "usp"),
        ("", "CCSDS frames", "doka"),
        ("", "DOKA", "doka"),
        ("", "G3RUH scrambled", "ax25"),
        ("", "AX.25 beacon", "ax25"),
        ("GEOSCAN", "", "geoscan"),
        ("USP", "", "usp"),
        ("DOKA", "", "doka"),
        ("AX25", "", "ax25"),
        ("FSK", "telemetry", "ax25"),
    ],
)
def test_the_framing_is_read_from_the_description_then_the_mode(mode, description, framing):
    config = PacketConfig("fsk")({}, {"mode": mode, "description": description}, {})

    assert config.framing == framing


def test_a_failed_satellite_lookup_falls_back_to_the_transmitter(lookup):
    lookup(error=RuntimeError("no catalogue"))

    config = PacketConfig("fsk")(SATELLITE, {"baud": 9600, "description": "USP"}, {})

    assert (config.framing, config.config_source) == ("usp", "transmitter_metadata")
    assert config.satellite == SATELLITE


@pytest.mark.parametrize(
    "transmitter, source",
    [
        ({"baud": 2400, "description": "DOKA"}, "transmitter_metadata"),
        ({"baud": 2400}, "smart_default"),
    ],
)
def test_a_satellite_missing_from_gr_satellites_uses_the_transmitter(lookup, transmitter, source):
    lookup({"source": "default", "framing": "usp", "deviation": 100})

    config = PacketConfig("fsk")(SATELLITE, transmitter, {})

    assert (config.framing, config.deviation) == (
        "doka" if "description" in transmitter else "ax25",
        1200,
    )
    assert config.config_source == source


@pytest.mark.parametrize("frame_size, expected", [(74, 74), (None, 66)])
def test_geoscan_framing_from_gr_satellites_has_a_frame_size(lookup, frame_size, expected):
    lookup({"source": "satellite_config", "framing": "geoscan", "frame_size": frame_size})

    config = PacketConfig("fsk")(SATELLITE, {"baud": 9600}, {})

    assert config.framing_params == {"frame_size": expected}


def test_other_framing_from_gr_satellites_has_no_frame_size(lookup):
    lookup({"source": "satellite_config", "framing": "usp", "deviation": 3000})

    config = PacketConfig("fsk")(SATELLITE, {"baud": 9600}, {})

    assert (config.framing, config.deviation, config.framing_params) == ("usp", 3000, {})


def test_aprs_keeps_its_own_framing_and_takes_the_carrier_from_the_transmitter(lookup):
    lookup({"source": "default", "af_carrier": 2200})

    config = PacketConfig("aprs")(SATELLITE, {"baud": 1200, "af_carrier": 1800}, {})

    assert (config.framing, config.af_carrier, config.deviation) == ("aprs", 1800, 500)


def test_an_override_rate_that_is_a_whole_number_sets_the_default_deviation():
    assert PacketConfig("fsk")({}, {"baud": 9600}, {"baudrate": 2400}).deviation == 1200


def test_a_saved_transmitter_framing_and_deviation_win_over_gr_satellites(lookup):
    lookup({"source": "satellite_config", "framing": "usp", "deviation": 3000})

    config = PacketConfig("fsk")(
        SATELLITE, {"baud": 9600, "framing": "doka", "deviation": 4000}, {}
    )

    assert (config.framing, config.deviation) == ("doka", 4000.0)
    assert config.config_source == "transmitter_metadata"


@pytest.mark.parametrize("framing, expected", [("AX100_RS", "ax100_rs"), ("aprs", "usp")])
def test_a_saved_transmitter_framing_is_used_when_the_fsk_decoder_has_it(framing, expected):
    transmitter = {"baud": 9600, "description": "USP", "framing": framing, "deviation": -562.5}

    config = PacketConfig("gfsk")({}, transmitter, {})

    assert (config.framing, config.deviation) == (expected, -562.5)


def test_bpsk_has_no_deviation():
    assert PacketConfig("bpsk")({}, {"baud": 1200, "mode": "DBPSK"}, {}).deviation is None


@pytest.mark.parametrize(
    "key, value",
    [
        ("baudrate", 1200),
        ("framing", "usp"),
        ("deviation", 2500.0),
        ("af_carrier", 1800),
        ("differential", True),
        ("sf", 9),
        ("bw", 250000),
        ("cr", 2),
        ("sync_word", [0x12]),
        ("preamble_len", 12),
        ("fldro", True),
        ("gnss_sample_rate", 2_000_000),
        ("gnss_total_channels", 12),
        ("gnss_output_rate_ms", 100),
        ("gnss_doppler_max", 5000),
        ("gnss_enable_gps", False),
        ("gnss_enable_galileo", True),
        ("gnss_enable_glonass", True),
        ("gnss_enable_beidou", True),
        ("gnss_enable_qzss", True),
    ],
)
def test_an_override_sets_its_field(key, value):
    config = DecoderConfig(baudrate=0, framing="ax25", config_source="smart_default")

    config.apply_overrides({key: value})

    assert (getattr(config, key), config.config_source) == (value, "manual")


def test_an_sstv_mode_override_is_normalized():
    config = DecoderConfig(baudrate=0, framing="sstv", config_source="smart_default")

    assert config.apply_overrides({"sstv_mode": " Robot36 "}).sstv_mode == "robot36"
    assert config.apply_overrides({"sstv_mode": None}).sstv_mode == "auto"


@pytest.mark.parametrize(
    "existing, merged",
    [
        (None, {"frame_size": 74}),
        ({}, {"frame_size": 74}),
        ({"frame_size": 66, "other": 1}, {"frame_size": 74, "other": 1}),
    ],
)
def test_framing_parameter_overrides_are_merged(existing, merged):
    config = DecoderConfig(
        baudrate=0, framing="geoscan", config_source="smart_default", framing_params=existing
    )

    config.apply_overrides({"framing_params": {"frame_size": 74}})
    config.apply_overrides({"framing_params": "not a dict"})

    assert config.framing_params == merged


@pytest.mark.parametrize("named", ["USP", "GEOSCAN"])
def test_bpsk_runs_ax25_for_a_framing_it_does_not_have(named):
    transmitter = {"baud": 9600, "description": f"{named} telemetry"}

    config = PacketConfig("bpsk")({}, transmitter, {})

    assert (config.framing, config.framing_params) == ("ax25", {})
    assert PacketConfig("fsk")({}, transmitter, {}).framing == named.lower()


@pytest.mark.parametrize("framing", ["ax100_asm", "ax100_rs", "geoscan", "usp"])
def test_bpsk_runs_ax25_for_a_catalogue_framing_it_does_not_have(lookup, framing):
    lookup({"source": "satellite_config", "framing": framing, "frame_size": 74})

    config = PacketConfig("bpsk")(SATELLITE, {"baud": 9600}, {})

    assert (config.framing, config.framing_params) == ("ax25", {})
    assert PacketConfig("fsk")(SATELLITE, {"baud": 9600}, {}).framing == framing


def test_bpsk_runs_ax25_for_a_saved_task_with_a_framing_it_does_not_have():
    saved = {"framing": "geoscan", "framing_params": {"frame_size": 74}, "baudrate": 1200}

    config = PacketConfig("bpsk")({}, {}, saved)

    assert (config.framing, config.framing_params, config.baudrate) == ("ax25", {}, 1200)


@pytest.mark.parametrize("framing", ["ax25", "ax25_plain", "doka"])
def test_bpsk_keeps_each_framing_it_has(framing):
    assert PacketConfig("bpsk")({}, {}, {"framing": framing}).framing == framing


def test_bpsk_falls_back_even_when_the_transmitter_has_no_mode_or_baud():
    config = PacketConfig("bpsk")({}, {"mode": None, "baud": None}, {"framing": "usp"})
    assert (config.baudrate, config.framing) == (9600, "ax25")


def test_a_missing_mode_keeps_differential_decoding_in_catalogue_fallback(lookup):
    lookup({"source": "default", "differential": True})
    config = PacketConfig("bpsk")(
        SATELLITE, {"mode": None, "description": "DOKA", "baud": 1200}, {}
    )
    assert (config.framing, config.differential) == ("doka", True)
