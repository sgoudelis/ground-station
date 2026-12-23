"""What a decoder declares about itself, for the decoder registry."""

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple, Type


class ValueLabel(NamedTuple):
    """The English text the settings form shows for one value a parameter offers."""

    value: Any
    label: str
    help_text: str = ""


@dataclass(frozen=True)
class Parameter:
    """One setting of a decoder that a user or a schedule can change.

    A saved observation stores it under the decoder's name and the key, as in
    "fsk_baudrate".
    """

    key: str
    kind: type  # bool, int, float or str, or list for a list of whole numbers
    options: Tuple[Any, ...] = ()  # the only values allowed
    above: Optional[float] = None  # the value is greater than this
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    optional: bool = False  # None is allowed
    longest: Optional[int] = None  # the most items of a list. The limits are for each item.
    setting: Optional[str] = None  # its key in the decoder's configuration, when not the key
    aliases: Tuple[str, ...] = ()  # older configuration keys that are still accepted
    # For the settings form. They are left out of comparisons, as a list's default is a list.
    default: Any = field(default=None, compare=False)  # the value a new setting starts with
    # Values the form offers when others are allowed too. Without them it offers the options.
    suggestions: Tuple[Any, ...] = field(default=(), compare=False)
    # Show the parameter only when another parameter of the decoder has this value.
    shown_when: Optional[Tuple[str, Any]] = field(default=None, compare=False)
    # English text for the form. The frontend holds the translations and shows this text
    # when it has none.
    label: str = field(default="", compare=False)
    help_text: str = field(default="", compare=False)
    # The text of the values the form offers. A value without one is shown as it is.
    value_labels: Tuple[ValueLabel, ...] = field(default=(), compare=False)

    def describe(self, decoder: str) -> Dict[str, Any]:
        """What the frontend is told about the parameter, under the names it is saved by."""
        shown_when = None
        if self.shown_when:
            key, value = self.shown_when
            shown_when = {"key": f"{decoder}_{key}", "value": value}
        return {
            "key": f"{decoder}_{self.key}",
            "kind": self.kind.__name__,
            "default": self.default,
            "options": self.options,
            "suggestions": self.suggestions,
            "above": self.above,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "optional": self.optional,
            "longest": self.longest,
            "shown_when": shown_when,
            "label": self.label,
            "help_text": self.help_text,
            "value_labels": [value_label._asdict() for value_label in self.value_labels],
        }


# Baud rates the packet decoders offer in the settings form.
PACKET_BAUDRATES: Tuple[int, ...] = (50, 75, 110, 150, 200, 300, 600, 1200, 1250, 2400)
PACKET_BAUDRATES += (2500, 4800, 5000, 9600, 12500, 19200, 38400, 57600, 115200)

# What the form shows for each of them.
_BAUDRATE_HELP = {
    50: "RTTY",
    75: "RTTY",
    110: "Old RTTY standard",
    150: "RTTY",
    200: "Legacy satellites",
    300: "Low-speed satellite links",
    600: "Low-speed satellite links",
    38400: "High-speed UHF links",
    57600: "Very high-speed links",
    115200: "Extremely high-speed links",
}
PACKET_BAUDRATE_LABELS: Tuple[ValueLabel, ...] = tuple(
    ValueLabel(rate, f"{rate} baud", _BAUDRATE_HELP.get(rate, "")) for rate in PACKET_BAUDRATES
)


def default_fsk_deviation(baudrate: int) -> int:
    """Return the automatic deviation shared by FSK, GFSK and GMSK receivers."""
    if baudrate <= 1200:
        return 600
    if baudrate <= 2400:
        return 1200
    if baudrate <= 4800:
        return 2400
    if baudrate <= 9600:
        return 5000
    return int(baudrate * 0.5)


def packet_bandwidth(config: Any, *, default_deviation: float = 0) -> int:
    """Return the channel width in Hz of a packet signal, from its decoder's configuration.

    Three times the baud rate, or the deviation on both sides plus the baud rate when that
    is wider. The continuous-observation preset in the scheduler uses the same rule.
    A decoder can supply its effective Auto deviation without changing the saved config.
    """
    baudrate = config.baudrate or 0
    deviation = config.deviation if config.deviation is not None else default_deviation
    return int(max(3 * baudrate, 2 * abs(deviation) + baudrate))


def fsk_bandwidth(config: Any) -> int:
    """Include the receiver's effective deviation while preserving the saved Auto choice."""
    baudrate = config.baudrate or 0
    # BPSK uses packet_bandwidth directly: it has no automatic FSK deviation.
    return packet_bandwidth(
        config, default_deviation=default_fsk_deviation(baudrate) if baudrate > 0 else 0
    )


@dataclass
class DecoderCapabilities:
    """Capabilities and requirements for a decoder"""

    name: str
    decoder_class: Type
    needs_raw_iq: bool  # True = subscribes directly to IQ broadcaster, False = needs audio
    required_demodulator: Optional[str]  # Name of demodulator needed (None if needs_raw_iq=True)
    demodulator_mode: Optional[str]  # Specific mode for demodulator (e.g., "cw")
    default_bandwidth: int  # Default bandwidth in Hz
    supports_transmitter_config: bool  # True = can use locked transmitter settings
    restart_on_params: List[
        str
    ]  # List of DecoderConfig parameter names that trigger decoder restart
    description: str
    # Resolves the decoder's configuration from the satellite, the transmitter and the
    # overrides. Without it, the configuration holds the overrides of the declared
    # parameters as they are given.
    configure: Optional[Callable[[dict, dict, dict], Any]] = field(default=None, kw_only=True)
    # Refuse overrides that do not fit the declared parameters before configuring.
    check_overrides: bool = field(default=False, kw_only=True)
    # The decoder's name as the frontend shows it, such as "LoRa" for "lora".
    label: str = field(default="", kw_only=True)
    parameters: Tuple[Parameter, ...] = ()
    # The bandwidth in Hz for a resolved configuration, when it depends on one.
    bandwidth_rule: Optional[Callable[[Any], int]] = None

    @property
    def settings(self) -> Set[str]:
        """The keys of the decoder's configuration that its parameters set."""
        keys: Set[str] = set()
        for parameter in self.parameters:
            keys.add(parameter.setting or parameter.key)
            keys.update(parameter.aliases)
        return keys

    def describe(self) -> Dict[str, Any]:
        """What the frontend is told about the decoder, as plain JSON values.

        Raises TypeError or ValueError for a declared value that JSON cannot hold.
        """
        description: Dict[str, Any] = json.loads(
            json.dumps(
                {
                    "name": self.name,
                    "label": self.label,
                    "description": self.description,
                    "default_bandwidth": self.default_bandwidth,
                    "needs_raw_iq": self.needs_raw_iq,
                    "parameters": [parameter.describe(self.name) for parameter in self.parameters],
                },
                allow_nan=False,
            )
        )
        return description

    @property
    def needs_internal_demod(self) -> bool:
        """Check if decoder needs an internal demodulator"""
        return not self.needs_raw_iq and self.required_demodulator is not None
