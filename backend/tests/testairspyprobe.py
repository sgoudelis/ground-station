"""Gain ranges the native Airspy probe reports and applies."""

import pytest

from hardware import airspyprobe


class _Device:
    """Records the calls the probe makes on an opened Airspy."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("set_"):
            return lambda value: self.calls.append((name, value))
        raise AttributeError(name)

    def get_samplerates(self):
        return [10_000_000, 2_500_000]

    def close(self):
        pass


def test_the_lna_range_offered_stops_at_14(monkeypatch):
    monkeypatch.setattr(airspyprobe.AirspyDevice, "open", staticmethod(lambda serial: _Device()))

    reply = airspyprobe.probe_native_airspy({"type": "airspy"})

    ranges = reply["data"]["capabilities"]["gain_ranges"]["rx"]
    assert ranges["lna"] == {"min": 0, "max": 14, "step": 1}
    assert ranges["mixer"]["max"] == 15
    assert ranges["vga"]["max"] == 15


@pytest.mark.parametrize("lna, applied", [(15, 14), (14, 14), (3, 3), (-1, 0)])
def test_the_lna_gain_applied_stays_within_what_the_driver_takes(lna, applied):
    device = _Device()

    airspyprobe.apply_native_airspy_gain(
        "airspy", device, 10, False, False, {"gains": {"lna": lna, "mixer": 15, "vga": 15}}
    )

    assert ("set_lna_gain", applied) in device.calls
    assert ("set_mixer_gain", 15) in device.calls
    assert ("set_vga_gain", 15) in device.calls
