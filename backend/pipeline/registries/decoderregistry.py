# Copyright (c) 2025 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.


import importlib
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple, Type

from demodulators.decoderspec import DecoderCapabilities, Parameter

logger = logging.getLogger("decoder-registry")
unavailable_decoder_reasons: Dict[str, str] = {}

# The directories in front of a file name, as in "(/app/backend/common/auth.py)".
_DIRECTORIES = re.compile(r"(?<![\w./-])/(?:[^\s/:'\"()]+/)+")

# The module that declares each decoder as DECODER, next to the decoder's class.
DECODER_MODULES: Dict[str, str] = {
    "adsb": "demodulators.adsbdecoder",
    "aprs": "demodulators.aprsdecoder",
    "bpsk": "demodulators.bpskdecoder",
    "fsk": "demodulators.fskdecoder",
    "gfsk": "demodulators.gfskdecoder",
    "gmsk": "demodulators.gmskdecoder",
    "sstv": "demodulators.sstvdecoder",
    "gnss": "demodulators.gnsssdrdecoder",
    "radiosonde": "demodulators.radiosondedecoder",
    "lora": "demodulators.loradecoder",
}


def load_decoders(modules: Dict[str, str]) -> Dict[str, DecoderCapabilities]:
    """Import each decoder's module and collect what it declares.

    A decoder whose module fails to import is left out, and the reason is kept for the
    UI, so a missing dependency disables that decoder instead of breaking startup. So is
    one whose declaration cannot be sent to the frontend. The log has the full error, and
    the reason names a file without its directories.
    """
    decoders = {}
    for name, module_name in modules.items():
        try:
            decoder = importlib.import_module(module_name).DECODER
            decoder.describe()
            decoders[name] = decoder
        except Exception as error:
            logger.warning("The %s decoder is unavailable: %s", name, error)
            reason = _DIRECTORIES.sub("", str(error))
            unavailable_decoder_reasons[name] = f"{type(error).__name__}: {reason}"
    return decoders


_available_decoders = load_decoders(DECODER_MODULES)


class DecoderRegistry:
    """
    Singleton registry for protocol decoders.

    This centralizes all decoder requirements and capabilities,
    making it easy to add new decoders and maintain consistency.

    Decoders convert IQ or audio samples to decoded data (images, packets, text).
    """

    _instance: Optional["DecoderRegistry"] = None
    _initialized: bool = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._decoders: Dict[str, DecoderCapabilities] = dict(_available_decoders)
        self._initialized = True

    def get_capabilities(self, decoder_name: str) -> Optional[DecoderCapabilities]:
        """Get capabilities for a decoder by name"""
        return self._decoders.get(decoder_name)

    def get_decoder_class(self, decoder_name: str) -> Optional[Type]:
        """Get decoder class by name"""
        caps = self.get_capabilities(decoder_name)
        return caps.decoder_class if caps else None

    def get_unavailable_reason(self, decoder_name: str) -> Optional[str]:
        """Return the recorded module-import error for an unavailable decoder."""
        return unavailable_decoder_reasons.get(decoder_name)

    def is_raw_iq_decoder(self, decoder_name: str) -> bool:
        """Check if decoder works on raw IQ samples"""
        caps = self.get_capabilities(decoder_name)
        return caps.needs_raw_iq if caps else False

    def needs_internal_demod(self, decoder_name: str) -> bool:
        """Check if decoder needs an internal demodulator"""
        caps = self.get_capabilities(decoder_name)
        return caps.needs_internal_demod if caps else False

    def get_required_demodulator(self, decoder_name: str) -> Optional[str]:
        """Get the required demodulator name for this decoder"""
        caps = self.get_capabilities(decoder_name)
        return caps.required_demodulator if caps else None

    def get_demodulator_mode(self, decoder_name: str) -> Optional[str]:
        """Get the required demodulator mode for this decoder"""
        caps = self.get_capabilities(decoder_name)
        return caps.demodulator_mode if caps else None

    def supports_transmitter_config(self, decoder_name: str) -> bool:
        """Check if decoder supports transmitter configuration"""
        caps = self.get_capabilities(decoder_name)
        return caps.supports_transmitter_config if caps else False

    def list_decoders(self) -> List[str]:
        """List all available decoder names"""
        return list(self._decoders.keys())

    def describe_decoders(self) -> Dict[str, List[Dict[str, Any]]]:
        """What the frontend is told: the loaded decoders, and why the others are missing."""
        return {
            "decoders": [caps.describe() for caps in self._decoders.values()],
            "unavailable": [
                {"name": name, "reason": reason}
                for name, reason in unavailable_decoder_reasons.items()
            ],
        }

    def get_raw_iq_decoder_names(self) -> set:
        """Get set of decoder names that work on raw IQ"""
        return {name for name, caps in self._decoders.items() if caps.needs_raw_iq}

    def exists(self, decoder_name: str) -> bool:
        """Check if a decoder exists in the registry"""
        return decoder_name in self._decoders

    def get_parameters(self, decoder_name: str) -> Tuple[Parameter, ...]:
        """The settings of a decoder that a user or a schedule can change."""
        caps = self.get_capabilities(decoder_name)
        return caps.parameters if caps else ()

    def parameter_settings(self) -> Set[str]:
        """Every key of a decoder's configuration that some decoder's parameters set."""
        keys: Set[str] = set()
        for caps in self._decoders.values():
            keys |= caps.settings
        return keys

    def get_restart_params(self, decoder_name: str) -> List[str]:
        """Get list of parameter names that trigger decoder restart"""
        caps = self.get_capabilities(decoder_name)
        return caps.restart_on_params if caps else []


# Singleton instance
decoder_registry = DecoderRegistry()
