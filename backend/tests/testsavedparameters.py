"""Decoder parameters have one set of names where they are saved, shown and sent."""

import logging

import pytest

from demodulators.decoderspec import DecoderCapabilities, Parameter
from handlers.entities import vfo as handlers
from handlers.entities.decoderconfig import get_decoder_config
from pipeline.config.decoderconfigservice import decoder_config_service
from pipeline.config.savedparameters import (
    map_scheduler_decoder_parameters,
    saved_decoder_parameters,
    suggested_decoder_parameters,
)
from pipeline.registries.decoderregistry import decoder_registry
from session.background import BackgroundSessions, ReceivingSession
from vfos.parameters import decoder_parameter_overrides
from vfos.state import VFOManager

LOGGER = logging.getLogger(__name__)
SESSION = "saved-parameters-session"
DECODERS = decoder_registry.list_decoders()


@pytest.fixture
def beacon(monkeypatch):
    """A decoder the code does not name, with settings that have no field of their own."""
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
            Parameter("rate", int, default=300, above=0, setting="baudrate"),
            Parameter("mode", str, default="slow", options=("slow", "fast")),
            Parameter("gain", float, default=3.0, optional=True),
        ),
    )
    monkeypatch.setitem(decoder_registry._decoders, "beacon", decoder)


@pytest.fixture
def vfos(monkeypatch):
    manager = VFOManager()
    monkeypatch.setattr(manager, "_session_vfo_states", {})
    monkeypatch.setattr(handlers.session_tracker, "get_session_sdr", lambda _sid: None)
    decoder_parameter_overrides.clear()
    yield manager
    decoder_parameter_overrides.clear()


async def apply(**updates):
    reply = await handlers.update_vfo_parameters(None, {"vfoNumber": 1, **updates}, LOGGER, SESSION)
    assert reply["success"] is True
    return decoder_parameter_overrides.get(f"{SESSION}_1")


def test_settings_get_the_names_they_are_saved_by(beacon):
    settings = {"baudrate": 50, "mode": "fast", "gain": 0.0, "framing": "ax25", "other": 1}

    assert saved_decoder_parameters("beacon", settings) == {
        "beacon_rate": 50,
        "beacon_mode": "fast",
        "beacon_gain": 0.0,
    }


def test_the_saved_name_wins_over_the_name_of_the_setting(beacon):
    parameters = {"beacon_rate": 50, "baudrate": 60}

    assert map_scheduler_decoder_parameters("BEACON", parameters) == {"baudrate": 50}


def test_geoscan_without_a_saved_frame_size_leaves_it_to_the_decoder(needs_decoder):
    needs_decoder("fsk")

    assert map_scheduler_decoder_parameters("fsk", {"fsk_framing": "geoscan"}) == {
        "framing": "geoscan"
    }


def test_a_setting_without_a_value_is_kept_only_where_the_decoder_may_choose(beacon):
    settings = {"baudrate": None, "gain": None}

    assert saved_decoder_parameters("beacon", settings) == {"beacon_gain": None}
    assert saved_decoder_parameters("apt", settings) == {}


def test_the_frame_size_is_saved_with_geoscan_only(needs_decoder):
    needs_decoder("fsk")
    nested = {"framing_params": {"frame_size": 74}}

    assert saved_decoder_parameters("fsk", {"framing": "geoscan", **nested}) == {
        "fsk_framing": "geoscan",
        "fsk_geoscan_frame_size": 74,
    }
    assert saved_decoder_parameters("fsk", {"framing": "ax25", **nested}) == {"fsk_framing": "ax25"}
    for empty in ({}, {"framing_params": None}):
        settings = {"framing": "geoscan", **empty}
        assert saved_decoder_parameters("fsk", settings) == {"fsk_framing": "geoscan"}


@pytest.mark.parametrize("name", DECODERS)
def test_the_settings_of_each_decoder_come_back_as_they_were_saved(name):
    parameters = decoder_registry.get_parameters(name)
    for pick in (0, -1):
        saved = {
            f"{name}_{parameter.key}": [
                parameter.default,
                *(parameter.options or parameter.suggestions),
            ][pick]
            for parameter in parameters
        }
        if f"{name}_geoscan_frame_size" in saved:
            saved[f"{name}_framing"] = "geoscan"

        overrides = map_scheduler_decoder_parameters(name, saved)

        assert saved_decoder_parameters(name, overrides) == saved


def test_a_suggestion_has_no_baud_rate_for_an_analog_signal(needs_decoder):
    needs_decoder("fsk")
    digital = decoder_config_service.get_config("fsk", transmitter={"baud": 4800, "mode": "FSK"})
    analog = decoder_config_service.get_config("fsk", transmitter={"baud": 0, "mode": "APT"})

    suggested = suggested_decoder_parameters("fsk", digital)
    assert suggested["fsk_baudrate"] == 4800
    assert suggested["fsk_framing"] == digital.framing

    assert analog.baudrate == 0
    assert "fsk_baudrate" not in suggested_decoder_parameters("fsk", analog)


def test_a_suggestion_keeps_a_zero_a_false_and_a_value_outside_the_limits(needs_decoder):
    needs_decoder("aprs")
    needs_decoder("lora")
    # A satellite may swap the tones, which the catalogue gives as a negative deviation.
    swapped = decoder_config_service.get_config("aprs", transmitter={"deviation": -1200})
    lora = decoder_config_service.get_config("lora", overrides={"ldro_mode": 0, "has_crc": False})

    assert suggested_decoder_parameters("aprs", swapped)["aprs_deviation"] == -1200
    suggested = suggested_decoder_parameters("lora", lora)
    assert (suggested["lora_ldro_mode"], suggested["lora_has_crc"]) == (0, False)


def test_a_suggestion_leaves_out_what_the_configuration_does_not_say(beacon):
    config = decoder_config_service.get_config("beacon", overrides={"mode": "fast", "gain": None})

    assert suggested_decoder_parameters("beacon", config) == {"beacon_mode": "fast"}


async def test_the_suggested_configuration_has_the_saved_names_too(needs_decoder):
    needs_decoder("bpsk")
    request = {"decoder_type": "bpsk", "transmitter": {"baud": 2400, "mode": "DBPSK"}}

    reply = await get_decoder_config(None, request, LOGGER, SESSION)

    assert reply["data"]["baudrate"] == 2400
    assert reply["data"]["parameters"] == {
        "bpsk_baudrate": 2400,
        "bpsk_framing": reply["data"]["framing"],
        "bpsk_differential": True,
    }


async def test_the_live_view_sends_the_saved_names(beacon, vfos):
    assert await apply(
        decoder="beacon", parameters={"beacon_rate": 50, "beacon_mode": "fast", "fsk_framing": "x"}
    ) == {"baudrate": 50, "mode": "fast"}

    # A later message need not repeat the decoder.
    assert await apply(parameters={"beacon_rate": 60}) == {"baudrate": 60}
    # Without settings the last ones stay.
    assert await apply(parameters={}, volume=3) == {"baudrate": 60}
    assert await apply(volume=4) == {"baudrate": 60}


async def test_the_live_view_may_still_send_the_names_of_the_decoder(vfos, needs_decoder):
    needs_decoder("fsk")
    settings = {"baudrate": 1200, "framing": "geoscan", "framing_params": {"frame_size": 74}}

    assert await apply(decoder="fsk", **settings) == settings
    decoder_parameter_overrides.clear()
    assert (
        await apply(
            parameters={
                "fsk_baudrate": 1200,
                "fsk_framing": "geoscan",
                "fsk_geoscan_frame_size": 74,
            }
        )
        == settings
    )


async def test_settings_for_no_vfo_or_decoder_are_ignored(beacon, vfos):
    reply = await handlers.update_vfo_parameters(
        None, {"vfoNumber": 0, "parameters": {"beacon_rate": 50}}, LOGGER, SESSION
    )

    assert reply["success"] is True
    assert await apply(parameters={"beacon_rate": 50}) is None


def test_a_browser_that_joins_gets_the_saved_names(beacon, vfos):
    config = decoder_config_service.get_config("beacon", overrides={"baudrate": 50, "mode": "fast"})
    for number, decoder in ((1, "beacon"), (2, "beacon"), (3, "none")):
        vfos.update_vfo_state(SESSION, number, center_freq=100, active=True, decoder=decoder)
    # Set since the decoder started, and set for one that does not run.
    decoder_parameter_overrides[f"{SESSION}_1"] = {"baudrate": 60}
    decoder_parameter_overrides[f"{SESSION}_2"] = {"gain": 1.5}
    process_info = {"decoders": {SESSION: {1: {"config": config}}}}

    shown = BackgroundSessions().describe(ReceivingSession(SESSION, "sdr", None), process_info)
    vfo = shown["vfos"]

    assert vfo[1]["parameters"] == {"beacon_rate": 60, "beacon_mode": "fast"}
    assert vfo[2]["parameters"] == {"beacon_gain": 1.5}
    assert vfo[3]["parameters"] == {}

    # Explicit Auto must survive a join even when the declared default is numeric.
    decoder_parameter_overrides[f"{SESSION}_1"] = {"gain": None}
    joined = BackgroundSessions().describe(ReceivingSession(SESSION, "sdr", None), process_info)
    assert joined["vfos"][1]["parameters"]["beacon_gain"] is None
