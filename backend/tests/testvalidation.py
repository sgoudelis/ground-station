"""Input checks must still run when Python strips assert statements, as `python -O` does."""

import functools
import importlib.util

import pytest


@functools.cache
def _without_asserts(name):
    """Load a separate copy of module `name`, compiled the way `python -O` compiles it."""
    spec = importlib.util.find_spec(name)
    module = importlib.util.module_from_spec(spec)
    source = spec.loader.get_source(name)
    exec(compile(source, spec.origin, "exec", optimize=1), module.__dict__)
    return module


RIG = {"name": "Rig", "host": "localhost", "port": 4532, "radiotype": "IC-9700"}
ROTATOR = {
    "name": "Rotator",
    "host": "localhost",
    "port": 4533,
    "minaz": 0,
    "maxaz": 360,
    "minel": 0,
    "maxel": 90,
}
TRACKING = {
    "norad_id": 25544,
    "rotator_state": "disconnected",
    "rig_state": "disconnected",
    "rig_id": "none",
    "rotator_id": "none",
}


@pytest.mark.parametrize(
    "change, error",
    [
        ({"name": ""}, "name is required"),
        ({"host": ""}, "host is required"),
        ({"port": ""}, "port is required"),
        ({"radiotype": ""}, "radiotype is required"),
        (
            {"radio_mode": "full"},
            "radio_mode must be monitor, uplink_only, simplex, duplex, or ptt_guarded",
        ),
        (
            {"tx_control_mode": "split"},
            "tx_control_mode must be auto, vfo_switch, split_tx_cmd, or vfo_explicit",
        ),
        ({"retune_interval_ms": 99}, "retune_interval_ms must be between 100 and 60000"),
        ({"retune_interval_ms": 60001}, "retune_interval_ms must be between 100 and 60000"),
    ],
)
async def test_rig_with_invalid_field_is_refused(db_session, change, error):
    hardware = _without_asserts("crud.hardware")

    result = await hardware.add_rig(db_session, {**RIG, **change})

    assert result == {"success": False, "error": error}


@pytest.mark.parametrize("interval", [100, 60000])
async def test_rig_retune_interval_limits_are_accepted(db_session, interval):
    hardware = _without_asserts("crud.hardware")

    result = await hardware.add_rig(db_session, {**RIG, "retune_interval_ms": interval})

    assert result["success"] is True


@pytest.mark.parametrize(
    "change, error",
    [
        ({"azimuth_mode": "0_720"}, "azimuth_mode must be one of: 0_360, -180_180, 0_450"),
        ({"parkaz": 180}, "parkaz and parkel must either both be set or both be null"),
        ({"parkel": 10}, "parkaz and parkel must either both be set or both be null"),
    ],
)
async def test_rotator_with_invalid_field_is_refused(db_session, change, error):
    hardware = _without_asserts("crud.hardware")

    result = await hardware.add_rotator(db_session, {**ROTATOR, **change})

    assert result == {"success": False, "error": error}


@pytest.mark.parametrize(
    "change, error",
    [
        ({"azimuth_mode": "0_720"}, "azimuth_mode must be one of: 0_360, -180_180, 0_450"),
        ({"parkaz": 180}, "parkaz and parkel must either both be set or both be null"),
        ({"parkel": 10}, "parkaz and parkel must either both be set or both be null"),
    ],
)
async def test_rotator_edit_with_invalid_field_is_refused(db_session, change, error):
    hardware = _without_asserts("crud.hardware")
    added = await hardware.add_rotator(db_session, dict(ROTATOR))

    result = await hardware.edit_rotator(db_session, {"id": added["data"]["id"], **change})

    assert result == {"success": False, "error": error}


@pytest.mark.parametrize(
    "data, error",
    [
        ({"value": TRACKING}, "name is required when setting tracking state"),
        ({"name": "t"}, "value is required when setting tracking state"),
        (
            {"name": "t", "value": {**TRACKING, "norad_id": None}},
            "norad_id is required when creating new tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "target_type": "mission"}},
            "command is required when creating new mission tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "target_type": "body"}},
            "body_id is required when creating new body tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "rotator_state": None}},
            "rotator_state is required when creating new tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "rig_state": None}},
            "rig_state is required when creating new tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "rig_id": None}},
            "rig_id is required when creating new tracking state",
        ),
        (
            {"name": "t", "value": {**TRACKING, "rotator_id": None}},
            "rotator_id is required when creating new tracking state",
        ),
    ],
)
async def test_tracking_state_without_required_field_is_refused(db_session, data, error):
    trackingstate = _without_asserts("crud.trackingstate")

    result = await trackingstate.set_tracking_state(db_session, data)

    assert result == {"success": False, "error": error}


async def test_tracking_state_fetch_and_delete_need_a_name(db_session):
    trackingstate = _without_asserts("crud.trackingstate")

    fetched = await trackingstate.get_tracking_state(db_session, None)
    deleted = await trackingstate.delete_tracking_state(db_session, None)

    assert fetched["success"] is False
    assert fetched["error"] == "name is required when fetching tracking state"
    assert deleted == {
        "success": False,
        "deleted": False,
        "error": "name is required when deleting tracking state",
    }


@pytest.mark.parametrize("data", [{}, {"name": ""}])
async def test_satellite_group_needs_a_name(db_session, data):
    groups = _without_asserts("crud.groups")

    result = await groups.add_satellite_group(db_session, data)

    assert result == {"success": False, "data": None, "error": "Name is required."}


@pytest.mark.parametrize(
    "data, error",
    [
        ({"value": {}}, "name is required when setting map settings"),
        ({"name": "map"}, "value is required when setting map settings"),
    ],
)
async def test_map_settings_need_name_and_value(db_session, data, error):
    preferences = _without_asserts("crud.preferences")

    result = await preferences.set_map_settings(db_session, data)

    assert result == {"success": False, "data": None, "error": error}


async def test_satellites_for_group_need_a_group_id(db_session):
    satellites = _without_asserts("crud.satellites")

    result = await satellites.fetch_satellites_for_group_id(db_session, None)

    assert result == {"success": False, "error": "group_id is required"}


async def test_tle_source_delete_needs_a_list(db_session):
    tlesources = _without_asserts("crud.tlesources")

    result = await tlesources.delete_satellite_tle_sources(db_session, {"ids": []})

    assert result == {"success": False, "error": "TLE source list must be a list"}


@pytest.mark.parametrize(
    "satellites, home, error",
    [
        ([[25544, "line 1"]], {"lat": 0, "lon": 0}, "Each orbit group must contain a NORAD ID"),
        ([[25544, "line 1", "line 2"]], [0, 0], "home_location must be a dictionary"),
        (
            [[25544, "line 1", "line 2"]],
            {"lon": 0},
            "home_location must contain 'lat' and 'lon' keys",
        ),
        (
            [[25544, "line 1", "line 2"]],
            {"lat": 0},
            "home_location must contain 'lat' and 'lon' keys",
        ),
    ],
)
def test_pass_calculation_refuses_invalid_input(satellites, home, error):
    passes = _without_asserts("tracking.passes")

    result = passes.calculate_next_events(satellites, home)

    assert result["success"] is False
    assert result["error"] == error


async def _no_answer():
    return False


@pytest.mark.parametrize(
    "module, controller, error",
    [
        (
            "controllers.rig",
            "RigController",
            "Error connecting to rig: Rig did not respond to ping",
        ),
        (
            "controllers.rotator",
            "RotatorController",
            "Error connecting to rotator: Rotator did not respond to ping",
        ),
    ],
)
async def test_controller_that_does_not_answer_ping_is_not_connected(module, controller, error):
    device = getattr(_without_asserts(module), controller)(host="127.0.0.1", port=1, timeout=0.5)
    device.ping = _no_answer

    with pytest.raises(RuntimeError) as raised:
        await device.connect()

    assert str(raised.value) == error
    assert device.connected is False
