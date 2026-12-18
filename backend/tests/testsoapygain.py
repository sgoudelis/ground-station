"""A running receiver must have the gain that the same settings give after a restart."""

import importlib
import logging
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hardware.receiver import read_soapy_receiver
from hardware.soapygain import (
    activate_with_gain,
    add_stage_values,
    apply_gain,
    overall_gain_values,
    read_gain_settings,
)

RX = 0
CHOSEN = {"gains": {"IFGR": 40, "RFGR": 5}}
WORKERS = [
    ("workers.soapysdrlocalworker", "soapysdr_local_worker_process"),
    ("workers.soapysdrremoteworker", "soapysdr_remote_worker_process"),
]
both_workers = pytest.mark.parametrize("module_name, function_name", WORKERS)
logger = logging.getLogger(__name__)


class FakeRsp:
    """Gain handling of SoapySDRPlay3 and of SoapySDR, which spreads an overall gain."""

    RANGES = {"IFGR": (20, 59), "RFGR": (0, 9)}

    def __init__(self):
        self.values, self.agc = {"IFGR": 50, "RFGR": 0}, True
        self.frequency = 0.0
        self.history = []

    def listGains(self, _direction, _channel):
        return list(self.RANGES)

    def setGainMode(self, _direction, _channel, enabled):
        self.agc = enabled

    def setGain(self, direction, channel, *args):
        if len(args) == 2:
            name, value = args
            # The driver refuses a manual IF gain while its AGC runs.
            if name == "RFGR" or not self.agc:
                self.values[name] = int(value)
                self.history.append(dict(self.values))
            return
        gain = args[0]
        for name, (low, high) in self.RANGES.items():
            self.setGain(direction, channel, name, min(gain, high - low) + low)
            gain -= self.values[name] - low

    def activateStream(self, _stream):
        """An RSP1A has LNA state 9 only below 1 GHz and does not start without it."""
        return -5 if self.frequency > 1e9 and self.values["RFGR"] > 8 else 0

    def getGain(self, _direction, _channel, name=None):
        if name is not None:
            return self.values[name]
        return float(sum(value - self.RANGES[key][0] for key, value in self.values.items()))


class FakeHackRf:
    """Gain handling of SoapyHackRF: an overall gain above 51 dB switches the RF amp on."""

    def __init__(self):
        self.values = {"LNA": 16, "AMP": 0, "VGA": 16}
        self.frequency = 0.0
        self.history = []

    def listGains(self, _direction, _channel):
        return list(self.values)

    def setGainMode(self, _direction, _channel, _enabled):
        pass

    def setGain(self, _direction, _channel, *args):
        if len(args) == 2:
            name, value = args
            self.values[name] = (14 if value > 0 else 0) if name == "AMP" else int(value)
        else:
            # The driver's split up to 65 dB.
            gain = int(args[0])
            amp = 14 if gain > 51 else 0
            vga = ((gain - amp) // 3) & ~1
            self.values = {"LNA": gain - amp - vga, "AMP": amp, "VGA": vga}
        self.history.append(dict(self.values))

    def activateStream(self, _stream):
        return 0

    def getGain(self, _direction, _channel, name=None):
        return self.values[name] if name is not None else float(sum(self.values.values()))


def _settings(agc, gain, sdr_settings):
    return read_gain_settings({"soapy_agc": agc, "gain": gain, "sdr_settings": sdr_settings}, 0)


def _run(monkeypatch, module_name, function_name, initial, *updates, device=None):
    """Run a worker, apply the updates one after the other and return the device and messages."""
    pytest.importorskip("SoapySDR")
    worker = importlib.import_module(module_name)
    configs, messages, stopped = queue.Queue(), queue.Queue(), threading.Event()
    rsp, pending, reads = device or FakeRsp(), list(updates), []
    receiver = Mock()
    for name in ("listGains", "setGainMode", "setGain", "getGain", "activateStream"):
        setattr(receiver, name, getattr(rsp, name))

    def read(*_args, **_kwargs):
        reads.append(1)
        applied = [item for item in messages.queue if item["type"] == "config-applied"]
        if len(applied) == len(updates) - len(pending):
            if pending:
                configs.put({**pending.pop(0), "config_revision": len(updates) - len(pending)})
            else:
                stopped.set()
        if len(reads) > 5000:
            # Bound the test: an update that is never applied must fail, not hang.
            stopped.set()
        return SimpleNamespace(ret=-1)  # SOAPY_SDR_TIMEOUT on every read

    receiver.readStream = read
    receiver.getSampleRate = lambda *_args: 2e6
    receiver.setFrequency = lambda _d, _c, value: setattr(rsp, "frequency", value)
    receiver.getFrequency = lambda *_args: rsp.frequency
    receiver.getFrequencyRange = lambda *_args: []
    receiver.getDriverKey = lambda: "sdrplay"
    receiver.getHardwareKey = lambda: "RSP1A"
    receiver.getSettingInfo = lambda: []
    receiver.hasDCOffsetMode = lambda *_args: False
    receiver.listBandwidths = lambda *_args: []
    receiver.getBandwidth = lambda *_args: 0
    receiver.getStreamMTU = lambda _stream: 1024
    soapy = SimpleNamespace(Device=lambda _args: receiver, errToStr=lambda _code: "TIMEOUT")
    monkeypatch.setattr(worker, "SoapySDR", soapy)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(worker, "get_supported_sample_rates", lambda *_args: [])
    configs.put(
        {
            "sdr_id": "radio",
            "driver": "sdrplay",
            "host": "sdr.example",
            "sample_rate": 2e6,
            "center_freq": 100e6,
            **initial,
        }
    )

    getattr(worker, function_name)(configs, messages, stopped)

    received = list(messages.queue)
    assert not [item for item in received if item["type"] in ("error", "config-failed")]
    assert len([item for item in received if item["type"] == "config-applied"]) == len(updates)
    return rsp, received


@both_workers
@pytest.mark.parametrize(
    "updates, expected",
    [
        # Also what the page sent when it took over a running receiver.
        ([{"gain": 25}], {"IFGR": 40, "RFGR": 5}),
        ([{"soapy_agc": True}, {"soapy_agc": False}], {"IFGR": 40, "RFGR": 5}),
        ([{"sdr_settings": {"gains": {"IFGR": 30, "RFGR": 2}}}], {"IFGR": 30, "RFGR": 2}),
        # An element set back to "not configured" follows the overall gain again.
        ([{"sdr_settings": {"gains": {"IFGR": None, "RFGR": 5}}}], {"IFGR": 50, "RFGR": 5}),
        ([{"sdr_settings": {}}, {"gain": 45}], {"IFGR": 59, "RFGR": 6}),
        ([{"sdr_settings": {}}, {"gain": 45}, {"gain": 30}], {"IFGR": 50, "RFGR": 0}),
    ],
)
def test_a_live_change_gives_the_same_gain_as_a_restart(
    monkeypatch, module_name, function_name, updates, expected
):
    initial = {"gain": 30, "soapy_agc": False, "sdr_settings": CHOSEN}

    live, _ = _run(monkeypatch, module_name, function_name, initial, *updates)
    merged = {key: value for update in [initial, *updates] for key, value in update.items()}
    restarted, _ = _run(monkeypatch, module_name, function_name, merged)

    assert live.values == expected
    assert restarted.values == expected


@both_workers
def test_changing_the_overall_gain_never_moves_chosen_elements(
    monkeypatch, module_name, function_name
):
    initial = {"gain": 30, "sdr_settings": CHOSEN}

    rsp, _ = _run(monkeypatch, module_name, function_name, initial, {"gain": 10}, {"gain": 45})

    # Setting the overall gain first would be heard as a short jump in level.
    assert rsp.history[:2] == [{"IFGR": 40, "RFGR": 0}, {"IFGR": 40, "RFGR": 5}]
    assert all(values == {"IFGR": 40, "RFGR": 5} for values in rsp.history[2:])


@both_workers
@pytest.mark.parametrize("updates", [({"channel": 1},), ({}, {"center_freq": 101e6})])
def test_a_restarted_stream_never_returns_to_the_gain_before(
    monkeypatch, module_name, function_name, updates
):
    initial = {"gain": 30, "sdr_settings": CHOSEN}
    changed = {**updates[0], "sdr_settings": {"gains": {"IFGR": 30, "RFGR": 2}}}

    rsp, _ = _run(monkeypatch, module_name, function_name, initial, changed, *updates[1:])

    since_change = rsp.history[rsp.history.index({"IFGR": 30, "RFGR": 2}) :]
    assert all(values == {"IFGR": 30, "RFGR": 2} for values in since_change)


@both_workers
def test_other_drivers_start_with_the_chosen_gain(monkeypatch, module_name, function_name):
    initial = {"driver": "other", "gain": 30, "sdr_settings": CHOSEN}

    rsp, _ = _run(monkeypatch, module_name, function_name, initial)

    assert rsp.values == {"IFGR": 40, "RFGR": 5}
    assert len(rsp.history) == 2


@both_workers
def test_an_update_without_gain_settings_leaves_the_gain_alone(
    monkeypatch, module_name, function_name
):
    initial = {"gain": 30, "sdr_settings": CHOSEN}

    started, _ = _run(monkeypatch, module_name, function_name, initial)
    live, _ = _run(monkeypatch, module_name, function_name, initial, {"fft_averaging": 8})

    assert live.history == started.history


@both_workers
def test_sdrplay_lna_state_applies_while_the_agc_runs(monkeypatch, module_name, function_name):
    initial = {"gain": 30, "soapy_agc": True, "sdr_settings": CHOSEN}
    changed = {"sdr_settings": {"gains": {"IFGR": 40, "RFGR": 9}}}

    started, _ = _run(monkeypatch, module_name, function_name, initial)
    live, _ = _run(monkeypatch, module_name, function_name, initial, changed)

    assert started.agc is True
    assert started.values == {"IFGR": 50, "RFGR": 5}
    assert live.values == {"IFGR": 50, "RFGR": 9}


@both_workers
def test_the_receiver_status_reports_each_gain_element(monkeypatch, module_name, function_name):
    changed = {"sdr_settings": {"gains": {"IFGR": 30, "RFGR": 2}}}

    _, messages = _run(
        monkeypatch, module_name, function_name, {"gain": 30, "sdr_settings": CHOSEN}, changed
    )

    reported = [item["status"]["gains"] for item in messages if item["type"] == "receiver"]
    assert reported == [{"IFGR": 40.0, "RFGR": 5.0}, {"IFGR": 30.0, "RFGR": 2.0}]


@both_workers
@pytest.mark.parametrize("enabled", [True, False])
def test_the_agc_can_be_switched_while_receiving(monkeypatch, module_name, function_name, enabled):
    initial = {"gain": 30, "soapy_agc": not enabled}

    rsp, _ = _run(monkeypatch, module_name, function_name, initial, {"soapy_agc": enabled})

    assert rsp.agc is enabled


def test_the_sdrplay_driver_name_is_recognized_in_any_case():
    rsp = FakeRsp()
    rsp.frequency = 1575e6
    settings = _settings(True, 30, {"gains": {"RFGR": 9}})

    assert activate_with_gain(rsp, "rx", RX, 0, "SDRplay", settings, logger) == 0
    assert rsp.values["RFGR"] == 8

    apply_gain(rsp, RX, 0, "SDRplay", _settings(True, 30, CHOSEN), logger)

    assert rsp.values == {"IFGR": 50, "RFGR": 5}


def _lna_states(messages):
    return [item["status"]["gains"]["RFGR"] for item in messages if item["type"] == "receiver"]


@both_workers
@pytest.mark.parametrize("agc", [True, False])
def test_the_lna_state_steps_down_only_in_bands_without_it(
    monkeypatch, module_name, function_name, agc
):
    initial = {"gain": 30, "soapy_agc": agc, "sdr_settings": {"gains": {"RFGR": 9}}}
    above, below = {"center_freq": 1575e6}, {"center_freq": 98e6}

    started, first = _run(monkeypatch, module_name, function_name, {**initial, **above})
    retuned, messages = _run(monkeypatch, module_name, function_name, initial, above)
    returned, _ = _run(monkeypatch, module_name, function_name, initial, above, below)

    assert started.values["RFGR"] == retuned.values["RFGR"] == 8
    assert returned.values["RFGR"] == 9
    assert [_lna_states(first), _lna_states(messages)] == [[8.0], [9.0, 8.0]]


def test_a_start_that_fails_in_every_lna_state_reports_the_first_code():
    rsp = FakeRsp()
    codes = iter(range(-7, 0))
    rsp.activateStream = lambda _stream: next(codes)

    code = activate_with_gain(rsp, "rx", RX, 0, "sdrplay", _settings(False, 30, CHOSEN), logger)

    assert code == -7
    assert next(codes) == -1  # Tried with the states 5 to 0.


def test_other_drivers_start_without_another_gain_change():
    device = Mock()
    device.activateStream.return_value = -5

    code = activate_with_gain(device, "rx", RX, 0, "airspy", _settings(False, 30, CHOSEN), logger)

    assert code == -5
    assert [call[0] for call in device.method_calls] == ["activateStream"]


def test_other_drivers_keep_their_elements_to_the_agc():
    rsp = FakeRsp()

    apply_gain(rsp, RX, 0, "airspy", _settings(True, 30, CHOSEN), logger)

    assert rsp.agc is True
    assert rsp.history == []


@pytest.mark.parametrize("settings", [None, {}, {"gains": None}, {"gains": {"IFGR": None}}])
def test_without_chosen_elements_only_the_overall_gain_counts(settings):
    rsp = FakeRsp()

    apply_gain(rsp, RX, 0, "sdrplay", _settings(False, 45, settings), logger)

    assert _settings(False, 45, settings).elements == {}
    assert rsp.values == {"IFGR": 59, "RFGR": 6}


def test_a_device_without_elements_gets_the_overall_gain():
    device = Mock()
    device.listGains.return_value = []

    apply_gain(device, RX, 1, "other", _settings(False, 30, CHOSEN), logger)

    assert device.setGain.call_args_list[0].args == (RX, 1, 30)


def test_a_refused_element_does_not_stop_the_others(caplog):
    rsp = FakeRsp()
    accept = rsp.setGain

    def refuse_if_gain(direction, channel, *args):
        if args[0] == "IFGR":
            raise RuntimeError("out of range")
        accept(direction, channel, *args)

    rsp.setGain = refuse_if_gain
    with caplog.at_level(logging.WARNING):
        apply_gain(rsp, RX, 0, "sdrplay", _settings(False, 30, CHOSEN), logger)

    assert rsp.values["RFGR"] == 5
    assert "Failed to update gain element IFGR: out of range" in caplog.text


def test_a_non_finite_element_readback_is_reported_as_unknown():
    rsp = FakeRsp()
    rsp.values["IFGR"] = float("nan")

    status = read_soapy_receiver(rsp, RX, 0, logger)

    assert status["gains"] is None
    assert "non-finite" in status["errors"]["gains"]


@both_workers
@pytest.mark.parametrize(
    "gain, updates, expected",
    [
        # The driver would switch the amp on above 51.
        (60, [], {"LNA": 35, "AMP": 0, "VGA": 16}),
        (52, [], {"LNA": 35, "AMP": 0, "VGA": 16}),
        (51, [], {"LNA": 35, "AMP": 0, "VGA": 16}),
        (40, [{"gain": 60}], {"LNA": 35, "AMP": 0, "VGA": 16}),
        (40, [], {"LNA": 28, "AMP": 0, "VGA": 12}),
    ],
)
def test_the_hackrf_overall_gain_never_switches_the_amp_on(
    monkeypatch, module_name, function_name, gain, updates, expected
):
    initial = {"driver": "hackrf", "gain": gain}

    hackrf, _ = _run(
        monkeypatch, module_name, function_name, initial, *updates, device=FakeHackRf()
    )

    assert hackrf.values == expected
    assert [state["AMP"] for state in hackrf.history] == [0] * len(hackrf.history)


@both_workers
def test_the_hackrf_amp_follows_its_own_stage(monkeypatch, module_name, function_name):
    initial = {"driver": "hackrf", "gain": 60, "sdr_settings": {"gains": {"AMP": 14}}}

    hackrf, _ = _run(monkeypatch, module_name, function_name, initial, device=FakeHackRf())

    assert hackrf.values == {"LNA": 35, "AMP": 14, "VGA": 16}


@pytest.mark.parametrize("driver, expected", [("hackrf", 51), ("HackRF", 51), ("lime", 60)])
def test_only_the_hackrf_overall_gain_is_limited(driver, expected):
    sdr = Mock()
    sdr.listGains.return_value = ["LNA", "VGA"]

    apply_gain(sdr, RX, 0, driver, _settings(False, 60, {}), logger)

    sdr.setGain.assert_called_once_with(RX, 0, expected)


def test_the_hackrf_overall_gain_list_stops_below_the_amp():
    values = [float(value) for value in range(100)]

    assert overall_gain_values("hackrf", values) == values[:52]
    assert overall_gain_values("HackRF", values) == values[:52]
    assert overall_gain_values("lime", values) == values


def test_limesdr_stages_list_the_values_the_chip_takes():
    ranges = {
        "TIA": {"min": 0, "max": 12, "step": None},
        "PGA": {"min": -12, "max": 19, "step": None},
    }

    capabilities = add_stage_values("LIME", {"gain_ranges": {"rx": ranges}})

    listed = capabilities["gain_ranges"]["rx"]
    assert listed["TIA"] == {"min": 0, "max": 12, "step": None, "values": [0.0, 9.0, 12.0]}
    assert "values" not in listed["PGA"]
    # A stage the receiver did not report is not added.
    assert "LNA" not in listed


@pytest.mark.parametrize(
    "capabilities",
    [
        {},
        {"gain_ranges": None},
        {"gain_ranges": {"rx": None}},
        {"gain_ranges": {"rx": {"TIA": None}}},
    ],
)
def test_stage_values_need_a_reported_range(capabilities):
    assert add_stage_values("lime", capabilities) == capabilities


def test_other_drivers_get_no_stage_values():
    ranges = {"TIA": {"min": 0, "max": 12, "step": None}}

    capabilities = add_stage_values("hackrf", {"gain_ranges": {"rx": ranges}})

    assert capabilities == {"gain_ranges": {"rx": {"TIA": {"min": 0, "max": 12, "step": None}}}}
