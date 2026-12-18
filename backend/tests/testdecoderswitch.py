"""Switching the decoder of a VFO leaves nothing of the previous one behind."""

import logging

import pytest

from handlers.entities import vfo as handlers
from pipeline.config.decoderconfigservice import DecoderConfigService
from pipeline.registries.decoderregistry import decoder_registry
from vfos.state import VFOManager

LOGGER = logging.getLogger("decoder-switch-test")
SESSION = "decoder-switch-session"
SDR = "sdr"


class Processes:
    """Stands in for the process manager and resolves each decoder's real configuration."""

    transcription_manager = None

    def __init__(self):
        self.running = {}
        self.processes = {SDR: {"data_queue": object(), "decoders": {SESSION: self.running}}}

    def get_active_decoder(self, sdr_id, session_id, vfo):
        return self.running.get(vfo, {}).get("instance")

    def start_decoder(self, **kwargs):
        name = VFOManager().get_vfo_state(SESSION, kwargs["vfo"]).decoder
        config = DecoderConfigService().get_config(
            name,
            satellite=kwargs.get("satellite"),
            transmitter=kwargs.get("transmitter"),
            overrides=kwargs["decoder_param_overrides"],
        )
        self.running[kwargs["vfo"]] = {
            "instance": object.__new__(kwargs["decoder_class"]),
            "config": config,
        }
        return True

    def stop_decoder(self, sdr_id, session_id, vfo):
        self.running.pop(vfo, None)


@pytest.fixture
def processes(monkeypatch, needs_decoder):
    for name in ("aprs", "fsk", "gmsk"):
        needs_decoder(name)
    processes = Processes()
    manager = VFOManager()
    monkeypatch.setattr(manager, "_session_vfo_states", {})
    monkeypatch.setattr(handlers, "_decoder_param_overrides_cache", {})
    monkeypatch.setattr(handlers, "process_manager", processes)
    monkeypatch.setattr(handlers.session_tracker, "get_session_sdr", lambda _sid: SDR)
    for vfo in (1, 2):
        manager.update_vfo_state(SESSION, vfo, center_freq=436_100_000, locked_transmitter_id="")
    return processes


async def apply(vfo=1, **updates):
    reply = await handlers.update_vfo_parameters(
        None, {"vfoNumber": vfo, **updates}, LOGGER, SESSION
    )
    assert reply["success"] is True


def settings(processes, vfo=1):
    config = processes.running[vfo]["config"]
    return config.baudrate, config.framing, config.deviation


async def test_the_framing_of_aprs_does_not_reach_fsk(processes):
    # The frontend sends a framing with APRS, and nothing for an FSK that was never set up.
    await apply(active=True, decoder="aprs", framing="aprs")

    await apply(active=True, decoder="fsk")

    assert settings(processes) == (9600, "ax25", 5000)
    assert processes.running[1]["config"].config_source == "transmitter_metadata"


@pytest.mark.parametrize("between", [[], ["none"]])
async def test_the_settings_of_one_decoder_do_not_reach_the_next(processes, between):
    await apply(active=True, decoder="fsk", baudrate=1200, framing="usp", deviation=600)
    assert settings(processes) == (1200, "usp", 600)

    for name in [*between, "gmsk"]:
        await apply(active=True, decoder=name)

    assert settings(processes) == (9600, "ax25", 5000)


async def test_the_next_decoder_gets_the_settings_sent_with_it(processes):
    await apply(active=True, decoder="fsk", baudrate=1200, framing="usp", deviation=600)

    await apply(active=True, decoder="gmsk", baudrate=2400, framing="doka")

    assert settings(processes) == (2400, "doka", 1200)


async def test_settings_stay_while_the_decoder_does(processes):
    await apply(vfo=2, active=True, decoder="fsk", baudrate=4800, framing="usp")
    # Settings sent ahead of the decoder are for that decoder.
    await apply(baudrate=1200, framing="usp", deviation=600)
    await apply(active=True, decoder="fsk")
    assert settings(processes) == (1200, "usp", 600)

    await apply(decoder="fsk", frequency=436_100_100)
    await apply(frequency=436_100_200, decoder=None)
    await apply(active=False)
    await apply(active=True)
    assert settings(processes) == (1200, "usp", 600)

    # Deselecting every VFO is sent as VFO 0, which has no state.
    await apply(vfo=0, selected=False)
    assert settings(processes) == (1200, "usp", 600)

    # The other VFO keeps its own.
    await apply(active=True, decoder="gmsk")
    cached = handlers._decoder_param_overrides_cache
    assert cached == {f"{SESSION}_2": {"baudrate": 4800, "framing": "usp"}}


async def test_a_decoder_that_cannot_be_loaded_does_not_leave_the_old_one_running(
    processes, monkeypatch, caplog
):
    await apply(active=True, decoder="fsk")
    real = decoder_registry.get_decoder_class
    monkeypatch.setattr(
        decoder_registry, "get_decoder_class", lambda name: None if name == "gmsk" else real(name)
    )

    with caplog.at_level(logging.ERROR, logger=LOGGER.name):
        await apply(active=True, decoder="gmsk")
        assert processes.running == {}
        # Asking again with nothing running is harmless.
        await apply(active=True, decoder="gmsk")

    assert "Decoder 'gmsk' is unavailable" in caplog.text
