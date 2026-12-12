# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Every demodulator and decoder shifts its VFO with one continuous oscillator.

A demodulator that restarts its oscillator on each chunk, or when the VFO retunes,
puts a phase step into the signal about nine times a second.
"""

import importlib
import queue
import time

import numpy as np
import pytest

from pipeline.config.decoderconfigservice import DecoderConfigService

pytestmark = pytest.mark.unit

RATE = 2_400_000
# VFO offset for each chunk: the SDR centre, a steady offset, a retune, the centre
# again, and back.
OFFSETS = [0.0, 25_000.0, 25_000.0, -40_000.0, 0.0, 0.0, 25_000.0]
LENGTHS = [1000, 4097, 607, 2048, 1500, 333, 4096]


def _thread_demodulator(module_name, class_name, **kwargs):
    module = importlib.import_module(module_name)
    demodulator = getattr(module, class_name)(
        queue.Queue(), queue.Queue(), "mixer-test", vfo_number=1, **kwargs
    )
    return lambda samples, offset: demodulator._frequency_translate(samples, offset, RATE)


def fm():
    return _thread_demodulator("demodulators.fmdemodulator", "FMDemodulator")


def am():
    return _thread_demodulator("demodulators.amdemodulator", "AMDemodulator")


def ssb():
    return _thread_demodulator("demodulators.ssbdemodulator", "SSBDemodulator", mode="usb")


def fm_stereo():
    return _thread_demodulator("demodulators.fmstereodemodulator", "FMStereoDemodulator")


def sstv():
    module = importlib.import_module("demodulators.sstvdecoder")
    decoder = module.SSTVDecoder.__new__(module.SSTVDecoder)
    decoder._reset_stream()
    return lambda samples, offset: decoder._frequency_translate(samples, offset, RATE)


def _process_decoder(module_name, class_name, config_name):
    pytest.importorskip("gnuradio")  # Present in the container image.
    module = importlib.import_module(module_name)
    decoder = getattr(module, class_name)(
        queue.Queue(),
        queue.Queue(),
        "mixer-test",
        DecoderConfigService().get_config(config_name),
        vfo=1,
    )
    return decoder


def aprs():
    decoder = _process_decoder("demodulators.aprsdecoder", "APRSDecoder", "aprs")
    return lambda samples, offset: decoder._frequency_translate(samples, offset, RATE)


def fsk():
    decoder = _process_decoder("demodulators.fskdecoder", "FSKDecoder", "fsk")
    return lambda samples, offset: decoder._frequency_translate(samples, offset, RATE)


def bpsk():
    decoder = _process_decoder("demodulators.bpskdecoder", "BPSKDecoder", "bpsk")
    return lambda samples, offset: decoder._frequency_translate(samples, offset, RATE)


def geoscan():
    decoder = _process_decoder("demodulators.geoscanimage", "GeoscanImageDecoder", "geoscanimage")
    decoder.sdr_sample_rate = RATE
    decoder.decimation = 1  # Look at the shift alone.
    return decoder._translate_and_decimate


SITES = [fm, am, ssb, fm_stereo, sstv, aprs, fsk, bpsk, geoscan]


@pytest.mark.parametrize("site", SITES, ids=lambda site: site.__name__)
def test_vfo_shift_is_one_continuous_oscillator(site):
    translate = site()

    # With an input of ones, the output is the oscillator itself.
    outputs, expected, phase = [], [], 0.0
    for offset, count in zip(OFFSETS, LENGTHS):
        outputs.append(translate(np.ones(count, dtype=np.complex64), offset))
        step = -2 * np.pi * offset / RATE
        expected.append(np.exp(1j * (phase + step * np.arange(count))))
        phase += step * count

    np.testing.assert_allclose(np.concatenate(outputs), np.concatenate(expected), atol=1e-5)


def test_fm_restarts_its_oscillator_when_the_filters_are_rebuilt():
    from demodulators.fmdemodulator import FMDemodulator
    from vfos.state import VFOManager

    session_id = "mixer-test-fm-reconfigure"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id, 1, center_freq=100_025_000, bandwidth=12500, modulation="fm", active=True
    )
    iq_queue: queue.Queue = queue.Queue()
    demodulator = FMDemodulator(iq_queue, queue.Queue(), session_id, vfo_number=1)
    count = 50_000
    chunk = {
        "samples": np.ones(count, dtype=np.complex64),
        "center_freq": 100_000_000,
        "sample_rate": RATE,
    }

    def process(expected_chunks):
        iq_queue.put(chunk)
        deadline = time.monotonic() + 10
        while demodulator.stats["iq_chunks_in"] < expected_chunks and time.monotonic() < deadline:
            time.sleep(0.005)
        while not iq_queue.empty() and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(0.2)  # Let the chunk finish.

    try:
        demodulator.start()
        process(1)
        process(2)
        # A new bandwidth rebuilds the filters, and the oscillator starts again.
        manager.update_vfo_state(session_id, 1, bandwidth=15000)
        process(3)
    finally:
        demodulator.stop()
        demodulator.join(timeout=5)
        manager._session_vfo_states.pop(session_id, None)

    step = -2 * np.pi * 25_000 / RATE
    assert demodulator.mixer.phase == pytest.approx((step * count) % (2 * np.pi), abs=1e-6)


def test_geoscan_passes_samples_through_at_the_centre_before_the_rate_is_known():
    decoder = _process_decoder("demodulators.geoscanimage", "GeoscanImageDecoder", "geoscanimage")
    decoder.decimation = 1
    samples = np.full(100, 0.5 + 0.5j, dtype=np.complex64)

    np.testing.assert_array_equal(decoder._translate_and_decimate(samples, 0.0), samples)


def test_adsb_channel_moves_its_offset_to_the_centre():
    pytest.importorskip("rtlsdr")  # The ADS-B module imports it. Present in the image.
    from demodulators.adsbdecoder import AdsbChannel

    input_rate, offset = 3_200_000, 100_000
    times = np.arange(32_000) / input_rate
    # A tone 10 kHz above the VFO.
    tone = np.exp(2j * np.pi * (offset + 10_000) * times).astype(np.complex64)
    channel = AdsbChannel(input_rate, offset)

    output = np.frombuffer(channel.process(tone), "<i2").astype(np.float32).view(np.complex64)
    steady = output[1000:]
    frequency = np.angle(np.vdot(steady[:-1], steady[1:])) * 2_400_000 / (2 * np.pi)

    assert frequency == pytest.approx(10_000, abs=50)


def test_aprs_restarts_its_oscillator_when_the_dsp_is_rebuilt():
    decoder = _process_decoder("demodulators.aprsdecoder", "APRSDecoder", "aprs")
    decoder.mixer.shift(np.ones(777, dtype=np.complex64), 25_000.0, RATE)

    decoder._initialize_dsp(RATE, 144_000_000, {"center_freq": 144_390_000})

    assert decoder.mixer.phase == 0.0


def test_lora_restarts_its_oscillator_with_a_new_stream():
    pytest.importorskip("gnuradio")
    from demodulators.loradecoder import LoRaDecoder

    config = DecoderConfigService().get_config("lora")
    decoder = LoRaDecoder(queue.Queue(), queue.Queue(), "mixer-test", config, vfo=1)
    decoder.mixer.shift(np.ones(777, dtype=np.complex64), 25_000.0, RATE)

    decoder._reset_stream()

    assert decoder.mixer.phase == 0.0
