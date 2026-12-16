# Copyright (c) 2026 Efstratios Goudelis

"""Apply a Soapy receiver's gain the same way at start and on every later change."""

import logging
from typing import Any, Dict, NamedTuple

LNA_STATE = "RFGR"
# SDRplay's AGC drives only the IF stage. The LNA state stays the user's choice.
ELEMENTS_BESIDE_AGC = {"sdrplay": (LNA_STATE,)}


class GainSettings(NamedTuple):
    """The gain a user asked for. Equal settings need no change on the receiver."""

    agc: bool
    overall: float
    elements: Dict[str, float]


def read_gain_settings(config: Dict[str, Any], default_gain: float) -> GainSettings:
    """Read the gain settings, without the elements left at "not configured"."""
    gains = (config.get("sdr_settings") or {}).get("gains")
    if not isinstance(gains, dict):
        gains = {}
    return GainSettings(
        agc=bool(config.get("soapy_agc", False)),
        overall=config.get("gain", default_gain),
        elements={name: float(value) for name, value in gains.items() if value is not None},
    )


def apply_gain(
    sdr: Any,
    direction: int,
    channel: int,
    driver: str,
    settings: GainSettings,
    logger: logging.Logger,
) -> None:
    """Set AGC, overall gain and gain elements. A chosen element wins over the overall gain."""
    chosen = settings.elements
    sdr.setGainMode(direction, channel, settings.agc)
    if settings.agc:
        beside = ELEMENTS_BESIDE_AGC.get(driver.lower(), ())
        chosen = {name: value for name, value in chosen.items() if name in beside}
    else:
        elements = set(sdr.listGains(direction, channel))
        # The overall gain is spread over all elements and would replace the chosen ones.
        if not elements or not elements <= chosen.keys():
            sdr.setGain(direction, channel, settings.overall)
    for name, value in chosen.items():
        try:
            sdr.setGain(direction, channel, name, value)
        except Exception as e:
            logger.warning(f"Failed to update gain element {name}: {e}")
    logger.info(f"Gain set: AGC {settings.agc}, overall {settings.overall}, elements {chosen}")


def activate_with_gain(
    sdr: Any,
    stream: Any,
    direction: int,
    channel: int,
    driver: str,
    settings: GainSettings,
    logger: logging.Logger,
) -> Any:
    """Activate the stream and return SoapySDR's result code.

    An SDRplay receiver has fewer LNA states in some bands and does not start with one
    the band lacks. It then starts with the highest state the band has.
    """
    if driver.lower() != "sdrplay":
        return sdr.activateStream(stream)
    # The band before this one may have lowered the LNA state.
    apply_gain(sdr, direction, channel, driver, settings, logger)
    code = sdr.activateStream(stream)
    if code == 0:
        return code
    wanted = int(sdr.getGain(direction, channel, LNA_STATE))
    for state in range(wanted - 1, -1, -1):
        sdr.setGain(direction, channel, LNA_STATE, state)
        if sdr.activateStream(stream) == 0:
            logger.warning(f"This band has no LNA state {wanted}, using {state}")
            return 0
    return code
