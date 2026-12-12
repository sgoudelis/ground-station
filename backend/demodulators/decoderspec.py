"""What a decoder declares about itself, for the decoder registry."""

from dataclasses import dataclass
from typing import List, Optional, Type


@dataclass
class DecoderCapabilities:
    """Capabilities and requirements for a decoder"""

    name: str
    decoder_class: Type
    needs_raw_iq: bool  # True = subscribes directly to IQ broadcaster, False = needs audio
    required_demodulator: Optional[str]  # Name of demodulator needed (None if needs_raw_iq=True)
    demodulator_mode: Optional[str]  # Specific mode for demodulator (e.g., "cw" for Morse)
    default_bandwidth: int  # Default bandwidth in Hz
    supports_transmitter_config: bool  # True = can use locked transmitter settings
    restart_on_params: List[
        str
    ]  # List of DecoderConfig parameter names that trigger decoder restart
    description: str

    @property
    def needs_internal_demod(self) -> bool:
        """Check if decoder needs an internal demodulator"""
        return not self.needs_raw_iq and self.required_demodulator is not None
