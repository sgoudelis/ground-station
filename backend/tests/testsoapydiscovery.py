"""Native discovery timeouts must leave no live probes or executor threads."""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from hardware import soapysdrbrowser as browser
from hardware.parameters import probe_soapy_parameters

pytestmark = pytest.mark.unit


@pytest.fixture
def probes(monkeypatch, tmp_path):
    # Exercise real subprocesses without installed bindings or SDR hardware.
    (tmp_path / "SoapySDR.py").write_text(
        textwrap.dedent(
            r"""
            import atexit
            import json
            import os
            import time
            from pathlib import Path

            SOAPY_SDR_RX = 0
            SOAPY_SDR_TX = 1

            if os.environ.get('SOAPY_TEST_MODE') == 'noisy':
                print('driver initialization')
                os.write(1, b'native initialization diagnostic\n')
                atexit.register(lambda: os.write(1, b'native shutdown diagnostic\n'))

            def block():
                Path(os.environ['SOAPY_TEST_STARTED']).write_text(str(os.getpid()))
                time.sleep(60)

            class Range:
                def __init__(self, low=0, high=100, step=1):
                    self.low, self.high, self.increment = low, high, step
                def minimum(self): return self.low
                def maximum(self): return self.high
                def step(self): return self.increment

            def gains():
                if os.environ.get('SOAPY_TEST_MODE') != 'gains':
                    return {}
                return json.loads(os.environ['SOAPY_TEST_GAINS'])

            class Device:
                def __init__(self, args):
                    if os.environ.get('SOAPY_TEST_MODE') == 'remote-only':
                        options = dict(item.split('=', 1) for item in args.split(','))
                        if options.get('driver') != 'remote':
                            raise RuntimeError('Local device discovery entered for a remote probe')
                        Path(os.environ['SOAPY_TEST_DEVICE_ARGS']).write_text(json.dumps(options))
                    if os.environ.get('SOAPY_TEST_MODE') == 'antenna-timeout':
                        block()

                @staticmethod
                def enumerate(args):
                    assert args == {
                        'driver': 'remote', 'remote': 'tcp://127.0.0.1:55132'
                    }
                    mode = os.environ.get('SOAPY_TEST_MODE')
                    if mode == 'enumerate-timeout':
                        block()
                    if mode == 'enumerate-error':
                        raise RuntimeError('native enumeration failed')
                    return [{'driver': 'remote', 'remote:driver': 'mock', 'serial': 'ABC'}]

                def listSampleRates(self, *args): return [1000000.0]
                def getGainRange(self, direction, channel, name=''):
                    return Range(*gains().get(name, (0, 100, 1)))
                def listGains(self, direction, channel):
                    return [name for name in gains() if name and direction == SOAPY_SDR_RX]
                def hasGainMode(self, *args): return False
                def listAntennas(self, direction, channel):
                    return ['RX'] if direction == SOAPY_SDR_RX else ['TX']
                def getFrequencyRange(self, *args): return [Range()]
                def listSensors(self): return []
                def getSettingInfo(self): return []
            """
        ),
        encoding="utf-8",
    )
    backend = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), str(backend)]))
    monkeypatch.setenv("SOAPY_TEST_STARTED", str(tmp_path / "started"))
    monkeypatch.setattr(browser, "HAS_SOAPYSDR", True)
    monkeypatch.chdir(backend)
    processes = []
    create_process = asyncio.create_subprocess_exec

    async def track_process(*args, **kwargs):
        process = await create_process(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", track_process)
    yield processes
    # A failed assertion must not leave test probes running for their full sleep.
    for process in processes:
        if process.returncode is None:
            process.kill()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "noisy", "antenna-timeout"])
async def test_discovery_lists_devices_without_opening_them(monkeypatch, probes, mode):
    monkeypatch.setenv("SOAPY_TEST_MODE", mode)
    devices, status = await browser.query_sdrs_with_python_module("127.0.0.1", 55132)

    assert status == "active"
    assert devices == [
        {
            "driver": "remote",
            "remote:driver": "mock",
            "serial": "ABC",
        }
    ]
    assert len(probes) == 1
    assert all(process.returncode == 0 for process in probes)


@pytest.mark.asyncio
async def test_enumeration_timeout_reaps_native_call(monkeypatch, probes):
    monkeypatch.setenv("SOAPY_TEST_MODE", "enumerate-timeout")
    threads_before = set(threading.enumerate())

    devices, status = await browser.query_sdrs_with_python_module("127.0.0.1", 55132, timeout=1)

    assert devices == []
    assert status == "timeout"
    assert len(probes) == 1
    assert probes[0].returncode is not None
    assert Path(os.environ["SOAPY_TEST_STARTED"]).exists()
    assert set(threading.enumerate()) == threads_before


@pytest.mark.asyncio
async def test_explicit_probe_timeout_reaps_device_handle(monkeypatch, probes):
    monkeypatch.setenv("SOAPY_TEST_MODE", "antenna-timeout")
    with pytest.raises(asyncio.TimeoutError):
        await probe_soapy_parameters(
            {"type": "soapysdrremote", "driver": "mock", "serial": "ABC"}, timeout=1
        )
    assert len(probes) == 1
    assert probes[0].returncode is not None
    assert Path(os.environ["SOAPY_TEST_STARTED"]).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("sdr_type", ["soapysdrremote", "soapysdrlocal"])
async def test_explicit_probe_reads_capabilities_despite_noisy_driver_output(
    monkeypatch, probes, sdr_type
):
    monkeypatch.setenv("SOAPY_TEST_MODE", "noisy")
    result = await probe_soapy_parameters({"type": sdr_type, "driver": "mock", "serial": "ABC"})
    assert result["antennas"] == {"rx": ["RX"], "tx": ["TX"]}
    assert result["sample_rate_values"] == [1000000.0]
    assert "sample_rate_ranges" not in result["capabilities"]
    assert len(probes) == 1
    assert probes[0].returncode == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("sdr_type", ["soapysdrremote", "soapysdrlocal"])
@pytest.mark.parametrize("driver, top", [("hackrf", 51.0), ("mock", 99.0), (None, 99.0)])
async def test_the_hackrf_overall_gain_is_offered_only_below_the_amp(
    monkeypatch, probes, sdr_type, driver, top
):
    monkeypatch.setenv("SOAPY_TEST_MODE", "gains")
    monkeypatch.setenv("SOAPY_TEST_GAINS", json.dumps({"": [0, 116, 0]}))

    result = await probe_soapy_parameters({"type": sdr_type, "driver": driver, "serial": "ABC"})

    assert result["gain_values"] == [float(value) for value in range(int(top) + 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("sdr_type", ["soapysdrremote", "soapysdrlocal"])
async def test_the_limesdr_stages_offer_the_values_the_chip_takes(monkeypatch, probes, sdr_type):
    gains = {"": [-12, 61, 0], "TIA": [0, 12, 0], "LNA": [0, 30, 0], "PGA": [-12, 19, 0]}
    monkeypatch.setenv("SOAPY_TEST_MODE", "gains")
    monkeypatch.setenv("SOAPY_TEST_GAINS", json.dumps(gains))

    result = await probe_soapy_parameters({"type": sdr_type, "driver": "lime", "serial": "ABC"})

    ranges = result["capabilities"]["gain_ranges"]["rx"]
    assert ranges["TIA"]["values"] == [0.0, 9.0, 12.0]
    assert ranges["LNA"]["values"] == [0, 3, 6, 9, 12, 15, 18, 21, 24, 25, 26, 27, 28, 29, 30]
    assert "values" not in ranges["PGA"]


@pytest.mark.asyncio
async def test_remote_parameter_probe_avoids_local_device_discovery(monkeypatch, probes, tmp_path):
    arguments = tmp_path / "device-args.json"
    monkeypatch.setenv("SOAPY_TEST_MODE", "remote-only")
    monkeypatch.setenv("SOAPY_TEST_DEVICE_ARGS", str(arguments))

    result = await probe_soapy_parameters(
        {
            "type": "soapysdrremote",
            "host": "radio.example",
            "port": 55132,
            "driver": "uhd",
            "serial": "ABC",
        }
    )

    assert result["sample_rate_values"] == [1000000.0]
    assert json.loads(arguments.read_text()) == {
        "driver": "remote",
        "remote": "tcp://radio.example:55132",
        "remote:driver": "uhd",
        "serial": "ABC",
    }
    assert len(probes) == 1
    assert probes[0].returncode == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["enumerate-timeout", "antenna-timeout"])
async def test_cancellation_reaps_probe_before_returning(monkeypatch, probes, mode):
    monkeypatch.setenv("SOAPY_TEST_MODE", mode)
    if mode == "enumerate-timeout":
        operation = browser.query_sdrs_with_python_module("127.0.0.1", 55132, timeout=60)
    else:
        operation = probe_soapy_parameters({"type": "soapysdrremote", "driver": "mock"}, timeout=60)
    task = asyncio.create_task(operation)
    try:

        async def wait_for_native_call():
            while not Path(os.environ["SOAPY_TEST_STARTED"]).exists():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_for_native_call(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)

    assert len(probes) == 1
    assert probes[0].returncode is not None


@pytest.mark.asyncio
async def test_native_enumeration_error_retains_detail(monkeypatch, probes):
    monkeypatch.setenv("SOAPY_TEST_MODE", "enumerate-error")

    devices, status = await browser.query_sdrs_with_python_module("127.0.0.1", 55132)

    assert devices == []
    assert "native enumeration failed" in status
    assert len(probes) == 1
    assert probes[0].returncode != 0


def test_timed_out_discovery_worker_completes_and_exits(monkeypatch, probes):
    monkeypatch.setenv("SOAPY_TEST_MODE", "enumerate-timeout")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import asyncio
                from hardware import soapysdrbrowser as browser
                from tasks import manager as taskmodule
                from tasks.soapysdrdiscovery import soapysdr_quick_refresh_task

                async def reachable(*args):
                    return True

                query = browser.query_sdrs_with_python_module
                async def short_query(ip, port):
                    return await query(ip, port, timeout=1)

                browser.try_simple_socket_connection = reachable
                browser.query_sdrs_with_python_module = short_query
                browser.discovered_servers['test'] = {
                    'ip': '127.0.0.1', 'port': 55132, 'status': 'active'
                }
                taskmodule.WORKER_EXIT_TIMEOUT_SECONDS = 0.2

                class Socket:
                    async def emit(self, *args):
                        pass

                async def run():
                    manager = taskmodule.BackgroundTaskManager(Socket())
                    try:
                        task_id = await manager.start_task(soapysdr_quick_refresh_task)
                        info = manager.tasks[task_id]
                        await asyncio.wait_for(manager._monitor_tasks[task_id], timeout=5)
                        assert info.status == taskmodule.TaskStatus.COMPLETED
                        assert info.return_code == 0
                        assert not info.process.is_alive()
                    finally:
                        await manager.shutdown()

                asyncio.run(run())
                """
            ),
        ],
        capture_output=True,
        text=True,
        timeout=12,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["discovery", "refresh"])
async def test_sigterm_reaps_probes_before_discovery_worker_exits(monkeypatch, probes, operation):
    monkeypatch.setenv("SOAPY_TEST_MODE", "enumerate-timeout")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        textwrap.dedent(
            """
            import asyncio
            import sys
            from hardware import soapysdrbrowser as browser
            from tasks.soapysdrdiscovery import (
                soapysdr_discovery_task, soapysdr_quick_refresh_task
            )

            class Zeroconf:
                def __init__(self):
                    self.zeroconf = self
                async def async_close(self):
                    pass

            class ServiceBrowser:
                def __init__(self, *args, **kwargs):
                    task = asyncio.create_task(
                        browser.query_sdrs_with_python_module('127.0.0.1', 55132, timeout=60)
                    )
                    browser._service_event_tasks.add(task)
                async def async_cancel(self):
                    pass

            async def reachable(*args):
                return True

            browser.AsyncZeroconf = Zeroconf
            browser.AsyncServiceBrowser = ServiceBrowser
            browser.try_simple_socket_connection = reachable
            browser.discovered_servers['test'] = {
                'ip': '127.0.0.1', 'port': 55132, 'status': 'active'
            }
            if sys.argv[1] == 'discovery':
                result = soapysdr_discovery_task()
            else:
                result = soapysdr_quick_refresh_task()
            assert result['status'] == 'interrupted', result
            """
        ),
        operation,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def wait_for_probe():
        while not Path(os.environ["SOAPY_TEST_STARTED"]).exists():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait_for_probe(), timeout=5)
    native_pid = int(Path(os.environ["SOAPY_TEST_STARTED"]).read_text())
    process.terminate()
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=5)

    assert process.returncode == 0, stdout.decode() + stderr.decode()
    with pytest.raises(ProcessLookupError):
        os.kill(native_pid, 0)
