"""What a decoder declares about itself, for the decoder registry."""

from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Set, Tuple, Type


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


def packet_bandwidth(config: Any) -> int:
    """Return the channel width in Hz of a packet signal, from its decoder's configuration.

    Three times the baud rate, or the deviation on both sides plus the baud rate when that
    is wider. The continuous-observation preset in the scheduler uses the same rule.
    """
    baudrate = config.baudrate or 0
    return int(max(3 * baudrate, 2 * abs(config.deviation or 0) + baudrate))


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

    @property
    def needs_internal_demod(self) -> bool:
        """Check if decoder needs an internal demodulator"""
        return not self.needs_raw_iq and self.required_demodulator is not None
