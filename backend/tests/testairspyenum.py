"""What the native Airspy detection lists when a device or a library cannot be used."""

import json

import pytest

from hardware import airspyenum
from hardware.airspynative import AirspyNativeError

A1, B2, C3 = 0xA1, 0xB2, 0xC3


def _family(monkeypatch, name, serials, rates, refuses=(), unreadable=(), stuck=(), missing=False):
    """Stand in for one device class of the native wrapper.

    `refuses` serials cannot be opened, `unreadable` ones open but give no sample rates,
    `stuck` ones cannot be closed, and `missing` means the family's library is not there.
    Returns the list of what was opened and closed, in order.
    """
    calls = []

    class Device:
        def __init__(self, serial):
            self.serial = serial

        @staticmethod
        def list_serials():
            if missing:
                raise AirspyNativeError(f"lib{name} not found")
            return list(serials)

        @classmethod
        def open(cls, serial):
            if serial in refuses:
                raise AirspyNativeError(f"open {name} {serial:X} failed")
            calls.append(("open", serial))
            return cls(serial)

        def get_samplerates(self):
            if self.serial in unreadable:
                raise AirspyNativeError(f"rates of {name} {self.serial:X} failed")
            return list(rates)

        def close(self):
            calls.append(("close", self.serial))
            if self.serial in stuck:
                raise AirspyNativeError(f"close {name} {self.serial:X} failed")

    monkeypatch.setattr(
        airspyenum, "AirspyDevice" if name == "airspy" else "AirspyhfDevice", Device
    )
    return calls


def _detect():
    reply = json.loads(airspyenum.probe_available_airspy_devices())
    return reply, [(device["driver"], device["serial"][-2:]) for device in reply["data"]]


def _two_airspy_and_an_hf(monkeypatch, **airspy):
    opened = _family(monkeypatch, "airspy", [A1, B2], [10_000_000, 2_500_000], **airspy)
    _family(monkeypatch, "airspyhf", [C3], [768_000])
    return opened


def test_every_device_is_listed_when_all_can_be_read(monkeypatch):
    opened = _two_airspy_and_an_hf(monkeypatch)

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (True, None)
    assert listed == [("airspy", "A1"), ("airspy", "B2"), ("airspyhf", "C3")]
    assert reply["data"][0]["sample_rates_hz"] == [10_000_000, 2_500_000]
    assert reply["data"][2]["sample_rates_hz"] == [768_000]
    assert opened == [("open", A1), ("close", A1), ("open", B2), ("close", B2)]
    assert reply["log"] == [
        "Detected 2 native Airspy device(s)",
        "Detected 1 native Airspy HF+ device(s)",
    ]


@pytest.mark.parametrize(
    ("refuses", "listed_airspy"), [((A1,), [("airspy", "B2")]), ((B2,), [("airspy", "A1")])]
)
def test_an_airspy_that_cannot_be_opened_does_not_hide_the_others(
    monkeypatch, refuses, listed_airspy
):
    _two_airspy_and_an_hf(monkeypatch, refuses=refuses)

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (True, None)
    assert listed == listed_airspy + [("airspyhf", "C3")]
    assert reply["log"][-1] == f"Error: open airspy {refuses[0]:X} failed"


def test_an_hf_that_cannot_be_opened_does_not_hide_the_airspys(monkeypatch):
    _family(monkeypatch, "airspy", [A1, B2], [10_000_000])
    _family(monkeypatch, "airspyhf", [C3], [768_000], refuses=(C3,))

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (True, None)
    assert listed == [("airspy", "A1"), ("airspy", "B2")]


@pytest.mark.parametrize("fault", ["unreadable", "stuck"])
def test_a_device_that_fails_after_it_was_opened_is_left_out_and_closed(monkeypatch, fault):
    opened = _two_airspy_and_an_hf(monkeypatch, **{fault: (A1,)})

    reply, listed = _detect()

    assert reply["success"]
    assert listed == [("airspy", "B2"), ("airspyhf", "C3")]
    assert opened == [("open", A1), ("close", A1), ("open", B2), ("close", B2)]


def test_the_detection_fails_when_the_only_device_cannot_be_opened(monkeypatch):
    _family(monkeypatch, "airspy", [A1], [10_000_000], refuses=(A1,))
    _family(monkeypatch, "airspyhf", [], [])

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (False, "open airspy A1 failed")
    assert listed == []
    assert reply["log"][-1] == "Error: open airspy A1 failed"


def test_the_first_error_is_reported_when_nothing_can_be_listed(monkeypatch):
    _family(monkeypatch, "airspy", [A1, B2], [10_000_000], refuses=(A1, B2))
    _family(monkeypatch, "airspyhf", [C3], [768_000], refuses=(C3,))

    reply, _listed = _detect()

    assert (reply["success"], reply["error"]) == (False, "open airspy A1 failed")
    assert reply["log"][-3:] == [
        "Error: open airspy A1 failed",
        "Error: open airspy B2 failed",
        "Error: open airspyhf C3 failed",
    ]


def test_a_missing_library_does_not_hide_the_devices_of_the_other_family(monkeypatch):
    _family(monkeypatch, "airspy", [], [], missing=True)
    _family(monkeypatch, "airspyhf", [C3], [768_000])

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (True, None)
    assert listed == [("airspyhf", "C3")]
    assert reply["log"] == ["Detected 1 native Airspy HF+ device(s)", "Error: libairspy not found"]


def test_a_missing_library_is_an_error_when_no_device_is_found(monkeypatch):
    _family(monkeypatch, "airspy", [A1], [10_000_000])
    _family(monkeypatch, "airspyhf", [], [], missing=True)
    first, _listed = _detect()
    _family(monkeypatch, "airspy", [], [])

    reply, listed = _detect()

    assert first["success"]
    assert (reply["success"], reply["error"]) == (False, "libairspyhf not found")
    assert listed == []


def test_nothing_attached_is_not_an_error(monkeypatch):
    _family(monkeypatch, "airspy", [], [])
    _family(monkeypatch, "airspyhf", [], [])

    reply, listed = _detect()

    assert (reply["success"], reply["error"], listed) == (True, None, [])


def test_an_unexpected_error_still_ends_the_detection(monkeypatch):
    _two_airspy_and_an_hf(monkeypatch)
    monkeypatch.setattr(
        airspyenum.AirspyhfDevice, "list_serials", staticmethod(lambda: 1 / 0), raising=True
    )

    reply, listed = _detect()

    assert (reply["success"], reply["error"]) == (False, "division by zero")
    assert listed == [("airspy", "A1"), ("airspy", "B2")]
