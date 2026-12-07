import importlib
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "module_name,function_name,config,expected_context,native_error",
    [
        (
            "workers.soapysdrlocalworker",
            "soapysdr_local_worker_process",
            {"sdr_id": "local", "client_id": "viewer", "driver": "rtlsdr", "serial_number": "ABC"},
            "driver=rtlsdr, serial=ABC",
            RuntimeError("No matching devices found"),
        ),
        (
            "workers.soapysdrremoteworker",
            "soapysdr_remote_worker_process",
            {
                "sdr_id": "remote",
                "client_id": "viewer",
                "host": "radio.local",
                "port": 55132,
                "driver": "rtlsdr",
                "serial_number": "ABC",
            },
            "endpoint=radio.local:55132, driver=rtlsdr, serial=ABC",
            ConnectionRefusedError("Connection refused"),
        ),
    ],
)
def test_soapy_worker_open_failure_preserves_native_text_and_device_context(
    monkeypatch, module_name, function_name, config, expected_context, native_error
):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module(module_name)

    def fail_open(_args):
        raise native_error

    monkeypatch.setattr(worker, "SoapySDR", SimpleNamespace(Device=fail_open))
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    config_queue = queue.Queue()
    config_queue.put(config)
    data_queue = queue.Queue()

    getattr(worker, function_name)(config_queue, data_queue, threading.Event())

    error = data_queue.get_nowait()
    assert error["type"] == "error"
    assert expected_context in error["message"]
    assert f"{type(native_error).__name__}: {native_error}" in error["message"]


@pytest.mark.parametrize(
    "module_name,function_name,details,expected_context",
    [
        (
            "hardware.soapysdrlocalprobe",
            "probe_local_soapy_sdr",
            {"driver": "rtlsdr", "serial": "ABC"},
            "driver=rtlsdr, serial=ABC",
        ),
        (
            "hardware.soapysdrremoteprobe",
            "probe_remote_soapy_sdr",
            {"host": "radio.local", "port": 55132, "driver": "rtlsdr", "serial": "ABC"},
            "endpoint=radio.local:55132, driver=rtlsdr, serial=ABC",
        ),
    ],
)
def test_soapy_probe_error_returns_device_context(
    monkeypatch, module_name, function_name, details, expected_context
):
    pytest.importorskip("SoapySDR")
    probe = importlib.import_module(module_name)

    def fail_open(_args):
        raise RuntimeError("No matching devices found")

    monkeypatch.setattr(probe, "SoapySDR", SimpleNamespace(Device=fail_open))

    reply = getattr(probe, function_name)(details)

    assert reply["success"] is False
    assert expected_context in reply["error"]
    assert "RuntimeError: No matching devices found" in reply["error"]


def test_local_worker_applies_configuration_while_every_read_fails(monkeypatch):
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module("workers.soapysdrlocalworker")
    stopped = threading.Event()
    configs, messages = queue.Queue(), queue.Queue()
    reads = []

    def read(*_args, **_kwargs):
        reads.append(1)
        if len(reads) == 1:
            # Arrives after streaming began, so only the outer loop can apply it.
            configs.put({"center_freq": 1089e6, "config_revision": 1})
        if len(reads) >= 40:
            # Bound the test: a worker stuck in the read loop must fail, not hang.
            stopped.set()
        return SimpleNamespace(ret=-1)  # SOAPY_SDR_TIMEOUT on every read

    receiver = Mock()
    receiver.rate = 2e6
    receiver.setSampleRate = lambda _direction, _channel, rate: setattr(receiver, "rate", rate)
    receiver.getSampleRate = lambda *_args: receiver.rate
    receiver.getDriverKey = lambda: "rtlsdr"
    receiver.getHardwareKey = lambda: "R820T"
    receiver.getSettingInfo = lambda: []
    receiver.getFrequency = lambda *_args: 1090e6
    receiver.getGain = lambda *_args: 20
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.setupStream = Mock(return_value=object())
    receiver.readStream = read
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "TIMEOUT")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    configs.put({"sdr_id": "radio", "driver": "rtlsdr", "sample_rate": 2e6})

    worker.soapysdr_local_worker_process(configs, messages, stopped)

    applied = [item for item in messages.queue if item["type"] == "config-applied"]
    assert [item["config_revision"] for item in applied] == [1]
