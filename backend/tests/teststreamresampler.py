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


def refuse(*args, **kwargs):
    raise AssertionError("not expected for these rates")


def test_the_filter_bank_gives_the_output_of_upfirdn_for_any_taps():
    samples = noise(10_000)
    resampler = StreamResampler(5_000_000, 2_400_000)
    resampler.taps = np.random.default_rng(2).standard_normal(len(resampler.taps))
    resampler.bank = resampler._filter_bank()

    resampled = resampler.process(samples)

    expected = signal.upfirdn(resampler.taps, samples, up=resampler.up, down=resampler.down)
    expected = expected[: len(resampled)]
    np.testing.assert_allclose(resampled, expected, rtol=0, atol=2e-6 * np.max(np.abs(expected)))


# Receiver rates and the rates the decoders resample them to.
@pytest.mark.parametrize(
    "input_rate, output_rate",
    [
        (2_560_000, 2_400_000),
        (5_000_000, 2_400_000),
        (10_000_000, 2_400_000),
        (12_500_000, 2_400_000),
        (20_000_000, 2_400_000),
        (30_720_000, 2_400_000),
        (2_048_000, 48_000),
        (20_000_000, 48_000),
        (2_400_000, 96_000),
    ],
)
def test_wide_input_is_resampled_with_the_filter_bank(monkeypatch, input_rate, output_rate):
    samples = noise(150_000)
    resampler = StreamResampler(input_rate, output_rate)
    up, down = resampler.up, resampler.down
    expected = signal.upfirdn(resampler.taps, samples, up=up, down=down)
    monkeypatch.setattr(signal, "upfirdn", refuse)

    resampled = resample_in_chunks(resampler, samples)

    expected = expected[: -(-len(samples) * up // down)]
    np.testing.assert_allclose(resampled, expected, rtol=0, atol=2e-6 * np.max(np.abs(expected)))


@pytest.mark.parametrize(
    "input_rate, output_rate, uses_the_bank",
    [
        (2_400_000, 1_200_000, True),
        (1_200_000, 2_400_000, False),  # Every input sample would be a block of its own.
        (65_000, 32_000, True),
        (65_000, 33_000, False),  # One output sample too many in a block.
        (16_384_000, 1_000, True),
        (16_385_000, 1_000, False),  # One input sample too many in a block.
    ],
)
def test_the_filter_bank_is_used_where_it_is_faster(input_rate, output_rate, uses_the_bank):
    assert (StreamResampler(input_rate, output_rate).bank is not None) == uses_the_bank


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("output_rate", [44_000, 44_100])  # With the filter bank, and without.
@pytest.mark.parametrize("dtype", [np.float32, np.float64, np.complex64, np.complex128])
def test_the_output_is_real_for_real_input_and_has_double_precision(output_rate, dtype):
    samples = noise(20_000).real.astype(dtype)
    resampler = StreamResampler(88_000, output_rate)

    resampled = np.concatenate([resampler.process(samples), resampler.process(samples)])

    assert resampled.dtype == np.result_type(dtype, np.float64)
    whole = np.concatenate([samples, samples])
    expected = signal.upfirdn(resampler.taps, whole, up=resampler.up, down=resampler.down)
    np.testing.assert_allclose(resampled, expected[: len(resampled)], rtol=0, atol=1e-6)
