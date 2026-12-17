"""Each decoder declares how its configuration is resolved, and the service follows it."""

from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter, ValidationError

from demodulators.decoderspec import DecoderCapabilities, Parameter
from pipeline.config.decoderconfig import DecoderConfig
from pipeline.config.decoderconfigservice import DecoderConfigService
from pipeline.config.packetconfig import PacketConfig
from pipeline.config.parameterrules import check_overrides, parameter_rule
from pipeline.registries import decoderregistry
from pipeline.registries.decoderregistry import decoder_registry
from session.background import BackgroundSessions
from vfos.parameters import decoder_parameter_overrides
from vfos.state import VFOManager

SATELLITE = {"norad_id": 99999, "name": "Test"}
TRANSMITTER = {"mode": "BEACON", "baud": 50}
PARAMETERS = (
    Parameter("rate", int, above=0, maximum=1000, setting="symbol_rate", aliases=("rate_hz",)),
    Parameter("baudrate", int, above=0),
    Parameter("mode", str, options=("slow", "fast"), setting="beacon_mode"),
)


def beacon(parameters=PARAMETERS, **declared):
    return DecoderCapabilities(
        name="beacon",
        decoder_class=object,
        needs_raw_iq=True,
        required_demodulator=None,
        demodulator_mode=None,
        default_bandwidth=1000,
        supports_transmitter_config=True,
        restart_on_params=["symbol_rate", "baudrate"],
        description="",
        parameters=parameters,
        **declared,
    )


@pytest.fixture
def register(monkeypatch):
    def add(decoder):
        monkeypatch.setitem(decoder_registry._decoders, decoder.name, decoder)

    return add


def test_a_decoder_without_a_hook_gets_the_overrides_it_declares(register):
    register(beacon())

    config = DecoderConfigService().get_config(
        "beacon",
        satellite=SATELLITE,
        transmitter=TRANSMITTER,
        overrides={"symbol_rate": 50, "baudrate": 1200, "framing": "ax25"},
    )

    # A setting with a field of its own goes in the field. An undeclared one is left out.
    assert config.settings == {"symbol_rate": 50}
    assert (config.baudrate, config.framing, config.config_source) == (1200, "beacon", "manual")
    assert (config.satellite, config.transmitter) == (SATELLITE, TRANSMITTER)


@pytest.mark.parametrize(
    "parameters, baudrate, framing",
    [
        ((), 0, "beacon"),
        ((Parameter("baudrate", int, above=0),), None, "beacon"),
        ((Parameter("framing", str, options=("ax25", "usp")),), 0, None),
    ],
)
def test_a_declared_setting_that_is_not_given_is_none(register, parameters, baudrate, framing):
    register(beacon(parameters))

    config = DecoderConfigService().get_config("beacon")

    assert config.settings == {}
    assert (config.baudrate, config.framing) == (baudrate, framing)
    assert config.config_source == "smart_default"
    assert (config.satellite, config.transmitter) == (None, None)


@pytest.mark.parametrize(
    "overrides, rate", [({"rate_hz": 50}, 50), ({"rate_hz": 50, "symbol_rate": 60}, 60)]
)
def test_an_older_key_sets_the_setting_it_stands_for(register, overrides, rate):
    register(beacon())

    config = DecoderConfigService().get_config("beacon", overrides=overrides)

    assert config.settings == {"symbol_rate": rate}
    assert config.config_source == "manual"


def test_a_hook_resolves_the_configuration_from_what_it_is_given(register):
    given = []

    def configure(satellite, transmitter, overrides):
        given.append((satellite, transmitter, overrides))
        return DecoderConfig(baudrate=50, framing="beacon", config_source="beacon")

    register(beacon(configure=configure))

    config = DecoderConfigService().get_config("beacon", transmitter=TRANSMITTER)

    assert config.config_source == "beacon"
    assert given == [({}, TRANSMITTER, {})]


@pytest.mark.parametrize(
    "overrides, mode, source",
    [
        ({"sstv_mode": " Robot36 "}, "robot36", "manual"),
        ({"sstv_mode": None}, "auto", "manual"),
        ({}, "auto", "smart_default"),
    ],
)
def test_an_sstv_mode_is_normalized(needs_decoder, overrides, mode, source):
    needs_decoder("sstv")

    config = DecoderConfigService().get_config("sstv", SATELLITE, TRANSMITTER, overrides)

    assert (config.sstv_mode, config.config_source) == (mode, source)
    assert (config.satellite, config.transmitter) == (SATELLITE, TRANSMITTER)


@pytest.mark.parametrize(
    "transmitter, overrides, source, channels",
    [
        ({}, {}, "smart_default", 24),
        ({"mode": "GNSS"}, {}, "transmitter_metadata", 24),
        ({"description": "L1"}, {"gnss_total_channels": 12}, "manual", 12),
    ],
)
def test_a_gnss_configuration_has_its_defaults_and_overrides(
    needs_decoder, transmitter, overrides, source, channels
):
    needs_decoder("gnss")

    config = DecoderConfigService().get_config("gnss", SATELLITE, transmitter, overrides)

    assert (config.config_source, config.gnss_total_channels) == (source, channels)
    assert (config.gnss_sample_rate, config.gnss_output_rate_ms, config.gnss_doppler_max) == (
        4_000_000,
        500,
        6000,
    )
    assert config.gnss_enable_gps and not config.gnss_enable_galileo
    assert (config.satellite, config.transmitter) == (SATELLITE, transmitter or None)


@pytest.mark.parametrize(
    "overrides, rate, source",
    [({}, 0, "radiosonde_defaults"), ({"radiosonde_type": "dfm"}, 2500, "manual")],
)
def test_a_radiosonde_configuration_follows_the_family(needs_decoder, overrides, rate, source):
    needs_decoder("radiosonde")

    config = DecoderConfigService().get_config("radiosonde", SATELLITE, TRANSMITTER, overrides)

    assert (config.baudrate, config.config_source) == (rate, source)
    assert (config.radiosonde_sample_rate, config.radiosonde_save_interval) == (48000, 5)


def test_an_unknown_decoder_is_refused():
    service = DecoderConfigService()

    with pytest.raises(ValueError, match="Unknown decoder: beacon"):
        service.get_config("beacon")


def test_a_decoder_that_cannot_be_loaded_is_refused_with_the_reason(monkeypatch):
    monkeypatch.setitem(decoderregistry.unavailable_decoder_reasons, "beacon", "ImportError: no")
    service = DecoderConfigService()

    with pytest.raises(ValueError, match="The beacon decoder is unavailable: ImportError: no"):
        service.get_config("beacon")


@pytest.mark.parametrize("name", ["fsk", "gmsk", "gfsk", "bpsk", "aprs"])
def test_each_packet_decoder_resolves_its_configuration_as_itself(name, needs_decoder):
    needs_decoder(name)

    configure = decoder_registry.get_capabilities(name).configure

    assert isinstance(configure, PacketConfig) and configure.decoder_type == name


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"symbol_rate": 0}, "The beacon rate is not valid: Input should be greater than 0"),
        ({"symbol_rate": True}, "The beacon rate is not valid"),
        ({"rate_hz": 0}, "The beacon rate is not valid"),
        (
            {"beacon_mode": "medium"},
            "The beacon mode is not valid: Input should be 'slow' or 'fast'",
        ),
    ],
)
def test_a_decoder_that_checks_its_overrides_refuses_one_that_does_not_fit(
    register, overrides, reason
):
    register(beacon(check_overrides=True))
    service = DecoderConfigService()

    with pytest.raises(ValueError, match=reason):
        service.get_config("beacon", overrides=overrides)
    assert service.get_config("beacon", overrides={"symbol_rate": 1000}).settings == {
        "symbol_rate": 1000
    }


def test_a_decoder_that_does_not_check_its_overrides_takes_them_as_given(register):
    register(beacon())

    config = DecoderConfigService().get_config("beacon", overrides={"symbol_rate": 0})

    assert config.settings == {"symbol_rate": 0}


def test_only_the_overrides_that_are_given_are_checked():
    check_overrides("beacon", PARAMETERS, {})
    check_overrides("beacon", PARAMETERS, {"framing": object()})


def test_a_whole_number_option_takes_neither_a_float_nor_a_boolean():
    rate = TypeAdapter(parameter_rule(Parameter("rate", int, options=(48000, 96000))))
    mode = TypeAdapter(parameter_rule(Parameter("mode", str, options=("slow", "fast"))))

    assert rate.validate_python(48000, strict=True) == 48000
    for value in (48000.0, True, "48000"):
        with pytest.raises(ValidationError, match="Input should be of type int"):
            rate.validate_python(value, strict=True)
    with pytest.raises(ValidationError, match="Input should be 48000 or 96000"):
        rate.validate_python(44100, strict=True)
    assert mode.validate_python("fast", strict=True) == "fast"


def test_a_setting_is_found_whether_or_not_it_has_a_field():
    config = DecoderConfig(baudrate=50, framing="beacon", config_source="", settings={"rate": 5})

    assert (config.value("baudrate"), config.value("rate"), config.value("other")) == (50, 5, None)
    assert config.to_dict()["settings"] == {"rate": 5}


def test_configurations_with_other_settings_differ():
    first = DecoderConfig(baudrate=50, framing="beacon", config_source="", settings={"rate": 5})
    second = DecoderConfig(baudrate=50, framing="beacon", config_source="", settings={"rate": 6})

    assert first != second
    assert first == DecoderConfig(
        baudrate=50, framing="beacon", config_source="", settings={"rate": 5}
    )


@pytest.mark.parametrize("rate, restarts", [(5, False), (6, True)])
async def test_a_live_vfo_restarts_its_decoder_when_a_setting_without_a_field_changes(
    monkeypatch, register, rate, restarts
):
    # The live VFO handler imports the receivers, which only the image has.
    from handlers.entities import vfo as handlers

    register(beacon())
    running = DecoderConfigService().get_config("beacon", overrides={"symbol_rate": 5})
    processes = SimpleNamespace(
        processes={"sdr-1": {"decoders": {"session-1": {1: {"config": running}}}}},
        get_active_decoder=lambda *_args: object(),
    )
    monkeypatch.setattr(handlers, "process_manager", processes)
    monkeypatch.setattr(
        handlers, "_decoder_param_overrides_cache", {"session-1_1": {"symbol_rate": rate}}
    )
    vfo_state = SimpleNamespace(
        vfo_number=1,
        decoder="beacon",
        locked_transmitter_id=None,
        center_freq=437_000_000,
        bandwidth=1000,
    )

    changed = await handlers.check_decoder_params_changed(
        "sdr-1", "session-1", vfo_state, SimpleNamespace(info=lambda *_args: None)
    )

    assert changed is restarts


def test_a_detached_session_keeps_the_settings_without_a_field(monkeypatch, register):
    # The frozen configuration is checked again when the VFO changes.
    register(beacon(check_overrides=True))
    monkeypatch.setattr(VFOManager(), "_session_vfo_states", {})
    sessions = BackgroundSessions()
    session = sessions.set_enabled("socket-1", "sdr-1", True)
    VFOManager().update_vfo_state(session.session_id, 1, center_freq=437_000_000, decoder="beacon")
    running = DecoderConfigService().get_config("beacon", overrides={"symbol_rate": 50})
    key = f"{session.session_id}_1"
    monkeypatch.setitem(decoder_parameter_overrides, key, {})

    assert sessions.detach("socket-1", {"decoders": {session.session_id: {1: {"config": running}}}})

    frozen = decoder_parameter_overrides[key]
    assert frozen["symbol_rate"] == 50 and "settings" not in frozen
    assert DecoderConfigService().get_config("beacon", overrides=frozen) == running


def test_a_declaration_built_by_position_keeps_its_parameters():
    declared = beacon()
    by_position = DecoderCapabilities(
        declared.name,
        declared.decoder_class,
        declared.needs_raw_iq,
        declared.required_demodulator,
        declared.demodulator_mode,
        declared.default_bandwidth,
        declared.supports_transmitter_config,
        declared.restart_on_params,
        declared.description,
        PARAMETERS,
    )

    assert by_position.parameters == PARAMETERS
    assert (by_position.configure, by_position.check_overrides) == (None, False)
