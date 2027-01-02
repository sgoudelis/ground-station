"""The names a decoder's parameters are saved by, and their names in its configuration.

A parameter is saved under the decoder's name and its key, as in "fsk_baudrate". The decoder's
configuration has it under its setting, as in "baudrate".
"""

from typing import Any, Dict, Mapping, Optional

from pipeline.config.decoderconfig import DecoderConfig
from pipeline.registries.decoderregistry import decoder_registry

# What saved parameters may set on a decoder: the settings the decoders declare. No decoder
# declares packet_size. BPSK and FSK only show it in their label.
_BACKEND_OVERRIDE_KEYS = decoder_registry.parameter_settings() | {"packet_size"}
# The form has GEOSCAN's frame size as a setting of its own, while the decoder configuration
# service expects framing-specific values to be nested.
_FRAME_SIZE = "geoscan_frame_size"


def map_scheduler_decoder_parameters(
    decoder_type: Optional[str], parameters: Any
) -> Dict[str, Any]:
    """Translate parameters under the names they are saved by into decoder config overrides.

    An observation stores them like this, and the live view sends them like this.
    """
    if not isinstance(parameters, dict):
        return {}

    decoder_type = str(decoder_type or "").lower()
    # Each parameter is saved under the decoder's name and the parameter's key.
    frontend_to_backend: Dict[str, str] = {}
    for parameter in decoder_registry.get_parameters(decoder_type):
        setting = parameter.setting or parameter.key
        # The frame size is nested under the framing, below.
        if setting != "framing_params":
            frontend_to_backend[f"{decoder_type}_{parameter.key}"] = setting
        for alias in parameter.aliases:
            frontend_to_backend[f"{decoder_type}_{alias}"] = alias

    overrides = {
        backend_key: parameters[frontend_key]
        for frontend_key, backend_key in frontend_to_backend.items()
        if frontend_key in parameters
    }

    # Also accept already-normalized keys for API-created or legacy tasks.
    for key in _BACKEND_OVERRIDE_KEYS:
        if key in parameters and key not in overrides:
            overrides[key] = parameters[key]

    frame_size_key = f"{decoder_type}_{_FRAME_SIZE}"
    if parameters.get(f"{decoder_type}_framing") == "geoscan" and frame_size_key in parameters:
        overrides["framing_params"] = {"frame_size": parameters[frame_size_key]}

    return overrides


def saved_decoder_parameters(decoder_type: str, settings: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a decoder's settings under the names they are saved by, to fill in its form.

    A setting without a value is left out, unless the parameter is optional. There it means
    that the decoder chooses the value.
    """
    values = dict(settings)
    if values.get("framing") == "geoscan":
        values[_FRAME_SIZE] = (values.get("framing_params") or {}).get("frame_size")
    saved = {}
    for parameter in decoder_registry.get_parameters(decoder_type):
        nested = parameter.setting == "framing_params"
        key = parameter.key if nested else parameter.setting or parameter.key
        if key in values and (values[key] is not None or parameter.optional):
            saved[f"{decoder_type}_{parameter.key}"] = values[key]
    return saved


def suggested_decoder_parameters(decoder_type: str, config: DecoderConfig) -> Dict[str, Any]:
    """Return what a configuration suggests for the decoder's form.

    A setting without a value suggests nothing. Nor does a zero where the value has to be above
    zero, as the baud rate of an analog signal.
    """
    saved = saved_decoder_parameters(decoder_type, {**config.to_dict(), **config.settings})
    above_zero = {
        f"{decoder_type}_{parameter.key}"
        for parameter in decoder_registry.get_parameters(decoder_type)
        if parameter.above == 0
    }
    return {
        key: value
        for key, value in saved.items()
        if value is not None and not (value == 0 and key in above_zero)
    }
