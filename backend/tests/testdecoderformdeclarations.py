"""Each decoder declares what its settings form starts with, offers and shows."""

import pytest
from pydantic import TypeAdapter, ValidationError

from demodulators.decoderspec import Parameter
from pipeline.config.parameterrules import check_overrides, parameter_rule
from pipeline.registries import decoderregistry
from pipeline.registries.decoderregistry import decoder_registry

DECODERS = sorted(decoderregistry.DECODER_MODULES)


def _accepts(parameter, value):
    try:
        TypeAdapter(parameter_rule(parameter)).validate_python(value, strict=True)
    except ValidationError:
        return False
    return True


def _parameters(name, needs_decoder):
    needs_decoder(name)
    return decoder_registry.get_capabilities(name).parameters


@pytest.mark.parametrize("name", DECODERS)
def test_each_default_is_a_value_the_parameter_accepts(name, needs_decoder):
    for parameter in _parameters(name, needs_decoder):
        assert _accepts(parameter, parameter.default), (name, parameter.key, parameter.default)


@pytest.mark.parametrize("name", DECODERS)
def test_each_suggestion_is_accepted_and_offered_once(name, needs_decoder):
    for parameter in _parameters(name, needs_decoder):
        offered = [repr(value) for value in parameter.suggestions]
        assert len(offered) == len(set(offered)), (name, parameter.key)
        for value in parameter.suggestions:
            assert _accepts(parameter, value), (name, parameter.key, value)


@pytest.mark.parametrize("name", DECODERS)
def test_a_parameter_has_either_options_or_suggestions(name, needs_decoder):
    for parameter in _parameters(name, needs_decoder):
        assert not (parameter.options and parameter.suggestions), (name, parameter.key)


@pytest.mark.parametrize("name", DECODERS)
def test_a_parameter_is_shown_by_a_value_of_another_parameter(name, needs_decoder):
    parameters = {parameter.key: parameter for parameter in _parameters(name, needs_decoder)}
    for parameter in parameters.values():
        if parameter.shown_when is None:
            continue
        key, value = parameter.shown_when
        assert key != parameter.key and key in parameters, (name, parameter.key)
        assert _accepts(parameters[key], value), (name, parameter.key, value)


def test_the_form_values_of_the_packet_and_lora_decoders(needs_decoder):
    fsk = {parameter.key: parameter for parameter in _parameters("fsk", needs_decoder)}
    assert fsk["baudrate"].default == 9600 and 1200 in fsk["baudrate"].suggestions
    assert fsk["deviation"].default is None and fsk["deviation"].suggestions[0] is None
    assert fsk["geoscan_frame_size"].shown_when == ("framing", "geoscan")
    assert _parameters("gmsk", needs_decoder) == tuple(fsk.values())

    lora = {parameter.key: parameter for parameter in _parameters("lora", needs_decoder)}
    assert lora["sync_word"].default == [0x12]
    assert lora["sync_word"].suggestions[:3] == ([0, 0], [8, 16], [0])
    assert len(lora["sync_word"].suggestions) == 258
    assert lora["payload_length"].suggestions == tuple(range(1, 256))
    assert lora["has_crc"].default is True
    assert lora["has_crc"].shown_when == lora["payload_length"].shown_when
    assert lora["payload_length"].shown_when == ("implicit_header", True)

    gnss = {parameter.key: parameter for parameter in _parameters("gnss", needs_decoder)}
    systems = {key: gnss[key].default for key in gnss if key.startswith("enable_")}
    assert systems == {
        "enable_gps": True,
        "enable_galileo": False,
        "enable_glonass": False,
        "enable_beidou": False,
        "enable_qzss": False,
    }


def test_the_form_values_leave_the_checks_alone():
    # A list default would make the parameter unhashable, and the checks cache by parameter.
    plain = Parameter("sync_word", list, minimum=0, maximum=4095, longest=2)
    declared = Parameter(
        "sync_word",
        list,
        minimum=0,
        maximum=4095,
        longest=2,
        default=[0x12],
        suggestions=([0, 0], [0x34]),
        shown_when=("mode", "x"),
    )

    assert declared == plain and hash(declared) == hash(plain)
    check_overrides("lora", (declared,), {"sync_word": [0x34]})
    with pytest.raises(ValueError, match="sync_word"):
        check_overrides("lora", (declared,), {"sync_word": [5000]})
