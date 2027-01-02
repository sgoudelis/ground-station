import queue
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from db.models import Base, Satellites, Transmitters
from demodulators.decoderspec import fsk_bandwidth, packet_bandwidth
from observations.tasks import decoderhandler
from observations.tasks.decoderhandler import DecoderHandler, VFOManager, decoder_registry
from pipeline.config.savedparameters import map_scheduler_decoder_parameters


def test_maps_radiosonde_scheduler_parameters_to_decoder_overrides():
    assert map_scheduler_decoder_parameters(
        "radiosonde",
        {"radiosonde_type": "dfm", "radiosonde_sample_rate": 96000, "radiosonde_save_interval": 0},
    ) == {
        "radiosonde_sample_rate": 96000,
        "radiosonde_type": "dfm",
        "radiosonde_save_interval": 0,
    }


def test_maps_aprs_scheduler_parameters_to_decoder_overrides(needs_decoder):
    needs_decoder("aprs")
    parameters = {
        "aprs_baudrate": 1240,
        "aprs_af_carrier": 1810,
        "aprs_deviation": 565,
    }
    assert map_scheduler_decoder_parameters("aprs", parameters) == {
        "baudrate": 1240,
        "af_carrier": 1810,
        "deviation": 565,
    }


# The settings a task saved for the Geoscan image decoder, which is gone.
GEOSCAN_IMAGE_SETTINGS = {
    "geoscanimage_baudrate": 9600,
    "geoscanimage_deviation": 5000,
    "geoscanimage_frame_size": 74,
    "geoscanimage_syncword_threshold": 4,
    "geoscanimage_satellite_id": 9,
}


def test_a_stored_geoscan_image_task_sets_no_decoder_settings():
    assert map_scheduler_decoder_parameters("geoscanimage", GEOSCAN_IMAGE_SETTINGS) == {}


async def test_a_stored_geoscan_image_task_does_not_start(monkeypatch):
    started = []
    manager = SimpleNamespace(
        processes={"sdr-1": {"data_queue": object()}},
        start_decoder=lambda **kwargs: started.append(kwargs) or True,
    )
    monkeypatch.setattr(VFOManager, "configure_internal_vfo", lambda _manager, **_kwargs: None)

    assert not await DecoderHandler(manager).start_decoder_task(
        observation_id="observation-1",
        session_id="session-1",
        sdr_id="sdr-1",
        sdr_config={"center_freq": 436_200_000},
        task_config={"decoder_type": "geoscanimage", "parameters": GEOSCAN_IMAGE_SETTINGS},
        vfo_number=1,
    )
    assert started == []


def test_preserves_false_values_and_accepts_normalized_parameters(needs_decoder):
    needs_decoder("bpsk")
    parameters = {
        "bpsk_baudrate": 1200,
        "bpsk_differential": False,
        "framing": "ax25",
    }

    assert map_scheduler_decoder_parameters("bpsk", parameters) == {
        "baudrate": 1200,
        "differential": False,
        "framing": "ax25",
    }


def test_nests_scheduler_geoscan_frame_size(needs_decoder):
    needs_decoder("fsk")
    parameters = {
        "fsk_baudrate": 9600,
        "fsk_framing": "geoscan",
        "fsk_geoscan_frame_size": 74,
    }

    assert map_scheduler_decoder_parameters("fsk", parameters) == {
        "baudrate": 9600,
        "framing": "geoscan",
        "framing_params": {"frame_size": 74},
    }


def test_ignores_invalid_scheduler_parameter_containers():
    assert map_scheduler_decoder_parameters("aprs", None) == {}
    assert map_scheduler_decoder_parameters("aprs", []) == {}


def test_maps_forced_sstv_mode_to_decoder_override():
    assert map_scheduler_decoder_parameters("sstv", {"sstv_mode": "scottie_s2"}) == {
        "sstv_mode": "scottie_s2"
    }


async def test_scheduled_aprs_parameters_reach_process_manager(monkeypatch, needs_decoder):
    needs_decoder("aprs")
    captured_kwargs = {}

    class ProcessManagerStub:
        processes = {"sdr-1": {"data_queue": object()}}

        @staticmethod
        def start_decoder(**kwargs):
            captured_kwargs.update(kwargs)
            return True

    capabilities = SimpleNamespace(
        decoder_class=object,
        bandwidth_rule=None,
        default_bandwidth=12500,
        parameters=decoder_registry.get_parameters("aprs"),
    )
    monkeypatch.setattr(decoder_registry, "get_capabilities", lambda _decoder: capabilities)
    monkeypatch.setattr(decoder_registry, "supports_transmitter_config", lambda _decoder: False)
    monkeypatch.setattr(VFOManager, "configure_internal_vfo", lambda _manager, **_kwargs: None)

    handler = DecoderHandler(ProcessManagerStub())
    success = await handler.start_decoder_task(
        observation_id="observation-1",
        session_id="session-1",
        sdr_id="sdr-1",
        sdr_config={"center_freq": 144_800_000},
        task_config={
            "decoder_type": "aprs",
            "parameters": {
                "aprs_baudrate": 1240,
                "aprs_af_carrier": 1810,
                "aprs_deviation": 565,
            },
        },
        vfo_number=1,
    )

    assert success is True
    assert captured_kwargs["decoder_class"] is object
    assert captured_kwargs["decoder_param_overrides"] == {
        "baudrate": 1240,
        "af_carrier": 1810,
        "deviation": 565,
    }


async def test_scheduled_radiosonde_uses_channel_default_and_bundle_directory(
    monkeypatch, tmp_path
):
    configured = {}
    started = {}
    manager = SimpleNamespace(
        processes={"sdr-1": {"data_queue": object()}},
        start_decoder=lambda **kwargs: started.update(kwargs) or True,
    )
    monkeypatch.setattr(
        VFOManager,
        "configure_internal_vfo",
        lambda _manager, **kwargs: configured.update(kwargs),
    )
    assert await DecoderHandler(manager).start_decoder_task(
        observation_id="sonde-1",
        session_id="session-1",
        sdr_id="sdr-1",
        sdr_config={"center_freq": 403_000_000},
        task_config={
            "decoder_type": "radiosonde",
            "parameters": {
                "radiosonde_type": "auto",
                "radiosonde_sample_rate": 96000,
                "radiosonde_save_interval": 10,
            },
        },
        vfo_number=2,
        bundle_dir=tmp_path,
    )
    assert configured["bandwidth"] == 20000
    assert configured["decoder"] == "radiosonde"
    assert started["decoder_param_overrides"] == {
        "radiosonde_type": "auto",
        "radiosonde_sample_rate": 96000,
        "radiosonde_save_interval": 10,
    }
    assert started["output_dir"] == str(tmp_path / "decoded")


def test_maps_complete_lora_scheduler_parameters(needs_decoder):
    needs_decoder("lora")
    values = {
        "sf": 8,
        "bw": 125000,
        "cr": 5,
        "sync_word": [52],
        "preamble_len": 9,
        "ldro_mode": 0,
        "implicit_header": True,
        "payload_length": 107,
        "has_crc": False,
        "invert_iq": False,
    }
    assert (
        map_scheduler_decoder_parameters(
            "lora", {f"lora_{key}": value for key, value in values.items()}
        )
        == values
    )
    assert map_scheduler_decoder_parameters("lora", values) == values


async def _start(monkeypatch, task_config):
    """Start a scheduled decoder task and return what the VFO and the decoder were given."""
    configured = {}
    started = {}
    manager = SimpleNamespace(
        processes={"sdr-1": {"data_queue": object()}},
        start_decoder=lambda **kwargs: started.update(kwargs) or True,
    )
    monkeypatch.setattr(
        VFOManager,
        "configure_internal_vfo",
        lambda _manager, **kwargs: configured.update(kwargs),
    )
    success = await DecoderHandler(manager).start_decoder_task(
        observation_id="observation-1",
        session_id="session-1",
        sdr_id="sdr-1",
        sdr_config={"center_freq": 436_000_000},
        task_config=task_config,
        vfo_number=1,
    )
    return success, configured, started


def _record_config_requests(monkeypatch):
    """Record what the configuration service is asked, and still let it answer."""
    requests = []
    resolve = decoderhandler.decoder_config_service.get_config

    def get_config(decoder_type, satellite, transmitter, overrides):
        requests.append((decoder_type, satellite, transmitter, overrides))
        return resolve(decoder_type, satellite, transmitter, overrides)

    monkeypatch.setattr(decoderhandler.decoder_config_service, "get_config", get_config)
    return requests


@pytest.fixture
async def transmitter_database(monkeypatch, tmp_path):
    """A database file with one satellite and two transmitters.

    The 2400 baud one has no saved framing or deviation. The 1200 baud one is saved with USP
    framing and a deviation of -3 kHz, which inverts the sidebands.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scheduled.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(Satellites(norad_id=99001, name="TESTSAT"))
        session.add(
            Transmitters(
                id="transmitter-1",
                description="Telemetry",
                status="active",
                mode="GMSK",
                baud=2400,
                downlink_low=436_500_000,
                norad_cat_id=99001,
            )
        )
        session.add(
            Transmitters(
                id="transmitter-saved",
                description="Telemetry",
                status="active",
                mode="FSK",
                baud=1200,
                framing="usp",
                deviation=-3000,
                downlink_low=436_600_000,
                norad_cat_id=99001,
            )
        )
        await session.commit()
    monkeypatch.setattr(decoderhandler, "AsyncSessionLocal", sessions)
    yield
    await engine.dispose()


@pytest.mark.parametrize(
    "baudrate, deviation, expected",
    [
        (1200, 600, 3600),
        (9600, 5000, 28800),
        (1200, 3000, 7200),
        (1200, -3000, 7200),
        (9600, None, 28800),
        (1200, 1500.5, 4201),
        (None, None, 0),
    ],
)
def test_packet_bandwidth_is_three_times_the_baud_rate_or_the_deviation_width(
    baudrate, deviation, expected
):
    width = packet_bandwidth(SimpleNamespace(baudrate=baudrate, deviation=deviation))

    assert width == expected
    assert type(width) is int


@pytest.mark.parametrize(
    "decoder, rule",
    [
        ("fsk", fsk_bandwidth),
        ("gmsk", fsk_bandwidth),
        ("gfsk", fsk_bandwidth),
        ("bpsk", packet_bandwidth),
    ],
)
def test_packet_decoders_declare_the_bandwidth_rule(needs_decoder, decoder, rule):
    needs_decoder(decoder)

    assert decoder_registry.get_capabilities(decoder).bandwidth_rule is rule


def test_no_other_decoder_declares_a_bandwidth_rule():
    with_rule = {
        name
        for name in decoder_registry.list_decoders()
        if decoder_registry.get_capabilities(name).bandwidth_rule
    }

    assert with_rule <= {"fsk", "gmsk", "gfsk", "bpsk"}


@pytest.mark.parametrize(
    "decoder, parameters, expected",
    [
        ("fsk", {"fsk_baudrate": 1200}, 3600),
        ("fsk", {"fsk_baudrate": 9600}, 28800),
        ("gmsk", {"gmsk_baudrate": 4800}, 14400),
        ("gfsk", {"gfsk_baudrate": 2400}, 7200),
        ("bpsk", {"bpsk_baudrate": 1200}, 3600),
        ("bpsk", {"bpsk_baudrate": 200}, 600),
        ("bpsk", {"bpsk_baudrate": 300}, 900),
        ("fsk", {"fsk_baudrate": 1200, "fsk_deviation": 3000}, 7200),
        ("fsk", {"fsk_baudrate": 200, "fsk_deviation": -3000}, 6200),
        ("fsk", {"fsk_baudrate": 200, "fsk_deviation": 0}, 600),
        ("gfsk", {"gfsk_baudrate": 300, "gfsk_deviation": 150}, 900),
        ("bpsk", {"bpsk_baudrate": 0}, 20000),
        ("sstv", {}, 12500),
    ],
)
async def test_task_with_a_transmitter_gets_the_bandwidth_its_decoder_declares(
    monkeypatch, needs_decoder, transmitter_database, decoder, parameters, expected
):
    needs_decoder(decoder)

    success, configured, started = await _start(
        monkeypatch,
        {"decoder_type": decoder, "transmitter_id": "transmitter-1", "parameters": parameters},
    )

    assert success is True
    assert configured["bandwidth"] == expected
    assert started["transmitter"]["bandwidth"] == expected
    assert started["decoder_class"] is decoder_registry.get_decoder_class(decoder)


@pytest.mark.parametrize(
    "decoder, task, expected",
    [
        ("fsk", {"parameters": {"fsk_baudrate": 1200}}, 20000),
        ("bpsk", {"parameters": {"bpsk_baudrate": 1200}}, 20000),
        ("gmsk", {"transmitter_id": "none"}, 20000),
        ("gmsk", {"transmitter_id": "transmitter-2"}, 20000),
        ("sstv", {}, 12500),
    ],
)
async def test_task_without_a_transmitter_gets_the_default_bandwidth_of_its_decoder(
    monkeypatch, needs_decoder, transmitter_database, decoder, task, expected
):
    needs_decoder(decoder)
    requests = _record_config_requests(monkeypatch)

    success, configured, started = await _start(monkeypatch, {"decoder_type": decoder, **task})

    assert success is True
    assert configured["bandwidth"] == expected
    assert started["transmitter"]["bandwidth"] == expected
    assert "baud" not in started["transmitter"]
    assert requests == []


async def test_task_bandwidth_is_kept(monkeypatch, needs_decoder):
    needs_decoder("fsk")

    success, configured, started = await _start(
        monkeypatch,
        {"decoder_type": "fsk", "bandwidth": 25000, "parameters": {"fsk_baudrate": 1200}},
    )

    assert success is True
    assert configured["bandwidth"] == 25000
    assert started["transmitter"]["bandwidth"] == 25000


async def test_bandwidth_follows_the_baud_rate_of_the_transmitter(
    monkeypatch, needs_decoder, transmitter_database
):
    needs_decoder("gmsk")
    requests = _record_config_requests(monkeypatch)

    success, configured, started = await _start(
        monkeypatch,
        {
            "decoder_type": "gmsk",
            "transmitter_id": "transmitter-1",
            "parameters": {"gmsk_framing": "ax25"},
        },
    )

    assert success is True
    assert started["transmitter"]["baud"] == 2400
    assert configured["bandwidth"] == 7200
    assert started["transmitter"]["bandwidth"] == 7200
    assert requests == [("gmsk", started["satellite"], started["transmitter"], {"framing": "ax25"})]
    assert started["satellite"]["norad_id"] == 99001


async def test_bandwidth_ignores_a_transmitter_the_decoder_does_not_get(
    monkeypatch, needs_decoder, transmitter_database
):
    needs_decoder("gmsk")
    monkeypatch.setattr(decoder_registry, "supports_transmitter_config", lambda _decoder: False)
    requests = _record_config_requests(monkeypatch)

    success, configured, started = await _start(
        monkeypatch, {"decoder_type": "gmsk", "transmitter_id": "transmitter-1"}
    )

    assert success is True
    assert "transmitter" not in started
    assert configured["bandwidth"] == 28800
    assert requests == [("gmsk", None, None, {})]


def _resolved_config(decoder, started):
    """Resolve the settings the way the decoder manager does with what it was given."""
    return decoderhandler.decoder_config_service.get_config(
        decoder_type=decoder,
        satellite=started["satellite"],
        transmitter=started["transmitter"],
        overrides=started["decoder_param_overrides"],
    )


@pytest.mark.parametrize("decoder", ["fsk", "gmsk", "gfsk"])
@pytest.mark.parametrize("baudrate, expected_width", [(200, 1400), (300, 1500), (1200, 3600)])
async def test_auto_bandwidth_includes_the_deviation_the_decoder_actually_uses(
    monkeypatch, needs_decoder, transmitter_database, tmp_path, decoder, baudrate, expected_width
):
    needs_decoder(decoder)
    success, configured, started = await _start(
        monkeypatch,
        {
            "decoder_type": decoder,
            "transmitter_id": "transmitter-1",
            "parameters": {f"{decoder}_baudrate": baudrate, f"{decoder}_deviation": None},
        },
    )
    config = _resolved_config(decoder, started)
    # Construct the real worker without starting a process: Auto is resolved there today.
    worker = started["decoder_class"](
        queue.Queue(),
        queue.Queue(),
        "auto-bandwidth",
        config,
        output_dir=str(tmp_path / "decoded"),
        vfo=1,
    )
    try:
        assert success is True
        assert config.deviation is None  # The saved Auto choice stays intact.
        assert worker.deviation == 600
        assert configured["bandwidth"] == expected_width
        assert configured["bandwidth"] >= 2 * abs(worker.deviation) + worker.baudrate
    finally:
        worker.close()


@pytest.mark.parametrize("decoder", ["fsk", "gmsk", "gfsk"])
async def test_a_task_runs_with_the_framing_and_deviation_saved_on_its_transmitter(
    monkeypatch, needs_decoder, transmitter_database, decoder
):
    needs_decoder(decoder)

    success, configured, started = await _start(
        monkeypatch, {"decoder_type": decoder, "transmitter_id": "transmitter-saved"}
    )
    config = _resolved_config(decoder, started)

    assert success is True
    assert config.framing == "usp"
    assert config.deviation == -3000
    # The saved deviation is wider than 3 x baud: 2 x 3000 + 1200.
    assert configured["bandwidth"] == 7200


@pytest.mark.parametrize("decoder", ["fsk", "gmsk", "gfsk"])
async def test_a_transmitter_with_nothing_saved_keeps_the_detected_framing(
    monkeypatch, needs_decoder, transmitter_database, decoder
):
    """With no saved deviation the decoder picks its own, as on a live VFO."""
    needs_decoder(decoder)

    success, configured, started = await _start(
        monkeypatch, {"decoder_type": decoder, "transmitter_id": "transmitter-1"}
    )
    config = _resolved_config(decoder, started)

    assert success is True
    assert config.framing == "ax25"
    assert config.deviation is None
    assert configured["bandwidth"] == 7200


async def test_unknown_decoder_fails_before_a_vfo_is_configured(monkeypatch):
    warnings = []
    errors = []
    monkeypatch.setattr(decoderhandler.logger, "warning", warnings.append)
    monkeypatch.setattr(decoderhandler.logger, "error", errors.append)

    success, configured, started = await _start(monkeypatch, {"decoder_type": "nosuchdecoder"})

    assert success is False
    assert configured == {}
    assert started == {}
    assert warnings == ["Decoder class not found for type: nosuchdecoder"]
    assert errors == []
