"""The decoder registry collects what each decoder's module declares."""

import importlib
import logging

import pytest

from demodulators.decoderspec import DecoderCapabilities
from pipeline.registries import decoderregistry
from pipeline.registries.decoderregistry import DECODER_MODULES, decoder_registry, load_decoders

pytestmark = pytest.mark.unit

# What the registry held before the declarations moved next to each class: class name,
# needs_raw_iq, required_demodulator, demodulator_mode, default_bandwidth,
# supports_transmitter_config, restart_on_params.
EXPECTED = {
    "adsb": (
        "AdsbDecoder",
        True,
        None,
        None,
        2000000,
        False,
        ["adsb_save_interval", "adsb_capture_messages"],
    ),
    "radiosonde": (
        "RadiosondeDecoder",
        True,
        None,
        None,
        20000,
        False,
        ["radiosonde_type", "radiosonde_sample_rate", "radiosonde_save_interval"],
    ),
    "lora": (
        "LoRaDecoder",
        True,
        None,
        None,
        125000,
        True,
        [
            "sf",
            "bw",
            "cr",
            "sync_word",
            "preamble_len",
            "fldro",
            "ldro_mode",
            "implicit_header",
            "payload_length",
            "has_crc",
            "invert_iq",
        ],
    ),
    "aprs": (
        "APRSDecoder",
        True,
        None,
        None,
        12500,
        True,
        ["baudrate", "af_carrier", "deviation", "framing"],
    ),
    "sstv": ("SSTVDecoder", True, None, None, 12500, True, ["sstv_mode"]),
    "fsk": (
        "FSKDecoder",
        True,
        None,
        None,
        20000,
        True,
        ["baudrate", "deviation", "framing", "framing_params"],
    ),
    "gmsk": (
        "GMSKDecoder",
        True,
        None,
        None,
        20000,
        True,
        ["baudrate", "deviation", "framing", "framing_params"],
    ),
    "gfsk": (
        "GFSKDecoder",
        True,
        None,
        None,
        20000,
        True,
        ["baudrate", "deviation", "framing", "framing_params"],
    ),
    "bpsk": (
        "BPSKDecoder",
        True,
        None,
        None,
        20000,
        True,
        ["baudrate", "differential", "framing", "framing_params"],
    ),
    "gnss": (
        "GNSSSdrDecoder",
        True,
        None,
        None,
        2000000,
        True,
        [
            "gnss_sample_rate",
            "gnss_total_channels",
            "gnss_output_rate_ms",
            "gnss_doppler_max",
            "gnss_enable_gps",
            "gnss_enable_galileo",
            "gnss_enable_glonass",
            "gnss_enable_beidou",
            "gnss_enable_qzss",
        ],
    ),
}


def _module_or_skip(name):
    reason = decoderregistry.unavailable_decoder_reasons.get(name)
    if reason is not None:
        pytest.skip(f"{name} cannot be imported here: {reason}")
    return importlib.import_module(DECODER_MODULES[name])


def test_every_decoder_has_a_module():
    assert sorted(DECODER_MODULES) == sorted(EXPECTED)


def test_the_geoscan_image_decoder_is_gone():
    assert "geoscanimage" not in DECODER_MODULES
    assert not decoder_registry.exists("geoscanimage")
    assert decoder_registry.get_unavailable_reason("geoscanimage") is None
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("demodulators.geoscanimage")


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_each_decoder_module_declares_its_decoder_next_to_its_class(name):
    module = _module_or_skip(name)
    class_name = EXPECTED[name][0]

    assert isinstance(module.DECODER, DecoderCapabilities)
    assert module.DECODER.name == name
    assert module.DECODER.decoder_class is getattr(module, class_name)
    # The registry holds the module's own declaration.
    assert decoder_registry.get_capabilities(name) is module.DECODER


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_the_registry_holds_what_it_held_before(name):
    _module_or_skip(name)
    capabilities = decoder_registry.get_capabilities(name)

    assert (
        capabilities.decoder_class.__name__,
        capabilities.needs_raw_iq,
        capabilities.required_demodulator,
        capabilities.demodulator_mode,
        capabilities.default_bandwidth,
        capabilities.supports_transmitter_config,
        capabilities.restart_on_params,
    ) == EXPECTED[name]


def test_a_decoder_whose_module_fails_to_import_is_left_out_with_the_reason(monkeypatch, caplog):
    reasons = {}
    monkeypatch.setattr(decoderregistry, "unavailable_decoder_reasons", reasons)

    with caplog.at_level(logging.WARNING, logger="decoder-registry"):
        loaded = load_decoders(
            {"missing": "demodulators.no_such_decoder", "spec": "demodulators.decoderspec"}
        )

    # Neither is registered: one cannot be imported, the other declares no decoder.
    assert loaded == {}
    assert reasons["missing"].startswith("ModuleNotFoundError: ")
    assert reasons["spec"].startswith("AttributeError: ")
    assert len(caplog.records) == 2


def test_the_other_decoders_still_load_when_one_fails(monkeypatch):
    monkeypatch.setattr(decoderregistry, "unavailable_decoder_reasons", {})
    _module_or_skip("adsb")

    loaded = load_decoders(
        {"missing": "demodulators.no_such_decoder", "adsb": DECODER_MODULES["adsb"]}
    )

    assert list(loaded) == ["adsb"]
    assert loaded["adsb"] is importlib.import_module(DECODER_MODULES["adsb"]).DECODER


def test_only_a_decoder_that_takes_audio_needs_an_internal_demodulator():
    def capabilities(needs_raw_iq, required_demodulator):
        return DecoderCapabilities(
            name="test",
            decoder_class=object,
            needs_raw_iq=needs_raw_iq,
            required_demodulator=required_demodulator,
            demodulator_mode=None,
            default_bandwidth=1000,
            supports_transmitter_config=False,
            restart_on_params=[],
            description="",
        )

    assert capabilities(False, "ssb").needs_internal_demod
    assert not capabilities(True, None).needs_internal_demod
    assert not capabilities(True, "ssb").needs_internal_demod
    assert not capabilities(False, None).needs_internal_demod
