"""What the decoder configuration is told about a transmitter."""

from typing import Any, Dict

from db.models import Transmitters


def describe_transmitter(
    record: Transmitters, center_frequency: float, bandwidth: float
) -> Dict[str, Any]:
    """The stored settings of a transmitter that a decoder can configure itself from."""
    return {
        "id": record.id,
        "description": record.description,
        "mode": record.mode,
        "baud": record.baud,
        "deviation": record.deviation,
        "framing": record.framing,
        "lora_config": record.lora_config,
        "downlink_low": record.downlink_low,
        "downlink_high": record.downlink_high,
        "center_frequency": center_frequency,
        "bandwidth": bandwidth,
        "norad_cat_id": record.norad_cat_id,
    }
