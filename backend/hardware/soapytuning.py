# Copyright (c) 2026 Efstratios Goudelis

import logging
import math
from typing import Any

# A readback further than this from the request means the device did not take the tune.
TUNE_TOLERANCE_HZ = 100e3


class TuningRecoveryError(RuntimeError):
    """The previous tuning could not be verified; streaming must stop."""


def tune_receiver(
    sdr: Any, direction: int, channel: int, frequency: float, logger: logging.Logger
) -> float:
    """Tune the channel and return the frequency the device reports.

    Several drivers neither raise nor tune when asked for a frequency they cannot reach,
    so the request is checked against the device's range and against the readback.
    """
    try:
        ranges = sdr.getFrequencyRange(direction, channel)
        highest = max((tuning_range.maximum() for tuning_range in ranges), default=None)
    except Exception as e:
        # No usable range: rely on the readback alone.
        logger.debug(f"Could not read the frequency range: {e}")
        highest = None

    # Only the upper limit is enforced: some drivers tune below the minimum they report
    # (direct sampling, for example).
    if (
        not math.isfinite(frequency)
        or frequency < 0
        or (highest is not None and frequency > highest)
    ):
        limit = "" if highest is None else f" (0 to {highest / 1e6:g} MHz)"
        raise ValueError(
            f"Frequency {frequency / 1e6:g} MHz is outside the device's tuning range{limit}"
        )

    sdr.setFrequency(direction, channel, frequency)
    actual = float(sdr.getFrequency(direction, channel))
    if not math.isfinite(actual) or abs(actual - frequency) > TUNE_TOLERANCE_HZ:
        raise ValueError(
            f"Device reports {actual / 1e6:g} MHz after a request for {frequency / 1e6:g} MHz"
        )
    return actual


def restore_tuning(
    sdr: Any,
    direction: int,
    channel: int,
    frequency: float,
    tune_error: Exception,
    logger: logging.Logger,
) -> float:
    """After a failed tune, make sure the channel is still on the frequency it had.

    Returns the verified frequency for the labels of the chunks that follow. Raises
    TuningRecoveryError when the previous tuning can be neither confirmed nor set again.
    """
    try:
        # Range checks and ignored setters may leave RX untouched. Check the active
        # channel first, including after a failed channel switch.
        try:
            unchanged = float(sdr.getFrequency(direction, channel)) == frequency
        except Exception:
            unchanged = False
        if unchanged:
            return frequency
        # A setter can clamp or even raise after changing the hardware. Keep the
        # verified readback for the resumed chunks' RF labels.
        return tune_receiver(sdr, direction, channel, frequency, logger)
    except Exception as restore_error:
        raise TuningRecoveryError(
            f"Tune failed ({tune_error}); could not restore the previous tuning: "
            f"{restore_error}"
        ) from restore_error
