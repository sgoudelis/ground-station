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


from typing import Dict, Optional

from demodulators.decoderspec import DecoderCapabilities
from pipeline.config.decoderconfig import DecoderConfig
from pipeline.config.parameterrules import check_overrides
from pipeline.registries.decoderregistry import decoder_registry


class DecoderConfigService:
    """
    Resolves a decoder's configuration.

    Each decoder declares how in its DECODER: a hook that resolves the configuration from
    the satellite, the transmitter and the overrides, and whether its overrides are checked
    against its declared parameters first. The packet decoders share one hook, which looks
    the satellite up in the gr-satellites database (pipeline/config/packetconfig.py).

    Usage:
        config_service = DecoderConfigService()
        config = config_service.get_config(
            decoder_type='fsk',  # or 'gmsk', 'gfsk'
            satellite={'norad_id': 12345, 'name': 'MySat-1'},
            transmitter={'baud': 9600, 'deviation': 5000, 'description': 'FSK G3RUH'},
            overrides={'framing': 'ax25'}  # Optional manual overrides
        )
        # Pass config to decoder
        decoder = FSKDecoder(..., config=config, modulation_subtype="FSK")
    """

    def get_config(
        self,
        decoder_type: str,
        satellite: Optional[Dict] = None,
        transmitter: Optional[Dict] = None,
        overrides: Optional[Dict] = None,
    ) -> DecoderConfig:
        """
        Resolve decoder configuration from multiple sources.

        Args:
            decoder_type: The name of a registered decoder ('fsk', 'adsb', ...)
            satellite: Satellite dict with 'norad_id', 'name', etc.
            transmitter: Transmitter dict with 'baud', 'deviation', 'mode', 'description', etc.
            overrides: Manual parameter overrides (highest priority)
        Returns:
            DecoderConfig: Resolved configuration with all parameters determined

        Raises:
            ValueError: The decoder is unknown or cannot be loaded here, or an override it
                checks does not fit its declared parameter.
        """
        satellite = satellite or {}
        transmitter = transmitter or {}
        overrides = overrides or {}

        capabilities = decoder_registry.get_capabilities(decoder_type)
        if capabilities is None:
            reason = decoder_registry.get_unavailable_reason(decoder_type)
            if reason:
                raise ValueError(f"The {decoder_type} decoder is unavailable: {reason}")
            raise ValueError(f"Unknown decoder: {decoder_type}")
        if capabilities.check_overrides:
            check_overrides(decoder_type, capabilities.parameters, overrides)
        if capabilities.configure is not None:
            config: DecoderConfig = capabilities.configure(satellite, transmitter, overrides)
            return config
        return declared_config(capabilities, satellite, transmitter, overrides)


def declared_config(
    capabilities: DecoderCapabilities, satellite: Dict, transmitter: Dict, overrides: Dict
) -> DecoderConfig:
    """Return the configuration of a decoder without a hook: the overrides it declares.

    A setting with a field of its own goes in the field, and any other in ``settings``.
    An older key sets the setting it stands for, unless that one is given too.
    A declared setting that is not given is None, so it never fails the decoder's own rule.
    """
    declared = capabilities.settings
    given = {}
    for parameter in capabilities.parameters:
        setting = parameter.setting or parameter.key
        for key in (setting, *parameter.aliases):
            if key in overrides:
                given[setting] = overrides[key]
                break
    fields = {
        key: value for key, value in given.items() if key in DecoderConfig.__dataclass_fields__
    }
    values = {
        "baudrate": None if "baudrate" in declared else 0,
        "framing": None if "framing" in declared else capabilities.name,
        **fields,
        "config_source": "manual" if given else "smart_default",
        "settings": {key: value for key, value in given.items() if key not in fields},
        "satellite": satellite or None,
        "transmitter": transmitter or None,
    }
    return DecoderConfig(**values)


# Singleton instance for convenience
decoder_config_service = DecoderConfigService()
