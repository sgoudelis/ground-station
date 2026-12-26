"""
The scheduler stores a pass whole when the lookahead ends while the satellite is still up.

The real pass prediction and the real generator on the test database. Only the clock is set.
"""

from datetime import datetime, timedelta, timezone
from itertools import count
from unittest.mock import AsyncMock

import pytest
from skyfield.timelib import Timescale
from sqlalchemy import select

from crud import scheduledobservations
from db.models import Satellites, ScheduledObservations
from observations import conflicts, generator

pytestmark = pytest.mark.unit

# TIANQI 18 passes over the observer on 2026-10-26 from 10:18:24 to 10:35:46 UTC and peaks at
# 76 degrees.
TIANQI_18 = {
    "norad_id": 64060,
    "name": "TIANQI 18",
    "tle1": "1 64060U 25105C   26296.92363436  .00000062  00000-0  13037-3 0  9995",
    "tle2": "2 64060  44.9834 169.4577 0010269 282.1871  77.7811 13.99172842 73227",
}
ATHENS = {"lat": 38.0, "lon": 23.0}
PASS_START = datetime(2026, 10, 26, 10, 18, 24, tzinfo=timezone.utc)
PASS_END = datetime(2026, 10, 26, 10, 35, 46, tzinfo=timezone.utc)


async def _stored_passes(db_session, monkeypatch, now, lookahead_hours):
    """Run the generator at a set time on 2026-10-26 and return the observations it stored."""
    start = datetime.fromisoformat(f"2026-10-26T{now}+00:00")
    calls = count()

    class SetDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # An observation takes its id from the clock, so each call is a millisecond on.
            return start + timedelta(milliseconds=next(calls))

    for module in (generator, conflicts, scheduledobservations):
        monkeypatch.setattr(module, "datetime", SetDateTime)
    monkeypatch.setattr(Timescale, "now", lambda self: self.from_datetime(start))
    monkeypatch.setattr(
        generator,
        "fetch_satellites",
        AsyncMock(return_value={"success": True, "data": [dict(TIANQI_18)]}),
    )
    db_session.add(Satellites(norad_id=TIANQI_18["norad_id"], name=TIANQI_18["name"]))
    await db_session.commit()
    monitored = {
        "id": "monitored-tianqi",
        "satellite": {"norad_id": TIANQI_18["norad_id"], "name": TIANQI_18["name"]},
        "sessions": [{"sdr": {"id": "9ad7183f-1223-4678-bdec-9292aa35e185"}, "tasks": []}],
        "min_elevation": 20,
        "lookahead_hours": lookahead_hours,
        "task_start_elevation": 0,
    }

    await generator._generate_observations_for_satellite(db_session, monitored, ATHENS)

    db_session.expire_all()
    stored = (await db_session.execute(select(ScheduledObservations))).scalars().all()
    return [
        (
            observation.event_start.replace(tzinfo=timezone.utc),
            observation.event_end.replace(tzinfo=timezone.utc),
            observation.pass_config["peak_altitude"],
        )
        for observation in stored
    ]


def _last(stored):
    return max(stored, key=lambda observation: observation[0])


@pytest.mark.parametrize(
    "now",
    [
        # The lookahead ends at 10:28:49, after the peak of the pass.
        "04:28:49",
        # The lookahead ends at 10:22:13, before the peak, with the satellite under 20 degrees.
        "04:22:13",
    ],
)
async def test_a_pass_the_lookahead_ends_inside_is_stored_whole(db_session, monkeypatch, now):
    stored = await _stored_passes(db_session, monkeypatch, now, 6)

    start, end, peak = _last(stored)
    assert abs(start - PASS_START) <= timedelta(seconds=1)
    assert abs(end - PASS_END) <= timedelta(seconds=1)
    assert peak == pytest.approx(76.0, abs=0.5)


async def test_a_pass_that_ends_inside_the_lookahead_is_stored_as_before(db_session, monkeypatch):
    stored = await _stored_passes(db_session, monkeypatch, "04:00:00", 7)

    start, end, _ = _last(stored)
    assert abs(start - PASS_START) <= timedelta(seconds=1)
    assert abs(end - PASS_END) <= timedelta(seconds=1)
