"""Decoders that decimate raw IQ give the same samples however the stream is chunked.

A decimation filter that starts again on each chunk, and picks its kept samples from
the start of each chunk, puts a transient and a timing slip at every chunk boundary.
"""

import importlib
import queue

import numpy as np
import pytest
from scipy import signal

from pipeline.config.decoderconfigservice import DecoderConfigService

pytestmark = pytest.mark.unit

LENGTHS = [4097, 1, 30, 607, 10_000, 2048, 333]


def _decoder(module_name, class_name, config_name):
    module = importlib.import_module(module_name)
    return getattr(module, class_name)(
        queue.Queue(),
        queue.Queue(),
        "decimation-test",
        DecoderConfigService().get_config(config_name),
        vfo=1,
    )


def _packet_decoder(module_name, class_name, config_name):
    pytest.importorskip("gnuradio")  # Present in the container image.
    decoder = _decoder(module_name, class_name, config_name)
    rate, bandwidth, factor = 2_400_000, 20_000, 31
    # As the decoder's run loop sets it up.
    decoder.decimation_filter = decoder._design_decimation_filter(factor, bandwidth, rate)
    taps = signal.firwin(1001, bandwidth / 2, fs=rate)
    return lambda samples: decoder._decimate_iq(samples, factor), taps, factor


def fsk():
    return _packet_decoder("demodulators.fskdecoder", "FSKDecoder", "fsk")


def bpsk():
    return _packet_decoder("demodulators.bpskdecoder", "BPSKDecoder", "bpsk")


def aprs():
    pytest.importorskip("gnuradio")
    decoder = _decoder("demodulators.aprsdecoder", "APRSDecoder", "aprs")
    decoder._initialize_dsp(2_400_000, 144_000_000, {"center_freq": 144_390_000})
    taps = signal.firwin(1001, decoder.INTERNAL_RF_BANDWIDTH / 2, fs=2_400_000)
    return decoder._decimate_iq, taps, 50


def gnss():
    decoder = _decoder("demodulators.gnsssdrdecoder", "GNSSSdrDecoder", "gnss")
    decoder.gnss_sample_rate = 2_000_000
    decoder._configure_sample_rate_path(10_000_000, 2_000_000)
    taps = signal.firwin(101, 1_000_000, fs=10_000_000)
    return decoder._decimate_iq, taps, 5


@pytest.mark.parametrize("site", [fsk, bpsk, aprs, gnss], ids=lambda site: site.__name__)
def test_chunked_decimation_matches_filtering_the_whole_stream(site):
    decimate, taps, factor = site()
    samples = (
        np.random.default_rng(4).standard_normal((sum(LENGTHS), 2)).view(np.complex128)[:, 0]
    ).astype(np.complex64)
    expected = signal.lfilter(taps, 1, samples)[::factor]

    pieces, start = [], 0
    for length in LENGTHS:
        pieces.append(decimate(samples[start : start + length]))
        start += length
    decimated = np.concatenate(pieces)

    assert len(decimated) == len(expected)
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))
