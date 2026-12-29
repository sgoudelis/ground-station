# Copyright (c) 2026 Efstratios Goudelis
# SPDX-License-Identifier: GPL-3.0-or-later

import copy
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from alembic import command
from common import auth
from common.continuous import (
    PARAMETER_ADAPTERS,
    PARAMETERS,
    Definition,
    UpdateDefinition,
    VersionedIdentity,
    normalize_stored_vfo,
)
from crud import continuous
from crud.hardware import delete_sdrs
from db import migrations
from db.models import ContinuousObservations, SDRs, SDRType
from handlers.entities import continuous as handlers
from handlers.routing.dispatcher import dispatch_request
from handlers.routing.registry import HandlerRegistry

pytestmark = pytest.mark.unit


@pytest.fixture
async def receiver(db_session):
    receiver = SDRs(
        id=uuid4(),
        name="VHF receiver",
        type=SDRType.RTLSDRUSBV3,
        frequency_min=24,
        frequency_max=1766,
    )
    db_session.add(receiver)
    await db_session.commit()
    return receiver


@pytest.fixture
async def payload(receiver):
    return {
        "id": str(uuid4()),
        "name": " VHF monitoring ",
        "auto_start": True,
        "sdr": {
            "id": str(receiver.id),
            "name": "Untrusted display name",
            "center_frequency": 146300000,
            "auto_center_frequency": True,
            "sample_rate": 2000000,
            "gain": 0,
            "antenna_port": "RX",
            "sdr_settings": {},
        },
        "vfos": [
            {
                "id": str(uuid4()),
                "frequency": 145800000,
                "bandwidth": 12500,
                "modulation": "fm",
                "decoder": "none",
                "decoder_parameters": {},
            }
        ],
    }


def editable(saved):
    return {key: value for key, value in saved.items() if key not in ("created_at", "updated_at")}


@pytest.mark.asyncio
async def test_durable_round_trip_and_server_metadata(db_session, db_engine, payload, receiver):
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    assert saved["name"] == "VHF monitoring"
    assert saved["config_version"] == 1
    assert saved["sdr"]["name"] == receiver.name
    assert datetime.fromisoformat(saved["updated_at"]).tzinfo is not None
    assert await continuous.list_definitions(db_session) == [saved]
    # A fresh session exercises serialization from storage, not the ORM identity map.
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as other:
        assert await continuous.list_definitions(other, saved["id"]) == saved
        change = {
            **editable(saved),
            "name": "Updated",
            "auto_start": False,
            "expected_updated_at": saved["updated_at"],
        }
        updated = await continuous.update_definition(other, UpdateDefinition.model_validate(change))
    assert updated["created_at"] == saved["created_at"]
    assert updated["updated_at"] > saved["updated_at"]
    assert updated["name"] == "Updated"
    assert updated["auto_start"] is False
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as other:
        await continuous.delete_definition(
            other, VersionedIdentity(id=saved["id"], expected_updated_at=updated["updated_at"])
        )
        assert await continuous.list_definitions(other) == []
        with pytest.raises(continuous.DefinitionError, match="not found"):
            await continuous.list_definitions(other, saved["id"])


@pytest.mark.asyncio
async def test_retries_are_idempotent_but_never_overwrite(db_session, payload):
    definition = Definition.model_validate(payload)
    saved = await continuous.create_definition(db_session, definition)
    assert await continuous.create_definition(db_session, definition) == saved
    definition.name = "A different definition"
    with pytest.raises(continuous.DefinitionError) as failure:
        await continuous.create_definition(db_session, definition)
    assert failure.value.code == "conflict"
    assert (await continuous.list_definitions(db_session))[0] == saved


@pytest.mark.asyncio
async def test_two_editors_cannot_overwrite_or_delete_newer_changes(db_session, db_engine, payload):
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    request = {
        **editable(saved),
        "name": "First editor",
        "expected_updated_at": saved["updated_at"],
    }
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as first:
        updated = await continuous.update_definition(
            first, UpdateDefinition.model_validate(request)
        )
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as stale:
        with pytest.raises(continuous.DefinitionError) as failure:
            await continuous.update_definition(
                stale, UpdateDefinition.model_validate({**request, "name": "Stale editor"})
            )
        assert failure.value.code == "conflict"
        with pytest.raises(continuous.DefinitionError):
            await continuous.delete_definition(
                stale, VersionedIdentity(id=saved["id"], expected_updated_at=saved["updated_at"])
            )
        assert await continuous.list_definitions(stale, saved["id"]) == updated


@pytest.mark.parametrize(
    "path,value",
    [
        (("id",), "invalid"),
        (("name",), " "),
        (("name",), "x" * 201),
        (("config_version",), True),
        (("auto_start",), 1),
        (("unexpected",), True),
        (("created_at",), "2000-01-01"),
        (("sdr", "sample_rate"), True),
        (("sdr", "sample_rate"), float("inf")),
        (("sdr", "gain"), float("nan")),
        (("sdr", "id"), "unknown"),
        (("sdr", "center_frequency"), 145800000.5),
        (("sdr", "sample_rate"), "2000000"),
        (("sdr", "sdr_settings"), {"worker_override": "bad"}),
        (("vfos",), []),
        (("vfos", 0, "bandwidth"), -1),
        (("vfos", 0, "decoder"), "arbitrary"),
        (("vfos", 0, "transmitter_id"), "tx"),
        (("vfos", 0, "decoder_parameters"), {"unsafe": True}),
    ],
)
def test_invalid_definitions(payload, path, value):
    invalid = copy.deepcopy(payload)
    target = invalid
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        Definition.model_validate(invalid)


def test_unique_and_bounded_vfos(payload):
    invalid = copy.deepcopy(payload)
    invalid["vfos"] *= 2
    with pytest.raises(ValidationError, match="unique"):
        Definition.model_validate(invalid)
    invalid["vfos"] = [{**invalid["vfos"][0], "id": str(uuid4())} for _ in range(11)]
    with pytest.raises(ValidationError):
        Definition.model_validate(invalid)


@pytest.mark.parametrize(
    "decoder,params",
    [
        ("none", {}),
        ("sstv", {"sstv_mode": "auto"}),
        (
            "fsk",
            {
                "fsk_baudrate": 1234,
                "fsk_deviation": 563.5,
                "fsk_framing": "geoscan",
                "fsk_geoscan_frame_size": 66,
            },
        ),
        (
            "gfsk",
            {
                "gfsk_baudrate": 9600,
                "gfsk_deviation": None,
                "gfsk_framing": "ax25",
                "gfsk_geoscan_frame_size": 66,
            },
        ),
        (
            "gmsk",
            {
                "gmsk_baudrate": 9600,
                "gmsk_deviation": None,
                "gmsk_framing": "usp",
                "gmsk_geoscan_frame_size": 74,
            },
        ),
        ("bpsk", {"bpsk_baudrate": 1200, "bpsk_framing": "ax25", "bpsk_differential": False}),
        ("aprs", {"aprs_baudrate": 1200, "aprs_af_carrier": 1700, "aprs_deviation": 500}),
        (
            "radiosonde",
            {
                "radiosonde_type": "auto",
                "radiosonde_sample_rate": 48000,
                "radiosonde_save_interval": 5,
            },
        ),
        ("adsb", {"adsb_save_interval": 0, "adsb_capture_messages": False}),
        (
            "gnss",
            {
                "gnss_sample_rate": 4000000,
                "gnss_total_channels": 24,
                "gnss_output_rate_ms": 500,
                "gnss_doppler_max": 6000,
                **{
                    f"gnss_enable_{name}": name == "gps"
                    for name in ("gps", "galileo", "glonass", "beidou", "qzss")
                },
            },
        ),
        (
            "lora",
            {
                "lora_sf": 7,
                "lora_bw": 125000,
                "lora_cr": 1,
                "lora_sync_word": [18],
                "lora_preamble_len": 8,
                "lora_ldro_mode": 2,
                "lora_implicit_header": False,
                "lora_payload_length": 255,
                "lora_has_crc": True,
                "lora_invert_iq": False,
            },
        ),
    ],
)
def test_all_editor_decoder_profiles(payload, decoder, params, needs_decoder):
    needs_decoder(decoder)
    payload["vfos"][0].update(decoder=decoder, decoder_parameters=params)
    vfo = Definition.model_validate(payload).vfos[0]
    assert vfo.decoder_parameters == params
    assert vfo.modulation == ("fm" if decoder == "none" else "none")


INFINITE = float("inf")
WHOLE = ([-1, 0, 7], ["7", 7.5, True])
FLAG = ([True, False], [1, "true"])
BAUD = ([1, 10_000_000], [0, 10_000_001, 1200.5, True])
LARGE = ([1, 1_000_000_000_000], [0, 1_000_000_000_001])
RATE = ([0.1, 1_000_000_000], [0, 1_000_000_001, INFINITE, None])
FRAMING = (["ax25", "ax25_plain", "usp", "geoscan", "doka", "ax100_asm", "ax100_rs"], ["aprs"])
FRAME_SIZE = ([66, 74], [70])
INTERVAL = ([0, 3600], [-1, 3601])
PACKET = {
    "baudrate": BAUD,
    "framing": FRAMING,
    "deviation": ([None, -2400.0], [INFINITE, float("nan"), "2400"]),
    "geoscan_frame_size": FRAME_SIZE,
}
# For each parameter of each decoder: values it takes, then values it refuses.
RULES = {
    "none": {},
    "fsk": PACKET,
    "gfsk": PACKET,
    "gmsk": PACKET,
    "bpsk": {
        "baudrate": BAUD,
        "framing": (["ax25", "ax25_plain", "doka"], ["usp", "geoscan", "ax100_asm", "ax100_rs"]),
        "differential": FLAG,
    },
    "aprs": {"baudrate": BAUD, "af_carrier": RATE, "deviation": RATE},
    "sstv": {
        "mode": (
            [
                "auto",
                "robot36",
                "martin_m1",
                "martin_m2",
                "scottie_s1",
                "scottie_s2",
                "scottie_dx",
                "wraase_sc2_180",
            ],
            ["pd120"],
        )
    },
    "radiosonde": {
        "type": (["auto", "rs41", "dfm", "m10m20"], ["rs92"]),
        "sample_rate": ([48000, 96000], [44100]),
        "save_interval": INTERVAL,
    },
    "adsb": {"save_interval": INTERVAL, "capture_messages": FLAG},
    "gnss": {
        "sample_rate": LARGE,
        "total_channels": ([1, 128], [0, 129]),
        "output_rate_ms": ([1, 60000], [0, 60001]),
        "doppler_max": ([1, 100000], [0, 100001]),
        **{f"enable_{system}": FLAG for system in ("gps", "galileo", "glonass", "beidou", "qzss")},
    },
    "lora": {
        **{key: WHOLE for key in ("sf", "bw", "cr", "ldro_mode", "payload_length")},
        "preamble_len": ([5, 65535], [4, 65536]),
        **{key: FLAG for key in ("implicit_header", "has_crc", "invert_iq")},
        "sync_word": ([[], [18], [0, 4095]], [[4096], [-1], [1, 2, 3], 18]),
    },
}


@pytest.mark.parametrize(
    "decoder, key", [(decoder, key) for decoder, rules in RULES.items() for key in rules]
)
def test_each_decoder_parameter_keeps_its_limits(decoder, key, needs_decoder):
    needs_decoder(decoder)
    adapter = PARAMETER_ADAPTERS[decoder][f"{decoder}_{key}"]
    accepted, refused = RULES[decoder][key]

    for value in accepted:
        adapter.validate_python(value, strict=True)
    for value in refused:
        with pytest.raises(ValidationError):
            adapter.validate_python(value, strict=True)


def test_every_decoder_parameter_has_its_limits_checked():
    assert {decoder: set(rules) for decoder, rules in PARAMETERS.items()} == {
        decoder: set(RULES[decoder]) for decoder in PARAMETERS
    }


def test_apt_is_not_a_decoder(payload):
    # No decoder stands behind the name, so a definition with it could never start.
    payload["vfos"][0].update(decoder="apt", decoder_parameters={})
    with pytest.raises(ValidationError, match="decoder"):
        Definition.model_validate(payload)


def test_the_geoscan_image_decoder_is_refused(payload):
    # The decoder is gone, so a definition with it could never start.
    payload["vfos"][0].update(decoder="geoscanimage", decoder_parameters={})
    with pytest.raises(ValidationError, match="Unsupported decoder: geoscanimage"):
        Definition.model_validate(payload)


async def test_a_saved_definition_that_names_apt_is_listed_and_can_be_changed(db_session, payload):
    await continuous.create_definition(db_session, Definition.model_validate(payload))
    row = await db_session.get(ContinuousObservations, payload["id"])
    # As a version that still offered APT saved it.
    row.vfos = [{**vfo, "decoder": "apt", "modulation": "none"} for vfo in row.vfos]
    await db_session.commit()

    listed = await continuous.list_definitions(db_session, payload["id"])
    fields = {key: listed[key] for key in Definition.model_fields}
    assert fields["vfos"][0]["decoder"] == "apt"
    # A start validates the definition first.
    with pytest.raises(ValidationError, match="decoder"):
        Definition.model_validate(fields)

    fields["vfos"] = [{**fields["vfos"][0], "decoder": "none", "modulation": "fm"}]
    changed = await continuous.update_definition(
        db_session,
        UpdateDefinition.model_validate({**fields, "expected_updated_at": listed["updated_at"]}),
    )
    assert changed["vfos"][0]["decoder"] == "none"


@pytest.mark.parametrize(
    "params",
    [
        {"lora_sf": 99},
        {"lora_sync_word": [9999]},
        {"lora_sf": True},
        {"lora_has_crc": 1},
        {"lora_implicit_header": True, "lora_has_crc": True, "lora_payload_length": 1},
    ],
)
def test_invalid_lora_parameters(payload, params):
    payload["vfos"][0].update(decoder="lora", decoder_parameters=params)
    with pytest.raises(ValidationError):
        Definition.model_validate(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["unknown", "playback", "tuning", "channel_edge", "flat_filter", "uhd_filter"]
)
async def test_receiver_and_full_channel_validation(db_session, payload, receiver, case):
    if case == "unknown":
        payload["sdr"]["id"] = str(uuid4())
    elif case == "playback":
        receiver.type = SDRType.SIGMFPLAYBACK
    elif case == "tuning":
        payload["sdr"]["center_frequency"] = 1
    elif case == "channel_edge":
        payload["vfos"][0]["frequency"] = 147300000
    elif case == "flat_filter":
        payload["sdr"]["sdr_settings"] = {"bandwidth": 500000}
    else:
        receiver.type = SDRType.UHD
        payload["sdr"]["sdr_settings"] = {"bandwidth": 2000000, "uhd": {"bandwidth": 500000}}
    await db_session.commit()
    with pytest.raises(continuous.DefinitionError):
        await continuous.create_definition(db_session, Definition.model_validate(payload))
    assert await continuous.list_definitions(db_session) == []


@pytest.mark.asyncio
async def test_inactive_uhd_settings_do_not_change_flat_driver_bandwidth(db_session, payload):
    payload["sdr"]["sdr_settings"] = {"bandwidth": 2000000, "uhd": {"bandwidth": 100}}
    await continuous.create_definition(db_session, Definition.model_validate(payload))


@pytest.mark.asyncio
async def test_referenced_receiver_cannot_be_deleted(db_session, payload, receiver):
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    result = await delete_sdrs(db_session, [str(receiver.id)])
    assert result["success"] is False
    assert "continuous observation" in result["error"]
    assert await db_session.get(SDRs, receiver.id) is not None
    await continuous.delete_definition(
        db_session, VersionedIdentity(id=saved["id"], expected_updated_at=saved["updated_at"])
    )
    assert (await delete_sdrs(db_session, [str(receiver.id)]))["success"] is True


@pytest.mark.asyncio
async def test_api_authentication_validation_and_notifications(db_session, payload, monkeypatch):
    @asynccontextmanager
    async def session_factory():
        yield db_session

    monkeypatch.setattr(handlers, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(auth, "is_setup_required", AsyncMock(return_value=False))
    registry = HandlerRegistry()
    handlers.register_handlers(registry)
    sio = MagicMock(emit=AsyncMock())
    args = (sio, "continuous-observations.create", payload, MagicMock(), "sid", registry)
    denied = await dispatch_request(*args)
    assert denied["success"] is False
    assert await continuous.list_definitions(db_session) == []
    allowed = await dispatch_request(*args, auth_context={"role": "operator"})
    assert allowed["success"] is True
    sio.emit.assert_awaited_once_with("continuous-observations-changed", {"id": payload["id"]})
    assert allowed["data"]["name"] == "VHF monitoring"
    monkeypatch.setattr(auth, "is_setup_required", AsyncMock(return_value=True))
    denied = await dispatch_request(*args, auth_context={"role": "operator"})
    assert denied["success"] is False


@pytest.mark.asyncio
async def test_invalid_api_payloads_never_open_storage(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(handlers, "AsyncSessionLocal", factory)
    for handler, payload in (
        (handlers.create_definition, {}),
        (handlers.get_definition, {"id": "bad"}),
        (handlers.update_definition, {}),
        (handlers.list_definitions, {"extra": 1}),
        (handlers.delete_definition, {"id": str(uuid4()), "expected_updated_at": "2026-01-01"}),
    ):
        reply = await handler(None, payload, MagicMock(), "sid")
        assert reply["success"] is False
        assert reply["code"] == "validation"
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_broadcast_failure_does_not_report_committed_write_as_failed(
    db_session, payload, monkeypatch
):
    @asynccontextmanager
    async def session_factory():
        yield db_session

    monkeypatch.setattr(handlers, "AsyncSessionLocal", session_factory)
    sio = MagicMock(emit=AsyncMock(side_effect=RuntimeError("broadcast failed")))
    reply = await handlers.create_definition(sio, payload, MagicMock(), "sid")
    assert reply["success"] is True
    assert await db_session.get(ContinuousObservations, payload["id"]) is not None


@pytest.mark.asyncio
async def test_storage_errors_are_hidden(monkeypatch):
    factory = MagicMock(side_effect=RuntimeError("private database details"))
    monkeypatch.setattr(handlers, "AsyncSessionLocal", factory)
    logger = MagicMock()
    reply = await handlers.list_definitions(None, {}, logger, "sid")
    assert reply == {
        "success": False,
        "data": None,
        "error": "Unable to access continuous observations.",
        "code": "storage",
    }
    logger.exception.assert_called_once()


def test_migration_round_trip_preserves_existing_tables(monkeypatch, tmp_path):
    path = tmp_path / "continuous.db"
    monkeypatch.setenv("GS_DB", str(path))
    config = migrations.get_alembic_config()
    command.upgrade(config, "f6a8b1c3d5e7")
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO sdrs (id, name, added, updated) VALUES (?, 'Existing radio', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (uuid4().hex,),
        )
    command.upgrade(config, "a7c9e1b3d5f8")
    with sqlite3.connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(continuous_observations)")
        }
        assert {"id", "sdr_config", "vfos", "config_version", "updated_at"} <= columns
        assert "status" not in columns
        assert (
            connection.execute("PRAGMA foreign_key_list(continuous_observations)").fetchone()[2]
            == "sdrs"
        )
    command.downgrade(config, "f6a8b1c3d5e7")
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT name FROM sdrs").fetchone() == ("Existing radio",)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name='continuous_observations'"
            ).fetchone()
            is None
        )


@pytest.mark.asyncio
async def test_equivalent_timezone_version_is_normalized(db_session, payload):
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    equivalent = datetime.fromisoformat(saved["updated_at"]).astimezone(
        timezone(timedelta(hours=2))
    )
    updated = await continuous.update_definition(
        db_session,
        UpdateDefinition.model_validate(
            {
                **editable(saved),
                "name": "Offset timestamp",
                "expected_updated_at": equivalent.isoformat(),
            }
        ),
    )
    assert updated["name"] == "Offset timestamp"


@pytest.mark.asyncio
@pytest.mark.parametrize("modulation", ["none", "fm", "am", "usb", "lsb", "cw"])
async def test_exclusive_audio_or_idle_mode_round_trip(db_session, payload, modulation):
    payload["vfos"][0]["modulation"] = modulation
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    assert saved["vfos"][0]["modulation"] == modulation
    assert saved["vfos"][0]["decoder"] == "none"


@pytest.mark.asyncio
async def test_legacy_decoder_modes_read_exclusively_and_allow_idempotent_import(
    db_session, payload, needs_decoder
):
    needs_decoder("aprs")
    payload["vfos"][0].update(decoder="aprs", decoder_parameters={"aprs_baudrate": 1200})
    definition = Definition.model_validate(payload)
    saved = await continuous.create_definition(db_session, definition)
    assert saved["vfos"][0]["modulation"] == "none"
    row = await db_session.get(ContinuousObservations, payload["id"])
    # Simulate the old UI's stored audio fallback, without silently migrating it.
    row.vfos = [{**vfo, "modulation": "fm"} for vfo in row.vfos]
    await db_session.commit()
    assert (await continuous.list_definitions(db_session, row.id))["vfos"][0][
        "modulation"
    ] == "none"
    retried = await continuous.create_definition(db_session, definition)
    assert retried["vfos"][0]["modulation"] == "none"
    assert retried["updated_at"] == row.updated_at.isoformat()
    assert row.vfos[0]["modulation"] == "fm"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decoder, saved, read",
    [
        ("bpsk", "usp", "ax25"),
        ("bpsk", "ax100_rs", "ax25"),
        ("bpsk", "ax25_plain", "ax25_plain"),
        ("bpsk", "doka", "doka"),
        ("fsk", "usp", "usp"),
    ],
)
async def test_a_saved_framing_that_bpsk_does_not_have_reads_as_ax25(
    db_session, payload, needs_decoder, decoder, saved, read
):
    needs_decoder(decoder)
    settings = {f"{decoder}_baudrate": 1200, f"{decoder}_framing": "ax25"}
    payload["vfos"][0].update(decoder=decoder, decoder_parameters=settings)
    await continuous.create_definition(db_session, Definition.model_validate(payload))
    row = await db_session.get(ContinuousObservations, payload["id"])
    stored = {**settings, f"{decoder}_framing": saved}
    row.vfos = [{**vfo, "decoder_parameters": stored} for vfo in row.vfos]
    await db_session.commit()

    definition = await continuous.list_definitions(db_session, row.id)

    # The observation still starts, with the other settings as they were saved.
    vfo = Definition.model_validate({key: definition[key] for key in Definition.model_fields}).vfos[
        0
    ]
    assert vfo.decoder_parameters == {**settings, f"{decoder}_framing": read}
    assert row.vfos[0]["decoder_parameters"] == stored


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [{}, {"bpsk_baudrate": 1200}])
async def test_a_saved_bpsk_vfo_without_a_framing_gets_none(
    db_session, payload, needs_decoder, settings
):
    needs_decoder("bpsk")
    payload["vfos"][0].update(decoder="bpsk", decoder_parameters=settings)

    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))

    assert saved["vfos"][0]["decoder_parameters"] == settings


@pytest.mark.asyncio
@pytest.mark.parametrize("center", [24000000, 145800000, 1766000000])
async def test_hardware_mhz_tuning_limits_accept_in_range_centers(db_session, payload, center):
    payload["sdr"]["center_frequency"] = center
    payload["vfos"][0]["frequency"] = center
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    assert saved["sdr"]["center_frequency"] == center


@pytest.mark.asyncio
@pytest.mark.parametrize("center", [23999999, 1766000001])
async def test_hardware_mhz_tuning_limits_reject_out_of_range_centers(db_session, payload, center):
    payload["sdr"]["center_frequency"] = center
    payload["vfos"][0]["frequency"] = center
    with pytest.raises(continuous.DefinitionError, match="tuning range"):
        await continuous.create_definition(db_session, Definition.model_validate(payload))


@pytest.mark.asyncio
async def test_fractional_mhz_tuning_limits(db_session, receiver, payload):
    receiver.frequency_min = 0.009
    receiver.frequency_max = 260
    await db_session.commit()
    payload["sdr"]["center_frequency"] = 9000
    payload["vfos"][0]["frequency"] = 9000
    saved = await continuous.create_definition(db_session, Definition.model_validate(payload))
    assert saved["sdr"]["center_frequency"] == 9000


def test_old_decoder_rows_can_omit_the_optional_settings():
    stored = {"decoder": "bpsk", "modulation": "fm"}
    assert normalize_stored_vfo(stored) == {**stored, "modulation": "none"}
    assert stored["modulation"] == "fm"


def test_bpsk_compatibility_does_not_rewrite_another_decoders_settings():
    stored = {"decoder": "fsk", "modulation": "none", "decoder_parameters": {"bpsk_framing": "usp"}}
    assert normalize_stored_vfo(stored) == stored
