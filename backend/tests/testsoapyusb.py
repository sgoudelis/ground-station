"""One hung native USB driver must not hide another driver's receivers."""

import asyncio
import os
import textwrap
from enum import Enum

import pytest

from handlers.entities import hardware as handlers

pytestmark = pytest.mark.unit


class TestDrivers(Enum):
    __test__ = False
    RTLSDR = "rtlsdr"
    UHD = "uhd"
    HACKRF = "hackrf"
    UNKNOWN = "unknown"


@pytest.fixture
def usb_probes(monkeypatch, tmp_path):
    # Real child processes exercise native-call hangs, cleanup and noisy output
    # without needing SoapySDR bindings or a physical receiver on the test host.
    (tmp_path / "SoapySDR.py").write_text(
        textwrap.dedent(
            """
            import atexit
            import os
            import time
            from pathlib import Path

            SOAPY_SDR_RX, SOAPY_SDR_TX = 0, 1
            SOAPY_SDR_CS8, SOAPY_SDR_CS16 = 'CS8', 'CS16'
            SOAPY_SDR_CF32, SOAPY_SDR_CF64 = 'CF32', 'CF64'
            mode = os.environ.get('SOAPY_USB_MODE')
            if mode == 'noisy':
                os.write(1, b'native driver startup\\n')
                atexit.register(lambda: os.write(1, b'native driver shutdown\\n'))

            class Range:
                def minimum(self): return 24000000
                def maximum(self): return 1700000000
                def step(self): return 1

            class Device:
                @staticmethod
                def enumerate(args):
                    driver = args['driver']  # A broad discovery call must fail this test.
                    Path(os.environ['SOAPY_USB_STARTED'], driver).write_text(str(os.getpid()))
                    if mode == 'all-block' or (mode == 'enumerate-block' and driver == 'uhd'):
                        time.sleep(60)
                    if mode == 'fail':
                        raise RuntimeError('native driver failure')
                    if mode == 'empty' or driver == 'hackrf':
                        return []
                    if driver == 'uhd' and mode != 'open-block':
                        return []
                    return [{'driver': driver, 'serial': 'TEST123', 'label': driver + ' USB'}]

                def __init__(self, args):
                    if mode == 'open-block' and args['driver'] == 'uhd':
                        time.sleep(60)

                def getNumChannels(self, direction): return 1 if direction == SOAPY_SDR_RX else 0
                def getFrequencyRange(self, *args): return [Range()]
                def listAntennas(self, direction, channel):
                    return ['RX'] if direction == SOAPY_SDR_RX else []
            """
        ),
        encoding="utf-8",
    )
    started = tmp_path / "started"
    started.mkdir()
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), os.getcwd()]))
    monkeypatch.setenv("SOAPY_USB_STARTED", str(started))
    monkeypatch.setattr(handlers, "SoapySDRDriverType", TestDrivers)
    monkeypatch.setattr(handlers, "LOCAL_SOAPY_DRIVER_TIMEOUT", 0.8)
    monkeypatch.setattr(handlers, "LOCAL_SOAPY_DRIVER_CONCURRENCY", 2)
    processes = []
    create_process = asyncio.create_subprocess_exec

    async def track_process(*args, **kwargs):
        process = await create_process(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(handlers.asyncio, "create_subprocess_exec", track_process)
    yield processes, started
    for process in processes:
        if process.returncode is None:
            process.kill()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["enumerate-block", "open-block", "noisy"])
async def test_usb_scan_keeps_rtl_receiver_when_another_driver_hangs(monkeypatch, usb_probes, mode):
    monkeypatch.setenv("SOAPY_USB_MODE", mode)
    processes, started = usb_probes

    result = await handlers.get_local_soapy_sdr_devices()

    assert result["success"] is True
    assert result["error"] is None
    assert len(result["data"]) == 1
    receiver = result["data"][0]
    assert receiver["driver"] == "rtlsdr"
    assert receiver["serial"] == "TEST123"
    assert receiver["antennas"]["rx"] == ["RX"]
    assert receiver["frequency_ranges"]["rx"][0][0]["min"] == 24000000
    assert len(processes) == 3
    assert all(process.returncode is not None for process in processes)
    if mode != "noisy":
        assert any(process.returncode != 0 for process in processes)
    for record in started.iterdir():
        with pytest.raises(ProcessLookupError):
            os.kill(int(record.read_text()), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,success", [("empty", True), ("fail", False)])
async def test_usb_scan_distinguishes_empty_hardware_from_all_failed_drivers(
    monkeypatch, usb_probes, mode, success
):
    monkeypatch.setenv("SOAPY_USB_MODE", mode)

    result = await handlers.get_local_soapy_sdr_devices()

    assert result["success"] is success
    assert result["data"] == ([] if success else None)
    assert bool(result["error"]) is not success


@pytest.mark.asyncio
async def test_cancel_usb_scan_reaps_active_drivers_and_skips_queued_drivers(
    monkeypatch, usb_probes
):
    monkeypatch.setenv("SOAPY_USB_MODE", "all-block")
    monkeypatch.setattr(handlers, "LOCAL_SOAPY_DRIVER_TIMEOUT", 5)
    processes, started = usb_probes
    task = asyncio.create_task(handlers.get_local_soapy_sdr_devices())
    try:
        for _ in range(200):
            if len(list(started.iterdir())) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(list(started.iterdir())) == 2
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(processes) == 2
    assert all(process.returncode is not None for process in processes)
    assert not (started / "hackrf").exists()
