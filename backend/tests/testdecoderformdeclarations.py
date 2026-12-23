"""Each decoder declares what its settings form starts with, offers and shows."""

import pytest
from pydantic import TypeAdapter, ValidationError

from demodulators.decoderspec import PACKET_BAUDRATE_LABELS, Parameter, ValueLabel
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


@pytest.mark.parametrize("name", DECODERS)
def test_the_decoder_and_each_parameter_have_a_label(name, needs_decoder):
    needs_decoder(name)
    decoder = decoder_registry.get_capabilities(name)
    texts = [decoder.label]
    for parameter in decoder.parameters:
        assert parameter.label, (name, parameter.key)
        texts += [parameter.label, parameter.help_text]
        for entry in parameter.value_labels:
            assert entry.label, (name, parameter.key, entry.value)
            texts += [entry.label, entry.help_text]
    assert decoder.label and all(text == text.strip() for text in texts), name


@pytest.mark.parametrize("name", DECODERS)
def test_each_value_label_is_for_an_offered_value_in_the_offered_order(name, needs_decoder):
    for parameter in _parameters(name, needs_decoder):
        offered = list(parameter.options or parameter.suggestions)
        labelled = [entry.value for entry in parameter.value_labels]
        assert labelled == [value for value in offered if value in labelled], (name, parameter.key)


def test_the_form_text_of_each_decoder(needs_decoder):
    for name in DECODERS:
        needs_decoder(name)
    labels = {name: decoder_registry.get_capabilities(name).label for name in DECODERS}
    assert labels == {
        "adsb": "ADS-B",
        "aprs": "APRS",
        "bpsk": "BPSK",
        "fsk": "FSK",
        "gfsk": "GFSK",
        "gmsk": "GMSK",
        "gnss": "GNSS",
        "lora": "LoRa",
        "radiosonde": "Radiosonde",
        "sstv": "SSTV",
    }

    def parameters(name):
        return {parameter.key: parameter for parameter in _parameters(name, needs_decoder)}

    def text(parameter, value):
        return next(entry for entry in parameter.value_labels if entry.value == value)[1:]

    fsk, bpsk, lora = parameters("fsk"), parameters("bpsk"), parameters("lora")
    assert (fsk["baudrate"].label, fsk["baudrate"].help_text) == (
        "Baud Rate",
        "Symbol rate in symbols/second",
    )
    assert fsk["baudrate"].value_labels == PACKET_BAUDRATE_LABELS == bpsk["baudrate"].value_labels
    assert text(fsk["baudrate"], 50) == ("50 baud", "RTTY")
    assert text(fsk["baudrate"], 9600) == ("9600 baud", "")
    assert text(fsk["baudrate"], 115200) == ("115200 baud", "Extremely high-speed links")
    assert len(fsk["baudrate"].value_labels) == len(fsk["baudrate"].suggestions) == 19

    assert [entry.value for entry in fsk["framing"].value_labels] == list(fsk["framing"].options)
    assert text(fsk["framing"], "doka") == (
        "DOKA (CCSDS)",
        "CCSDS concatenated frames (Russian satellites)",
    )
    # The BPSK form offers three of the framings, and describes DOKA in its own words.
    assert [entry.value for entry in bpsk["framing"].value_labels] == ["ax25", "ax25_plain", "doka"]
    assert text(bpsk["framing"], "doka") == (
        "DOKA (CCSDS)",
        "CCSDS Reed-Solomon frames (e.g., Chomptt)",
    )

    deviation = fsk["deviation"]
    assert [entry.value for entry in deviation.value_labels] == list(deviation.suggestions)
    assert text(deviation, None) == (
        "Auto (recommended)",
        "Automatically calculated: ~50% of baud rate",
    )
    assert text(deviation, 312.5) == ("312.5 Hz", "")
    # The form shows both as 1.2 kHz.
    assert text(deviation, 1200) == text(deviation, 1250) == ("1.2 kHz", "")
    assert text(deviation, 19200) == ("19.2 kHz", "")
    assert text(fsk["geoscan_frame_size"], 66) == (
        "66 bytes",
        "Most common (e.g., GEOSCAN-Edelveis)",
    )

    assert text(lora["sf"], 12) == ("SF12", "Slowest, longest range")
    assert text(lora["bw"], 31250) == ("31.25 kHz", "") and text(lora["bw"], 125000)[0] == "125 kHz"
    assert [entry[1:] for entry in lora["sync_word"].value_labels[:3]] == [
        ("Accept any sync word", ""),
        ("Legacy symbols [8, 16] (0x12)", ""),
        ("0x00 (0)", ""),
    ]
    assert text(lora["sync_word"], [0x2B]) == ("0x2B (43)", "")
    assert text(lora["sync_word"], [255]) == ("0xFF (255)", "")
    assert [entry.value for entry in lora["sync_word"].value_labels] == list(
        lora["sync_word"].suggestions
    )
    assert text(lora["payload_length"], 1) == ("1 bytes", "")
    assert text(lora["payload_length"], 255) == ("255 bytes", "")
    assert len(lora["payload_length"].value_labels) == 255
    assert lora["preamble_len"].label == "Preamble Length" and not lora["preamble_len"].value_labels
    assert "5\u20138" in lora["cr"].help_text

    gnss = parameters("gnss")
    assert {key: gnss[key].label for key in gnss if key.startswith("enable_")} == {
        "enable_gps": "GPS (L1 C/A)",
        "enable_galileo": "Galileo (E1B)",
        "enable_glonass": "GLONASS (L1 C/A)",
        "enable_beidou": "BeiDou (B1I)",
        "enable_qzss": "QZSS (L1 C/A)",
    }
    assert gnss["enable_gps"].help_text == "" and not gnss["total_channels"].value_labels
    assert text(gnss["sample_rate"], 4_000_000) == ("4.0 MS/s", "")
    assert text(gnss["doppler_max"], 10000) == ("10 kHz", "")

    aprs = parameters("aprs")
    assert text(aprs["baudrate"], 1200) == ("1200 baud", "Bell 202 (APRS, VHF packet radio)")
    assert text(aprs["af_carrier"], 1810) == ("1810 Hz", "Some satellite APRS variants")
    assert text(aprs["deviation"], 600) == ("600 Hz", "Some satellite APRS variants")
    assert text(parameters("sstv")["mode"], "wraase_sc2_180") == (
        "Force: Wraase SC2-180",
        "Ignore VIS and decode as Wraase SC2-180",
    )
    assert text(parameters("radiosonde")["type"], "m10m20") == ("M10 / M20", "")
    assert parameters("radiosonde")["save_interval"].label == "Packet save interval (seconds)"
    assert parameters("adsb")["capture_messages"].label == "Save raw ADS-B messages"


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
        label="Sync Word",
        help_text="Network byte",
        value_labels=(ValueLabel([0, 0], "Accept any sync word"),),
    )

    assert declared == plain and hash(declared) == hash(plain)
    check_overrides("lora", (declared,), {"sync_word": [0x34]})
    with pytest.raises(ValueError, match="sync_word"):
        check_overrides("lora", (declared,), {"sync_word": [5000]})
