"""The LoRa settings saved with a transmitter reach the live and the scheduled decoder."""

import logging

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from crud.transmitters import add_transmitter
from db.models import Base, Satellites
from handlers.entities import vfo as handlers
from observations.tasks import decoderhandler
from pipeline.config.decoderconfigservice import DecoderConfigService
from pipeline.registries.decoderregistry import decoder_registry
from vfos.state import VFOManager

LOGGER = logging.getLogger("lora-transmitter-test")
SESSION = "lora-transmitter-session"
SDR = "sdr"
FREQUENCY = 436_100_000


class Processes:
    """Stands in for the process manager and resolves the decoder's real configuration."""

    transcription_manager = None

    def __init__(self):
        self.started = []
        self.running = {}
        self.processes = {SDR: {"data_queue": object(), "decoders": {SESSION: self.running}}}

    def get_active_decoder(self, sdr_id, session_id, vfo):
        return self.running.get(vfo, {}).get("instance")

    def start_decoder(self, **kwargs):
        config = DecoderConfigService().get_config(
            "lora",
            satellite=kwargs["satellite"],
            transmitter=kwargs["transmitter"],
            overrides=kwargs["decoder_param_overrides"],
        )
        self.started.append(config)
        self.running[kwargs["vfo"]] = {
            "instance": object.__new__(kwargs["decoder_class"]),
            "config": config,
        }
        return True

    def stop_decoder(self, sdr_id, session_id, vfo):
        self.running.pop(vfo, None)


@pytest.fixture
async def transmitter(tmp_path, monkeypatch):
    """The id of a transmitter saved with SF10 and 250 kHz."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lora.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(Satellites(norad_id=99001, name="TESTSAT"))
        await session.commit()
        reply = await add_transmitter(
            session,
            {
                "description": "Telemetry",
                "status": "active",
                "mode": "LoRa",
                "downlinkLow": FREQUENCY,
                "norad_cat_id": 99001,
                "lora_config": {"sf": 10, "bw": 250_000},
            },
        )
        assert reply["success"], reply
    monkeypatch.setattr(handlers, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(decoderhandler, "AsyncSessionLocal", sessions)
    yield reply["data"]["id"]
    await engine.dispose()


@pytest.fixture
def processes(monkeypatch, needs_decoder):
    needs_decoder("lora")
    processes = Processes()
    monkeypatch.setattr(VFOManager(), "_session_vfo_states", {})
    monkeypatch.setattr(handlers, "_decoder_param_overrides_cache", {})
    monkeypatch.setattr(handlers, "process_manager", processes)
    monkeypatch.setattr(handlers.session_tracker, "get_session_sdr", lambda _sid: SDR)
    return processes


async def apply(**updates):
    reply = await handlers.update_vfo_parameters(None, {"vfoNumber": 1, **updates}, LOGGER, SESSION)
    assert reply["success"] is True


async def test_the_live_decoder_uses_the_settings_of_the_transmitter(transmitter, processes):
    await apply(active=True, decoder="lora", frequency=FREQUENCY, locked_transmitter_id=transmitter)

    config = processes.running[1]["config"]
    assert (config.sf, config.bw, config.cr) == (10, 250_000, 1)
    assert config.config_source == "transmitter_metadata"
    assert config.transmitter["center_frequency"] == FREQUENCY
    assert config.satellite["name"] == "TESTSAT"

    # One override replaces that setting alone.
    starts = len(processes.started)
    await apply(parametersEnabled=True, cr=3)
    config = processes.running[1]["config"]
    assert (config.sf, config.bw, config.cr) == (10, 250_000, 3)
    assert len(processes.started) == starts + 1

    # The same values again do not restart the decoder.
    await apply(parametersEnabled=True, cr=3)
    assert len(processes.started) == starts + 1


async def test_the_scheduled_decoder_uses_the_settings_of_the_transmitter(transmitter, processes):
    handler = decoderhandler.DecoderHandler(processes)

    started = await handler.start_decoder_task(
        "observation-1",
        SESSION,
        SDR,
        {"center_freq": FREQUENCY},
        {"transmitter_id": transmitter, "decoder_type": "lora", "parameters": {}},
        1,
    )

    assert started is True
    config = processes.started[-1]
    assert (config.sf, config.bw) == (10, 250_000)
    assert config.transmitter["center_frequency"] == FREQUENCY
    assert (
        config.transmitter["bandwidth"]
        == decoder_registry.get_capabilities("lora").default_bandwidth
    )
