"""The configuration of the packet decoders: FSK, GMSK, GFSK, BPSK and APRS."""

import logging
from functools import cache
from typing import Dict, Optional, Tuple

from constants import FramingType
from constants.framing import BPSK_DECODER_FRAMINGS, FSK_DECODER_FRAMINGS
from demodulators.decoderspec import default_fsk_deviation
from pipeline.config.decoderconfig import DecoderConfig
from satconfig.config import SatelliteConfigService

# The Bell 202 audio carrier in Hz inside the FM signal of an APRS packet.
BELL_202_CARRIER = 1700


@cache
def satellite_configs() -> SatelliteConfigService:
    """The gr-satellites parameters of each satellite, shared by the packet decoders.

    Read on first use, so that a process that imports a decoder does not read the catalogue.
    """
    return SatelliteConfigService()


class PacketConfig:
    """
    Resolves a packet decoder's configuration.

    Resolution priority (highest to lowest):
    1. Manual overrides (passed via overrides parameter)
    2. Explicit settings on the selected transmitter record
    3. Satellite-specific configuration (gr-satellites database via SatelliteConfigService)
    4. Transmitter metadata detection (SatNOGS DB description/mode fields)
    5. Smart defaults (based on decoder type and baudrate)
    6. Fallback defaults (conservative values that work for most cases)
    """

    def __init__(self, decoder_type: str):
        self.decoder_type = decoder_type
        self.logger = logging.getLogger("decoderconfigservice")

    def __call__(self, satellite: Dict, transmitter: Dict, overrides: Dict) -> DecoderConfig:
        config = self._resolve(satellite, transmitter, overrides)
        if self.decoder_type == "bpsk" and config.framing not in BPSK_DECODER_FRAMINGS:
            # The satellite or a saved task names a framing this decoder does not have.
            self.logger.info(f"BPSK has no {config.framing} framing, using AX.25")
            config.framing = FramingType.AX25
            config.framing_params = {}
        return config

    def _resolve(self, satellite: Dict, transmitter: Dict, overrides: Dict) -> DecoderConfig:
        decoder_type = self.decoder_type
        norad_id = satellite.get("norad_id")
        baudrate = self._resolve_baudrate(transmitter, overrides)
        # APRS is a dedicated Bell 202 decoder. Missing or malformed SatNOGS
        # baud metadata must not inherit the generic 9600-baud fallback.
        if decoder_type == "aprs" and "baudrate" not in overrides:
            try:
                baudrate = int(transmitter.get("baud") or 1200)
            except (TypeError, ValueError):
                baudrate = 1200
            if baudrate <= 0:
                baudrate = 1200
        downlink_freq = transmitter.get("downlink_low")

        # Try satellite-specific configuration first (highest priority after overrides)
        if norad_id and not overrides:
            try:
                sat_params = satellite_configs().get_decoder_parameters(
                    norad_id=norad_id,
                    baudrate=baudrate,
                    frequency=downlink_freq,
                )
                self.logger.info(
                    f"Loaded satellite config for NORAD {norad_id}: {sat_params['source']}"
                )
                return self._build_config_from_satellite(
                    decoder_type, sat_params, satellite, transmitter, baudrate
                )
            except Exception as e:
                self.logger.warning(f"Failed to load satellite config for NORAD {norad_id}: {e}")
                self.logger.info("Falling back to metadata detection")

        # Detect from transmitter metadata (second priority)
        detected_config = self._detect_from_metadata(decoder_type, transmitter, baudrate)

        # Apply manual overrides (highest priority)
        if overrides:
            detected_config = detected_config.apply_overrides(overrides)

        if decoder_type == "aprs":
            # A dedicated APRS decoder never enables the G3RUH descrambler,
            # even if generic satellite metadata calls the framing AX.25.
            detected_config.framing = FramingType.APRS

        # Populate satellite and transmitter metadata as complete dicts
        detected_config.satellite = satellite if satellite else None
        detected_config.transmitter = transmitter if transmitter else None

        self.logger.debug(f"Resolved {decoder_type.upper()} config: {detected_config.to_dict()}")
        return detected_config

    def _resolve_baudrate(self, transmitter: Dict, overrides: Dict) -> int:
        """Extract baudrate from transmitter or overrides"""
        if "baudrate" in overrides:
            baudrate = overrides["baudrate"]
            if isinstance(baudrate, int):
                return baudrate
            try:
                return int(baudrate)
            except (ValueError, TypeError):
                self.logger.warning(f"Invalid baudrate in overrides: {baudrate}, using default")
                return self._get_default_baudrate(transmitter.get("mode", ""))

        baud = transmitter.get("baud")
        if baud is not None:
            # Handle invalid baud values (like "-", empty string, etc.)
            if isinstance(baud, int):
                return baud
            try:
                return int(baud)
            except (ValueError, TypeError):
                self.logger.warning(f"Invalid baud value in transmitter: '{baud}', using default")
                return self._get_default_baudrate(transmitter.get("mode", ""))

        return self._get_default_baudrate(transmitter.get("mode", ""))

    def _get_default_baudrate(self, mode: Optional[str]) -> int:
        """Get default baudrate based on mode"""
        # An imported transmitter can have an explicit null mode.
        mode_upper = (mode or "").upper()

        # Weather satellite modes (baudrate not typically used)
        if any(m in mode_upper for m in ["APT", "LRPT", "HRPT", "HRIT", "LRIT", "GGAK", "GMDSS"]):
            return 0  # Weather modes don't use traditional baudrate

        # Digital packet modes
        if "AFSK" in mode_upper:
            return 1200  # APRS default
        elif "GNSS" in mode_upper:
            return 0  # GNSS-SDR path does not use baudrate
        elif "BPSK" in mode_upper or "GMSK" in mode_upper or "GFSK" in mode_upper:
            return 9600  # Common for digital modes

        return 9600  # Generic fallback

    def _build_config_from_satellite(
        self, decoder_type: str, sat_params: Dict, satellite: Dict, transmitter: Dict, baudrate: int
    ) -> DecoderConfig:
        """Build configuration from satellite-specific parameters"""
        framing, deviation, config_source = self._catalogue_or_metadata(
            decoder_type, sat_params, transmitter, baudrate
        )

        # A saved transmitter definition is more specific than satellite-wide
        # metadata, which may describe a different downlink on the same craft.
        stored_framing = str(transmitter.get("framing") or "").strip().lower()
        if decoder_type in {"fsk", "gmsk", "gfsk"} and stored_framing in FSK_DECODER_FRAMINGS:
            framing = stored_framing
            config_source = "transmitter_metadata"
        if (
            decoder_type in {"fsk", "gmsk", "gfsk", "aprs"}
            and transmitter.get("deviation") is not None
        ):
            deviation = self._detect_deviation(decoder_type, transmitter, baudrate)
            config_source = "transmitter_metadata"

        if decoder_type == "aprs":
            framing = FramingType.APRS

        config = DecoderConfig(
            baudrate=baudrate,
            framing=framing,
            config_source=config_source,
            deviation=deviation,
            differential=sat_params.get("differential", False),
        )

        # Framing-specific parameters
        config.framing_params = {}
        if framing == FramingType.GEOSCAN:
            # Prefer explicit YAML frame size if present; default to 66 otherwise
            frame_size = sat_params.get("frame_size")
            if frame_size is None:
                frame_size = 66
            config.framing_params["frame_size"] = frame_size

        # Add decoder-specific parameters
        if decoder_type == "aprs":
            config.af_carrier = int(
                transmitter.get("af_carrier") or sat_params.get("af_carrier") or BELL_202_CARRIER
            )

        # Populate satellite and transmitter metadata as complete dicts
        config.satellite = satellite if satellite else None
        config.transmitter = transmitter if transmitter else None

        return config

    def _catalogue_or_metadata(
        self, decoder_type: str, sat_params: Dict, transmitter: Dict, baudrate: int
    ) -> Tuple[str, Optional[float], str]:
        """The framing, deviation and source from gr-satellites, or from the transmitter."""
        # If source is NOT satellite_config, satellite was not found in gr-satellites
        # In that case, detect framing from transmitter metadata instead of using default
        if sat_params.get("source") != "satellite_config":
            mode = transmitter.get("mode") or ""
            description = transmitter.get("description") or ""
            framing = self._detect_framing(mode, description)
            # Detect deviation from transmitter metadata
            deviation = self._detect_deviation(decoder_type, transmitter, baudrate)
            self.logger.info(
                f"Satellite not in gr-satellites: using transmitter metadata "
                f"(framing='{framing}', deviation={deviation})"
            )
            # Use transmitter_metadata as source since we're detecting from transmitter
            source = "transmitter_metadata" if (mode or description) else "smart_default"
            return framing, deviation, source
        # Use framing and deviation from gr-satellites database
        framing = (
            FramingType.APRS
            if decoder_type == "aprs"
            else sat_params.get("framing", FramingType.AX25)
        )
        return framing, sat_params.get("deviation"), "satellite_config"

    def _detect_from_metadata(
        self, decoder_type: str, transmitter: Dict, baudrate: int
    ) -> DecoderConfig:
        """Detect configuration from transmitter metadata (mode, description fields)"""
        mode = str(transmitter.get("mode") or "").upper()
        description = str(transmitter.get("description") or "").upper()

        # Detect framing protocol
        framing = (
            FramingType.APRS if decoder_type == "aprs" else self._detect_framing(mode, description)
        )
        stored_framing = str(transmitter.get("framing") or "").strip().lower()
        if decoder_type in {"fsk", "gmsk", "gfsk"} and stored_framing in FSK_DECODER_FRAMINGS:
            framing = stored_framing

        # Detect deviation (FSK modes)
        deviation = self._detect_deviation(decoder_type, transmitter, baudrate)

        # Detect differential mode (BPSK)
        differential = "DBPSK" in mode or "DBPSK" in description

        config = DecoderConfig(
            baudrate=baudrate,
            framing=framing,
            config_source=(
                "transmitter_metadata"
                if (
                    mode
                    or description
                    or stored_framing
                    or transmitter.get("deviation") is not None
                )
                else "smart_default"
            ),
            deviation=deviation,
            differential=differential,
        )

        # Default framing params for certain framings when detected from metadata
        config.framing_params = {}
        if framing == FramingType.GEOSCAN:
            # Default GEOSCAN frame size if unknown
            config.framing_params["frame_size"] = 66

        # Add decoder-specific parameters
        if decoder_type == "aprs":
            config.af_carrier = BELL_202_CARRIER

        return config

    def _detect_framing(self, mode: str, description: str) -> str:
        """
        Detect framing protocol from mode and description fields.

        Priority: Description field first (more detailed), then mode field.
        """
        # Convert to uppercase for case-insensitive matching
        mode_upper = mode.upper()
        description_upper = description.upper()

        # Check description first (more reliable)
        if "GEOSCAN" in description_upper:
            return str(FramingType.GEOSCAN)
        elif "USP" in description_upper:
            return str(FramingType.USP)
        elif "DOKA" in description_upper or "CCSDS" in description_upper:
            return str(FramingType.DOKA)
        elif "G3RUH" in description_upper:
            return str(FramingType.AX25)
        elif "AX.25" in description_upper or "AX25" in description_upper:
            return str(FramingType.AX25)

        # Check mode field
        if "GEOSCAN" in mode_upper:
            return str(FramingType.GEOSCAN)
        elif "USP" in mode_upper:
            return str(FramingType.USP)
        elif "DOKA" in mode_upper:
            return str(FramingType.DOKA)
        elif "AX.25" in mode_upper or "AX25" in mode_upper:
            return str(FramingType.AX25)

        # Default to AX.25 (most common for amateur satellites)
        return str(FramingType.AX25)

    def _detect_deviation(
        self, decoder_type: str, transmitter: Dict, baudrate: int
    ) -> Optional[float]:
        """Detect frequency deviation for FSK modes"""
        # Explicit deviation in transmitter dict (highest priority)
        if "deviation" in transmitter:
            deviation = transmitter["deviation"]
            if deviation is not None:
                return float(deviation)
            return None

        # Smart defaults based on decoder type and baudrate
        if decoder_type == "aprs":
            return 500
        elif decoder_type in ["fsk", "gmsk", "gfsk"]:
            # Keep configuration, receiver tones, and channel bandwidth on the same Auto value.
            return default_fsk_deviation(baudrate)

        return None  # BPSK doesn't use deviation
