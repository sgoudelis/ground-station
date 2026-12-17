"""Decoders declare their parameters, and the backend's lists are built from them."""

import pytest
from pydantic import TypeAdapter, ValidationError

from common import continuous
from common.continuous import Definition
from demodulators.decoderspec import DecoderCapabilities, Parameter
from observations.tasks.decoderhandler import map_scheduler_decoder_parameters
from pipeline.config.parameterrules import parameter_rule
from pipeline.registries import decoderregistry
from pipeline.registries.decoderregistry import decoder_registry

PACKET = {"baudrate", "framing", "deviation", "framing_params"}
# The keys of each decoder's configuration that its parameters set.
SETTINGS = {
    "adsb": {"adsb_save_interval", "adsb_capture_messages"},
    "aprs": {"baudrate", "af_carrier", "deviation"},
    "bpsk": {"baudrate", "framing", "differential"},
    "fsk": PACKET,
    "gfsk": PACKET,
    "gmsk": PACKET,
    "gnss": {
        "gnss_sample_rate",
        "gnss_total_channels",
        "gnss_output_rate_ms",
        "gnss_doppler_max",
        "gnss_enable_gps",
        "gnss_enable_galileo",
        "gnss_enable_glonass",
        "gnss_enable_beidou",
        "gnss_enable_qzss",
    },
    "lora": {
        "sf",
        "bw",
        "cr",
        "sync_word",
        "preamble_len",
        "ldro_mode",
        "fldro",
        "implicit_header",
        "payload_length",
        "has_crc",
        "invert_iq",
    },
    "radiosonde": {"radiosonde_type", "radiosonde_sample_rate", "radiosonde_save_interval"},
    "sstv": {"sstv_mode"},
}


def _accepts(parameter, value):
    try:
        TypeAdapter(parameter_rule(parameter)).validate_python(value, strict=True)
    except ValidationError:
        return False
    return True


@pytest.fixture
def payload():
    return {
        "id": "8a8f4f0e-3c56-4f0b-9c3e-3a1f4f6f2b10",
        "name": "Test",
        "sdr": {"id": "5f6a0f5e-0a3e-4a39-8f1f-1c2d3e4f5a6b", "sample_rate": 2_400_000},
        "vfos": [
            {
                "id": "0d1c2b3a-4f5e-4a6b-8c7d-9e0f1a2b3c4d",
                "frequency": 437_000_000,
                "bandwidth": 20_000,
                "modulation": "none",
                "decoder": "none",
            }
        ],
    }


def test_a_parameter_sets_its_key_unless_it_names_another_and_keeps_its_aliases():
    decoder = DecoderCapabilities(
        name="x",
        decoder_class=object,
        needs_raw_iq=True,
        required_demodulator=None,
        demodulator_mode=None,
        default_bandwidth=1,
        supports_transmitter_config=False,
        restart_on_params=[],
        description="",
        parameters=(
            Parameter("rate", int),
            Parameter("mode", str, setting="x_mode"),
            Parameter("power", int, aliases=("old_power",)),
        ),
    )

    assert decoder.settings == {"rate", "x_mode", "power", "old_power"}


@pytest.mark.parametrize("name", sorted(SETTINGS))
def test_each_decoder_declares_the_settings_its_editor_sends(name, needs_decoder):
    needs_decoder(name)

    assert decoder_registry.get_capabilities(name).settings == SETTINGS[name]


def test_every_registered_decoder_is_in_the_table():
    assert set(decoderregistry.DECODER_MODULES) == set(SETTINGS)


def test_the_accepted_settings_are_those_of_the_loaded_decoders():
    accepted = decoder_registry.parameter_settings()

    assert accepted == set().union(*(SETTINGS[name] for name in decoder_registry.list_decoders()))
    # No decoder reads these two, which the live VFO handler used to take.
    assert not {"pipeline", "target_sample_rate"} & accepted


def test_a_decoder_the_registry_does_not_hold_has_no_parameters():
    assert decoder_registry.get_parameters("apt") == ()


def test_a_stored_task_sets_adsb_settings_and_still_the_packet_size():
    adsb = {"adsb_save_interval": 0, "adsb_capture_messages": True}

    assert map_scheduler_decoder_parameters("adsb", adsb) == adsb
    assert map_scheduler_decoder_parameters("adsb", {"packet_size": 128}) == {"packet_size": 128}
    assert map_scheduler_decoder_parameters("adsb", {"pipeline": "x"}) == {}


def test_a_stored_task_sets_the_settings_of_a_decoder_the_code_does_not_name(monkeypatch):
    decoder = DecoderCapabilities(
        name="beacon",
        decoder_class=object,
        needs_raw_iq=True,
        required_demodulator=None,
        demodulator_mode=None,
        default_bandwidth=1,
        supports_transmitter_config=False,
        restart_on_params=[],
        description="",
        parameters=(
            Parameter("rate", int, setting="symbol_rate"),
            Parameter("mode", str, aliases=("old_mode",)),
        ),
    )
    monkeypatch.setitem(decoder_registry._decoders, "beacon", decoder)

    assert map_scheduler_decoder_parameters("beacon", {"beacon_rate": 50, "beacon_mode": "a"}) == {
        "symbol_rate": 50,
        "mode": "a",
    }
    assert map_scheduler_decoder_parameters("beacon", {"beacon_old_mode": "b"}) == {"old_mode": "b"}


def test_a_stored_lora_task_keeps_the_old_name_of_the_ldro_flag(needs_decoder):
    needs_decoder("lora")

    assert map_scheduler_decoder_parameters("lora", {"lora_fldro": True}) == {"fldro": True}


def test_a_frame_size_saved_without_geoscan_framing_sets_nothing(needs_decoder):
    needs_decoder("fsk")
    parameters = {"fsk_framing": "ax25", "fsk_geoscan_frame_size": 74}

    assert map_scheduler_decoder_parameters("fsk", parameters) == {"framing": "ax25"}


def test_a_vfo_runs_no_decoder_or_a_loaded_one_that_reads_iq():
    assert set(continuous.PARAMETERS) == {"none"} | decoder_registry.get_raw_iq_decoder_names()
    assert "morse" not in continuous.PARAMETERS
    assert "geoscanimage" not in continuous.PARAMETERS
    assert set(continuous.PARAMETERS["adsb"]) == {"save_interval", "capture_messages"}


def test_a_decoder_that_takes_audio_is_refused(payload):
    payload["vfos"][0]["decoder"] = "morse"

    with pytest.raises(ValidationError, match="Unsupported decoder: morse"):
        Definition.model_validate(payload)


def test_a_decoder_that_cannot_be_loaded_is_refused_with_the_reason(payload, monkeypatch):
    monkeypatch.setitem(decoderregistry.unavailable_decoder_reasons, "wspr", "ImportError: no")
    payload["vfos"][0]["decoder"] = "wspr"

    with pytest.raises(ValidationError, match="The wspr decoder is unavailable: ImportError: no"):
        Definition.model_validate(payload)


def test_a_parameter_without_limits_is_checked_as_its_plain_type():
    # The model tells a flag from a number by this.
    assert parameter_rule(Parameter("flag", bool)) is bool
    assert parameter_rule(Parameter("count", int)) is int


def test_a_parameter_with_options_takes_only_those():
    mode = Parameter("mode", str, options=("auto", "fast"))
    size = Parameter("size", int, options=(66, 74))

    assert _accepts(mode, "fast") and not _accepts(mode, "slow")
    assert _accepts(size, 74) and not _accepts(size, 70)


def test_a_number_is_held_to_its_limits():
    rate = Parameter("rate", int, above=0, maximum=10)
    level = Parameter("level", int, minimum=0, maximum=32)

    assert _accepts(rate, 1) and _accepts(rate, 10)
    assert not _accepts(rate, 0) and not _accepts(rate, 11)
    assert _accepts(level, 0) and _accepts(level, 32)
    assert not _accepts(level, -1) and not _accepts(level, 33)


def test_a_float_is_finite_and_may_be_left_empty_only_when_optional():
    deviation = Parameter("deviation", float, optional=True)
    carrier = Parameter("carrier", float, above=0, maximum=100)

    assert _accepts(deviation, 2400.0) and _accepts(deviation, None)
    assert not _accepts(deviation, float("inf")) and not _accepts(deviation, float("nan"))
    assert _accepts(carrier, 100.0) and not _accepts(carrier, 0.0)
    assert not _accepts(carrier, None) and not _accepts(carrier, float("inf"))


def test_a_list_holds_whole_numbers_within_the_limits_and_no_more_than_allowed():
    word = Parameter("sync_word", list, minimum=0, maximum=4095, longest=2)

    assert _accepts(word, [18]) and _accepts(word, [0, 4095])
    assert not _accepts(word, [4096]) and not _accepts(word, [-1])
    assert not _accepts(word, [1, 2, 3])
