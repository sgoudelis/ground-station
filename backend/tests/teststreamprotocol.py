# Copyright (c) 2026 Efstratios Goudelis

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from alembic.migration import MigrationContext
from alembic.operations import Operations
from crud.hardware import add_sdr, edit_sdr, fetch_sdr, fetch_sdrs
from handlers.entities import databasebackup

pytestmark = pytest.mark.unit

RADIO = {
    "name": "Remote receiver",
    "type": "soapysdrremote",
    "host": "radio.example.org",
    "port": 55132,
    "driver": "rtlsdr",
    "serial": "ABC",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", [None, "udp", "tcp"])
async def test_transport_survives_saving_fetching_and_partial_edits(db_session, protocol):
    values = {**RADIO, **({"stream_protocol": protocol} if protocol else {})}
    added = await add_sdr(db_session, values)
    assert added["success"] is True
    radio_id = added["data"]["id"]
    assert added["data"]["stream_protocol"] == (protocol or "udp")

    edited = await edit_sdr(db_session, {"id": radio_id, "name": "Renamed receiver"})
    assert edited["success"] is True
    assert edited["data"]["stream_protocol"] == (protocol or "udp")

    next_protocol = "udp" if protocol == "tcp" else "tcp"
    edited = await edit_sdr(
        db_session, {"id": radio_id, "stream_protocol": f" {next_protocol.upper()} "}
    )
    assert edited["success"] is True
    db_session.expire_all()
    fetched = await fetch_sdr(db_session, radio_id)
    assert fetched["data"]["stream_protocol"] == next_protocol


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["sctp", "", False, {"remote:prot": "tcp"}])
async def test_invalid_transport_cannot_be_saved(db_session, protocol):
    invalid = await add_sdr(db_session, {**RADIO, "stream_protocol": protocol})
    assert invalid["success"] is False
    assert "stream_protocol" in invalid["error"]

    added = await add_sdr(db_session, {**RADIO, "stream_protocol": "tcp"})
    radio_id = added["data"]["id"]
    invalid = await edit_sdr(db_session, {"id": radio_id, "stream_protocol": protocol})
    assert invalid["success"] is False
    assert "stream_protocol" in invalid["error"]
    assert (await fetch_sdr(db_session, radio_id))["data"]["stream_protocol"] == "tcp"


@pytest.mark.asyncio
async def test_sdr_backup_restore_keeps_each_receivers_transport(db_engine, monkeypatch):
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(databasebackup, "AsyncSessionLocal", sessions)
    async with sessions() as session:
        tcp = await add_sdr(session, {**RADIO, "stream_protocol": "tcp"})
        await add_sdr(session, {**RADIO, "name": "UDP receiver"})
        backup = await databasebackup.backup_table("sdrs")
        assert backup["success"] is True
        assert "stream_protocol" in backup["sql"]
        await edit_sdr(session, {"id": tcp["data"]["id"], "stream_protocol": "udp"})

    restored = await databasebackup.restore_table("sdrs", backup["sql"])
    assert restored["success"] is True
    async with sessions() as session:
        rows = (await fetch_sdrs(session))["data"]
    assert {row["name"]: row["stream_protocol"] for row in rows} == {
        "Remote receiver": "tcp",
        "UDP receiver": "udp",
    }


def test_migration_preserves_existing_receivers_and_defaults_old_inserts_to_udp(monkeypatch):
    path = Path(__file__).parents[1] / "alembic" / "versions" / "streamprotocol.py"
    spec = importlib.util.spec_from_file_location("streamprotocol_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE sdrs (id INTEGER PRIMARY KEY, name TEXT)"))
            connection.execute(text("INSERT INTO sdrs VALUES (1, 'Existing receiver')"))
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
            migration.upgrade()
            connection.execute(text("INSERT INTO sdrs (id, name) VALUES (2, 'Older backup row')"))
            assert connection.execute(text("SELECT stream_protocol FROM sdrs")).scalars().all() == [
                "udp",
                "udp",
            ]
            connection.execute(text("UPDATE sdrs SET stream_protocol = 'tcp' WHERE id = 1"))
            migration.downgrade()
            assert connection.execute(
                text("SELECT name FROM sdrs ORDER BY id")
            ).scalars().all() == ["Existing receiver", "Older backup row"]
    finally:
        engine.dispose()
