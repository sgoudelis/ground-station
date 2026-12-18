"""Tests for the stream resampler in demodulators/dsp.py."""

import numpy as np
import pytest
from scipy import signal

from demodulators.dsp import StreamResampler

# Chunk lengths: empty, shorter than the down factor, and longer than the filter.
CHUNKS = [0, 1, 2, 30, 607, 0, 4097, 3, 10_000, 1_000_000]

# The input and output rates the ADS-B, radiosonde and SSTV decoders resample between.
RATES = [
    (20_000_000, 2_400_000),
    (2_400_000, 48_000),
    (213_333.33333333334, 44_100),
    (44_100, 48_000),
]


def noise(count, seed=1):
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def resample_in_chunks(resampler, samples):
    pieces, start = [], 0
    for length in CHUNKS:
        pieces.append(resampler.process(samples[start : start + length]))
        start += length
    return np.concatenate(pieces)


@pytest.mark.parametrize("input_rate, output_rate", RATES)
def test_resampling_in_chunks_matches_filtering_the_whole_stream(input_rate, output_rate):
    samples = noise(40_000)
    resampler = StreamResampler(input_rate, output_rate)

    resampled = resample_in_chunks(resampler, samples)

    up, down = resampler.up, resampler.down
    assert up / down == pytest.approx(output_rate / input_rate, rel=1e-4)
    # Every output sample whose position falls inside the input so far is given out.
    expected = signal.upfirdn(resampler.taps, samples, up=up, down=down)
    np.testing.assert_allclose(resampled, expected[: -(-len(samples) * up // down)], atol=1e-6)


@pytest.mark.parametrize("input_rate, output_rate", RATES)
def test_a_constant_keeps_its_level(input_rate, output_rate):
    resampler = StreamResampler(input_rate, output_rate)

    resampled = resample_in_chunks(resampler, np.ones(40_000, dtype=np.complex64))

    # Once the filter is full, every output phase gives the input level back.
    settled = resampled[len(resampler.taps) // resampler.down + 1 :]
    np.testing.assert_allclose(settled, 1.0, atol=1e-3)


def test_equal_rates_return_the_samples():
    samples = noise(5_000)
    resampler = StreamResampler(2_400_000, 2_400_000)

    resampled = resample_in_chunks(resampler, samples)

    np.testing.assert_array_equal(resampler.taps, [1.0])
    np.testing.assert_allclose(resampled, samples)


def test_an_empty_chunk_gives_no_samples_without_filtering(monkeypatch):
    resampler = StreamResampler(2_400_000, 48_000)
    resampler.process(noise(1_000))

    def no_filtering(*args, **kwargs):
        raise AssertionError("an empty chunk was filtered")

    monkeypatch.setattr(signal, "upfirdn", no_filtering)

    assert len(resampler.process(np.zeros(0, dtype=np.complex64))) == 0
