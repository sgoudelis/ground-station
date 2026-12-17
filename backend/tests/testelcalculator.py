"""The task window of a pass starts and ends where the satellite crosses the task elevation."""

from datetime import datetime, timedelta, timezone

import pytest
from skyfield.api import EarthSatellite, load, wgs84

from tracking.elcalculator import calculate_elevation_crossing_time

pytestmark = pytest.mark.unit

ISS = {
    "norad_id": 25544,
    "name": "ISS (ZARYA)",
    "tle1": "1 25544U 98067A   25001.50000000  .00012345  00000-0  21914-3 0  9999",
    "tle2": "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.50000000999999",
}
HOME = {"lat": 38.0, "lon": 23.7}
STEP = timedelta(seconds=10)


def _utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _elevation(when):
    timescale = load.timescale()
    satellite = EarthSatellite(ISS["tle1"], ISS["tle2"], ISS["name"], timescale)
    observer = wgs84.latlon(HOME["lat"], HOME["lon"])
    return (satellite - observer).at(timescale.from_datetime(when)).altaz()[0].degrees


def test_a_pass_below_the_task_elevation_has_no_crossings():
    # Peaks at 8.7°, so callers fall back to the whole pass instead of stopping at the peak.
    crossings = calculate_elevation_crossing_time(
        ISS, HOME, _utc("2025-01-01T13:25:11"), _utc("2025-01-01T13:33:34"), 10
    )

    assert crossings == (None, None)


def test_the_crossings_are_the_first_samples_past_the_task_elevation():
    # Peaks at 31.5°.
    rising, setting = calculate_elevation_crossing_time(
        ISS, HOME, _utc("2025-01-01T16:39:46"), _utc("2025-01-01T16:50:16"), 10
    )

    assert _elevation(rising - STEP) < 10 <= _elevation(rising)
    assert _elevation(setting - STEP) > 10 >= _elevation(setting)
