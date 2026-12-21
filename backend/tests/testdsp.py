# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import ast
import os
import subprocess
import sys
import tracemalloc
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

import demodulators.dsp
from demodulators.dsp import (
    Decimator,
    FilterBank,
    IIRDecimator,
    Mixer,
    StreamResampler,
    anti_alias_taps,
)

pytestmark = pytest.mark.unit

RATE = 2_400_000


def noise(count, seed=1):
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def exact_shift(samples, phase, step):
    return samples * np.exp(1j * (phase + step * np.arange(len(samples))))


@pytest.mark.parametrize("frequency", [123_456.7, -350_000.0, 1.5])
def test_shift_matches_the_exact_oscillator_across_chunks(frequency):
    mixer = Mixer()
    step = 2 * np.pi * frequency / RATE
    phase = 0.0
    # Lengths that are not whole blocks, a single sample, and several blocks.
    for count in [4097, 1, 607, 3 * Mixer.BLOCK, 262144]:
        samples = noise(count, count)
        shifted = mixer.shift(samples, frequency, RATE)
        expected = exact_shift(samples, phase, step)
        phase = (phase + step * count) % (2 * np.pi)

        assert shifted.dtype == np.complex64
        assert np.max(np.abs(shifted - expected)) < 1e-6 * np.max(np.abs(expected))
        assert mixer.phase == pytest.approx(phase, abs=1e-9)


def test_the_step_table_is_kept_while_the_frequency_stays_the_same():
    mixer = Mixer()
    mixer.shift(noise(100), 5000.0, RATE)
    table = mixer._steps
    mixer.shift(noise(100), 5000.0, RATE)

    assert mixer._steps is table


def test_the_phase_carries_on_when_the_frequency_changes():
    mixer = Mixer()
    ones = np.ones(5000, dtype=np.complex64)
    first = mixer.shift(ones, 1000.0, RATE)
    second = mixer.shift(ones, -2500.0, RATE)

    end_of_first = 2 * np.pi * 1000.0 * 5000 / RATE
    np.testing.assert_allclose(
        second, np.exp(1j * (end_of_first - 2 * np.pi * 2500.0 * np.arange(5000) / RATE)), atol=1e-6
    )
    np.testing.assert_allclose(first[0], 1.0, atol=1e-7)


def test_zero_frequency_returns_the_samples_until_the_phase_has_moved():
    mixer = Mixer()
    samples = noise(100)

    assert mixer.shift(samples, 0.0, RATE) is samples
    assert mixer.phase == 0.0


def test_zero_frequency_holds_the_phase_reached():
    mixer = Mixer()
    mixer.shift(np.ones(777, dtype=np.complex64), 30_000.0, RATE)
    held = mixer.phase
    samples = noise(300)

    shifted = mixer.shift(samples, 0.0, RATE)

    assert shifted.dtype == np.complex64
    np.testing.assert_allclose(shifted, samples * np.exp(1j * held), atol=1e-6)
    assert mixer.phase == held


def test_reset_starts_again_at_phase_zero():
    mixer = Mixer()
    mixer.shift(np.ones(777, dtype=np.complex64), 30_000.0, RATE)
    mixer.reset()

    np.testing.assert_allclose(
        mixer.shift(np.ones(3, dtype=np.complex64), 30_000.0, RATE)[0], 1.0, atol=1e-7
    )


def test_empty_input():
    mixer = Mixer()
    mixer.shift(np.ones(10, dtype=np.complex64), 5000.0, RATE)
    phase = mixer.phase

    shifted = mixer.shift(np.empty(0, dtype=np.complex64), 5000.0, RATE)

    assert shifted.dtype == np.complex64 and len(shifted) == 0
    assert mixer.phase == phase


def test_complex128_input_comes_back_as_complex64():
    samples = noise(2000).astype(np.complex128)

    assert Mixer().shift(samples, 1000.0, RATE).dtype == np.complex64
    assert Mixer().shift(samples, 0.0, RATE).dtype == np.complex64


def test_the_module_imports_only_the_standard_library_numpy_and_scipy():
    # Decoders kept outside this repository may use the module, so it must not
    # bring in the rest of the backend.
    allowed = set(sys.stdlib_module_names) | {"numpy", "scipy"}
    tree = ast.parse(Path(demodulators.dsp.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module.split(".")[0] if node.level == 0 else ".")

    assert imported <= allowed, sorted(imported - allowed)


# Chunk lengths: empty, shorter than the factor, longer, and not multiples of it.
CHUNKS = [0, 1, 2, 30, 607, 0, 4097, 3, 10_000, 1_000_000]


def decimate_in_chunks(decimator, samples):
    pieces, start = [], 0
    for length in CHUNKS:
        pieces.append(decimator.process(samples[start : start + length]))
        start += length
    return np.concatenate(pieces)


@pytest.mark.parametrize("tap_count", [1, 2, 101, 1001])
@pytest.mark.parametrize("factor", [1, 2, 3, 31, 50])
def test_decimating_in_chunks_matches_filtering_the_whole_stream(tap_count, factor):
    taps = signal.firwin(tap_count, 0.8 / factor) if tap_count > 1 else np.array([0.7])
    samples = noise(25_000)
    expected = signal.lfilter(taps, 1, samples)[::factor]

    decimated = decimate_in_chunks(Decimator(taps, factor), samples)

    assert decimated.dtype == np.complex64
    assert len(decimated) == len(expected)
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def test_reset_starts_a_new_stream():
    taps = signal.firwin(101, 0.02)
    decimator = Decimator(taps, 31)
    decimator.process(noise(1000, seed=2))
    samples = noise(5000)

    decimator.reset()

    np.testing.assert_array_equal(decimator.process(samples), Decimator(taps, 31).process(samples))


def test_real_input_is_filtered_as_complex():
    taps = signal.firwin(31, 0.1)
    samples = np.random.default_rng(3).standard_normal(1000)

    decimated = Decimator(taps, 5).process(samples)

    assert decimated.dtype == np.complex64
    np.testing.assert_allclose(decimated, signal.lfilter(taps, 1, samples)[::5], rtol=0, atol=1e-6)


@pytest.mark.parametrize("limit", ["PRODUCT_TERMS", "BLOCK_SAMPLES", "BLOCK_PRODUCTS"])
@pytest.mark.parametrize("tap_count, factor", [(81, 2), (1001, 3), (1001, 31), (200, 64)])
def test_the_matrix_form_gives_the_same_output_in_small_pieces(
    monkeypatch, limit, tap_count, factor
):
    monkeypatch.setattr(Decimator, limit, 50)
    taps = signal.firwin(tap_count, 0.8 / factor)
    samples = noise(25_000)
    expected = signal.lfilter(taps, 1, samples)[::factor]

    decimated = decimate_in_chunks(Decimator(taps, factor), samples)

    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def test_the_matrix_form_is_used_from_a_factor_of_two(monkeypatch):
    def refuse(*args):
        raise AssertionError("not expected for this factor")

    taps, samples = signal.firwin(31, 0.1), noise(1000)
    monkeypatch.setattr(Decimator, "_filter_kept_samples", refuse)
    Decimator(taps, 1).process(samples)
    monkeypatch.undo()
    monkeypatch.setattr(Decimator, "_filter_every_sample", refuse)
    Decimator(taps, 2).process(samples)


def record_products(monkeypatch):
    """Record (matrix rows, factor, input rows, products) of every matrix product."""
    recorded = []
    multiply = np.matmul

    def recording(matrix, inputs, out):
        assert matrix.dtype == inputs.dtype == out.dtype == np.float32
        recorded.append((*matrix.shape[-2:], inputs.shape[-1], len(inputs) * matrix.shape[1]))
        return multiply(matrix, inputs, out=out)

    monkeypatch.setattr(np, "matmul", recording)
    return recorded


# Tap count, factor, and the (matrix rows, input rows) of the products it should use.
PRODUCT_SHAPES = [
    (1001, 31, (33, 64)),
    (1001, 260, (4, 63)),
    (101, 5, (21, 624)),
    (81, 2, (41, 799)),
    (1700, 416, (5, 31)),
    (7, 10, (2, 3276)),  # One row of taps, and a row of zeros to make two.
    (1, 50, (2, 655)),
    (40_000, 1500, (14, 3)),  # 27 rows of taps, in two groups.
    (5000, 20_000, (2, 2)),  # The smallest product there is.
]


@pytest.mark.parametrize("tap_count, factor, shape", PRODUCT_SHAPES)
def test_every_product_is_a_small_real_matrix_product(monkeypatch, tap_count, factor, shape):
    taps = np.random.default_rng(4).standard_normal(tap_count)
    decimator = Decimator(taps, factor)
    samples = noise(max(30_000, 6 * factor))
    recorded = record_products(monkeypatch)

    decimator.process(samples)
    decimator.process(samples[:1])

    assert recorded
    assert {(rows, columns) for rows, _, columns, _ in recorded} <= {
        shape,
        (shape[0], len(samples[::factor]) + decimator._matrix.shape[0] - 1),
        (shape[0], decimator._matrix.shape[0]),
    }
    for rows, width, columns, _ in recorded:
        assert width == factor
        assert rows >= 2 and columns >= 2
        assert rows * width * columns <= max(Decimator.PRODUCT_TERMS, 4 * factor)


@pytest.mark.parametrize(
    "input_rate, output_rate",
    [(20_000_000, 2_400_000), (12_500_000, 2_400_000), (20_000_000, 48_000), (65_000, 32_000)],
)
def test_resampling_uses_small_real_matrix_products_too(monkeypatch, input_rate, output_rate):
    resampler = StreamResampler(input_rate, output_rate)
    samples = noise(300_000)
    recorded = record_products(monkeypatch)

    resampler.process(samples)
    resampler.process(samples[:1])

    assert recorded
    for rows, width, columns, _ in recorded:
        assert width == resampler.down
        assert rows >= 2 and columns >= 2
        assert rows * width * columns <= FilterBank.PRODUCT_TERMS


def test_the_input_rows_left_over_get_one_more_product(monkeypatch):
    # 101 taps at a factor of 5 are 21 matrix rows, multiplied by 624 input rows at a time.
    decimator = Decimator(signal.firwin(101, 0.1), 5)
    whole, left_over = noise(5 * (2 * 624 - 20)), noise(5 * (2 * 624 - 19))
    recorded = record_products(monkeypatch)

    decimator.process(whole)
    assert recorded == [(21, 5, 624, 2)] * 2  # The real part, then the imaginary part.

    del recorded[:]
    decimator.process(left_over)
    assert recorded == [(21, 5, 624, 2), (21, 5, 624, 1)] * 2


@pytest.mark.parametrize(
    "tap_count, factor, bound, per_kept_sample",
    [(101, 50, "BLOCK_SAMPLES", 50), (1001, 2, "BLOCK_PRODUCTS", 501)],
)
def test_a_block_is_bounded_by_its_input_and_by_its_products(
    tap_count, factor, bound, per_kept_sample
):
    block = getattr(Decimator, bound) // per_kept_sample

    assert Decimator(np.ones(tap_count), factor)._block == block


@pytest.mark.parametrize("limits", [{}, {"BLOCK_SAMPLES": 1000}, {"PRODUCT_TERMS": 600}])
@pytest.mark.parametrize("filters, tap_count, factor", [(1, 40, 7), (3, 167, 25), (5, 30, 64)])
def test_a_bank_gives_the_outputs_of_all_its_filters(
    monkeypatch, limits, filters, tap_count, factor
):
    for name, value in limits.items():
        monkeypatch.setattr(FilterBank, name, value)
    taps = np.random.default_rng(5).standard_normal((filters, tap_count))
    samples = noise(9000)
    count = len(samples) // factor + 12
    bank = FilterBank(taps, factor)
    # New memory is often zero by chance. Here it never is.
    monkeypatch.setattr(np, "empty", lambda shape, dtype: np.full(shape, 1e6, dtype))

    # From the first sample to some blocks after the last one.
    outputs = bank.filter(samples, 0, count)

    assert outputs.shape == (count, filters)
    assert outputs.dtype == np.complex64
    followed = np.concatenate((samples, np.zeros(count * factor - len(samples))))
    expected = np.stack([signal.lfilter(row, 1, followed)[::factor] for row in taps], axis=1)
    np.testing.assert_allclose(outputs, expected, rtol=0, atol=1e-5 * np.max(np.abs(expected)))


@pytest.mark.parametrize("limits", [{}, {"BLOCK_SAMPLES": 100}])
@pytest.mark.parametrize("first", [-100_000, -400, -3, 2990, 100_000])
def test_samples_before_and_after_the_data_count_as_zero(monkeypatch, limits, first):
    for name, value in limits.items():
        monkeypatch.setattr(FilterBank, name, value)
    taps = np.random.default_rng(5).standard_normal((2, 40))
    samples = noise(3000)
    bank = FilterBank(taps, 7)
    monkeypatch.setattr(np, "empty", lambda shape, dtype: np.full(shape, 1e6, dtype))

    outputs = bank.filter(samples, first, 50)

    # The same stream with 100,000 zeros on each side of it.
    padded = np.concatenate((np.zeros(100_000), samples, np.zeros(101_000)))
    expected = np.stack(
        [signal.lfilter(row, 1, padded)[100_000 + first :: 7][:50] for row in taps], axis=1
    )
    np.testing.assert_allclose(outputs, expected, rtol=0, atol=1e-5)


def test_a_block_holds_at_least_one_kept_sample(monkeypatch):
    monkeypatch.setattr(Decimator, "BLOCK_PRODUCTS", 500)

    assert Decimator(np.ones(1001), 2)._block == 1


def test_a_short_chunk_does_not_allocate_a_whole_block():
    # A block of this decimator is 131,072 input samples, 1 MB as complex64.
    decimator = Decimator(signal.firwin(1001, 0.02), 31)
    samples = noise(310)
    decimator.process(samples)

    tracemalloc.start()
    try:
        decimator.process(samples)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 100_000


OTHER_THREADS = """
import sys
import time

import numpy as np

from demodulators.dsp import Decimator


def other_threads():
    return time.process_time() - time.thread_time()


tap_count, factor = int(sys.argv[1]), int(sys.argv[2])
rng = np.random.default_rng(1)
samples = (rng.standard_normal(262_144) + 1j * rng.standard_normal(262_144)).astype(np.complex64)
decimator = Decimator(np.ones(tap_count) / tap_count, factor)
decimator.process(samples)
# The threads of a BLAS spin for a moment when it starts. Wait until they are asleep.
before = -1.0
while other_threads() - before > 0.001:
    before = other_threads()
    time.sleep(0.1)
before, thread = other_threads(), time.thread_time()
for _ in range(25):
    decimator.process(samples)
    time.sleep(0.01)  # The next chunk is a moment away, as in a live stream.
print(other_threads() - before, time.thread_time() - thread)
"""


@pytest.mark.parametrize("tap_count, factor", [(1001, 31), (1001, 260), (101, 5), (1001, 1)])
def test_decimating_keeps_the_other_cores_idle(tap_count, factor):
    # A BLAS that hands a product to its worker threads keeps them spinning between
    # chunks. Measured in a new process, on the library's own defaults.
    limits = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "PYTHONPATH")
    environment = {name: value for name, value in os.environ.items() if name not in limits}
    environment["PYTHONPATH"] = str(Path(demodulators.dsp.__file__).parents[1])

    result = subprocess.run(
        [sys.executable, "-c", OTHER_THREADS, str(tap_count), str(factor)],
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    others, thread = (float(value) for value in result.stdout.split())
    assert others < 0.5 * thread


# Butterworth order, cutoff as a fraction of Nyquist, factor, and whether the impulse
# response is short enough to be used. The first four are shapes the demodulators design:
# the AM and SSB channel filter at 2.4 and 20 MS/s, the first FM stage and a wide FM channel.
IIR_SHAPES = [
    (6, 0.01, 50, True),
    (6, 0.01, 416, True),
    (4, 0.16, 5, True),
    (4, 0.1, 10, True),
    (4, 0.4, 2, True),
    (4, 0.01, 10, False),
    (4, 0.1, 2, False),
    (6, 0.45, 1, False),
]


@pytest.mark.parametrize("order, cutoff, factor, uses_response", IIR_SHAPES)
def test_an_iir_decimator_matches_filtering_the_whole_stream(order, cutoff, factor, uses_response):
    b, a = signal.butter(order, cutoff)
    samples = noise(25_000)
    expected = signal.lfilter(b, a, samples)[::factor]

    decimator = IIRDecimator(b, a, factor)
    decimated = decimate_in_chunks(decimator, samples)

    assert (decimator._response is not None) == uses_response
    # Only one of the two forms does the work: the recursion's state stays at rest when
    # the response is used.
    assert np.any(decimator._state != 0) != uses_response
    assert decimator.factor == factor
    assert decimated.dtype == np.complex64
    assert len(decimated) == len(expected)
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def one_pole(taps):
    """A one-pole filter whose impulse response is cut to ``taps`` taps.

    The response sums to one, and what a cut to ``n`` taps leaves out sums to the radius
    to the power ``n``. It reaches the tolerance half a tap before ``taps``.
    """
    radius = IIRDecimator.TOLERANCE ** (1 / (taps - 0.5))
    return [1 - radius], [1, -radius]


# Factor and the longest response used: ten rows per unit of factor, 75 rows, and an
# eighth of the decimator's product size.
@pytest.mark.parametrize("factor, limit", [(5, 250), (50, 3750), (416, 8192)])
def test_the_response_is_used_up_to_a_length_that_depends_on_the_factor(factor, limit):
    short = IIRDecimator(*one_pole(limit), factor)
    long = IIRDecimator(*one_pole(limit + 1), factor)

    assert len(short._response.taps) == limit
    assert long._response is None


@pytest.mark.parametrize("pole", [1.0, 1.01])
def test_a_filter_that_never_settles_runs_as_a_recursion(pole):
    b, a = [1.0], [1.0, -pole]
    samples = noise(300)

    decimator = IIRDecimator(b, a, 50)
    decimated = decimate_in_chunks(decimator, samples)

    assert decimator._response is None
    np.testing.assert_allclose(decimated, signal.lfilter(b, a, samples)[::50], rtol=1e-5)


def test_a_numerator_that_outlasts_the_poles_is_kept_whole():
    # The pole's part of the response has died out long before the numerator's last term.
    b = np.zeros(31)
    b[0], b[30] = 1.0, 0.5
    a = [1.0, -0.1]
    samples = noise(5_000)

    decimator = IIRDecimator(b, a, 10)
    decimated = decimate_in_chunks(decimator, samples)

    assert len(decimator._response.taps) > len(b)
    expected = signal.lfilter(b, a, samples)[::10]
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def test_a_numerator_longer_than_the_longest_response_runs_as_a_recursion():
    # At factor 5 the response may be 250 taps long, and this numerator is 2000.
    b = np.zeros(2000)
    b[0], b[-1] = 1.0, 0.5
    a = [1.0, -0.1]
    samples = noise(10_000)

    decimator = IIRDecimator(b, a, 5)
    decimated = decimate_in_chunks(decimator, samples)

    assert decimator._response is None
    expected = signal.lfilter(b, a, samples)[::5]
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


@pytest.mark.parametrize("delay, factor", [(21, 1), (82, 2)])
def test_feedback_beyond_an_underdetermined_fit_window_is_not_discarded(delay, factor):
    # The analysis window ends before the first echo. Fitting its all-zero second half
    # cannot determine the pole weights, and must not turn this filter into one FIR tap.
    b = [1.0]
    a = np.zeros(delay + 1)
    a[0], a[-1] = 1.0, -0.5
    samples = np.zeros(1000, dtype=np.complex64)
    samples[0] = 1.0

    decimator = IIRDecimator(b, a, factor)
    decimated = decimate_in_chunks(decimator, samples)

    assert decimated[delay // factor] == pytest.approx(0.5)
    assert decimator._response is None
    expected = signal.lfilter(b, a, samples)[::factor]
    np.testing.assert_allclose(decimated, expected, rtol=1e-6, atol=1e-7)


# A pole repeated ``count`` times gives a response like n ** (count - 1) * pole ** n, which
# takes longer to die out than the pole alone. Inexact or dependent pole fits can keep
# the recursion even when the response would otherwise be short enough.
@pytest.mark.parametrize(
    "pole, count, uses_response", [(0.8, 6, True), (0.95, 10, False), (0.5, 2, False)]
)
def test_repeated_poles_are_cut_where_their_response_has_died_out(pole, count, uses_response):
    b, a = [(1 - pole) ** count], np.poly([pole] * count)
    samples = noise(20_000)

    decimator = IIRDecimator(b, a, 10)
    decimated = decimate_in_chunks(decimator, samples)

    assert (decimator._response is not None) == uses_response
    expected = signal.lfilter(b, a, samples)[::10]
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def test_a_filter_without_poles_uses_its_numerator_as_the_response():
    b = [0.25, 0.5, 0.25]
    samples = noise(1_000)

    decimator = IIRDecimator(b, [1.0], 4)
    decimated = decimate_in_chunks(decimator, samples)

    np.testing.assert_array_equal(decimator._response.taps, np.float32(b))
    np.testing.assert_allclose(decimated, signal.lfilter(b, [1.0], samples)[::4], atol=1e-6)


def response_size(b, a):
    """The absolute sum of the filter's impulse response, the most a cut could change."""
    impulse = np.zeros(200_000)
    impulse[0] = 1.0
    return np.abs(signal.lfilter(b, a, impulse)).sum()


# A fast pole, and a slow one with a tiny weight, 1 / (1 - 0.5 / z) + w / (1 - 0.9999 / z).
SLOW_WEIGHT = 5e-10
SLOW_POLES = np.poly([0.5, 0.9999])


def test_a_slow_part_after_the_computed_response_is_counted():
    # Over the computed response the slow part sums to less than the tolerance, but after
    # it to more. Its weight is negative, so it has to count by its size.
    b = [1 - SLOW_WEIGHT, -0.9999 + 0.5 * SLOW_WEIGHT]
    samples = np.ones(60_000, dtype=np.complex64)

    decimator = IIRDecimator(b, SLOW_POLES, 10)
    decimated = decimate_in_chunks(decimator, samples)

    assert decimator._response is None
    expected = signal.lfilter(b, SLOW_POLES, samples)[::10]
    tolerance = IIRDecimator.TOLERANCE * response_size(b, SLOW_POLES)
    assert np.max(np.abs(decimated - expected)) < tolerance


def test_the_numerators_part_of_the_response_is_left_out_of_the_fit():
    # The same filter with a positive weight, minus half of itself 30 samples later. Only
    # from sample 30 on is its response a sum of powers of the poles. Fitted from there,
    # the slow part is small enough for the response to be used.
    delay = np.zeros(31)
    delay[0], delay[30] = 1.0, -0.5
    b = np.convolve([1 + SLOW_WEIGHT, -0.9999 - 0.5 * SLOW_WEIGHT], delay)
    samples = np.ones(60_000, dtype=np.complex64)

    decimator = IIRDecimator(b, SLOW_POLES, 10)
    decimated = decimate_in_chunks(decimator, samples)

    assert decimator._response is not None
    expected = signal.lfilter(b, SLOW_POLES, samples)[::10]
    tolerance = IIRDecimator.TOLERANCE * response_size(b, SLOW_POLES)
    assert np.max(np.abs(decimated - expected)) < tolerance


@pytest.mark.parametrize("cutoff", [0.16, 0.01])
def test_an_iir_decimator_reset_starts_a_new_stream(cutoff):
    decimator = IIRDecimator(*signal.butter(4, cutoff), 5)
    samples = noise(5_003)
    first = decimator.process(samples)

    decimator.reset()

    np.testing.assert_array_equal(decimator.process(samples), first)


@pytest.mark.parametrize("cutoff", [0.16, 0.01])
def test_an_iir_decimator_filters_real_input_as_complex(cutoff):
    b, a = signal.butter(4, cutoff)
    samples = noise(4_000).real

    decimated = IIRDecimator(b, a, 5).process(samples)

    assert decimated.dtype == np.complex64
    expected = signal.lfilter(b, a, samples)[::5]
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


def fold_bands(sample_rate, factor, passband):
    """Frequencies up to Nyquist that keeping one sample in ``factor`` folds onto the passband."""
    new_rate = sample_rate / factor
    bands = [
        np.linspace(multiple * new_rate - passband, multiple * new_rate + passband, 400)
        for multiple in range(1, factor // 2 + 1)
    ]
    frequencies = np.concatenate(bands)
    return frequencies[frequencies <= sample_rate / 2]


def gain_db(taps, sample_rate, frequencies):
    response = signal.freqz(taps, worN=2 * np.pi * np.asarray(frequencies) / sample_rate)[1]
    return 20 * np.log10(np.abs(response))


# A wide and a narrow passband, at a small, a common and a large factor.
@pytest.mark.parametrize(
    "sample_rate, factor, passband",
    [
        (330_000, 2, 22_000),
        (2_400_000, 16, 2_700),
        (20_000_000, 138, 10_000),
        (61_440_000, 426, 1_500),
    ],
)
def test_anti_alias_taps_pass_the_band_and_reject_what_folds_onto_it(sample_rate, factor, passband):
    taps = anti_alias_taps(sample_rate, factor, passband).astype(np.float32)

    passed = gain_db(taps, sample_rate, np.linspace(0, passband, 200))
    folded = gain_db(taps, sample_rate, fold_bands(sample_rate, factor, passband))

    assert np.max(np.abs(passed)) < 0.01
    # About ANTI_ALIAS_REJECTION: no less, and no more than was asked for.
    assert -84 < np.max(folded) < -76
    # Free to roll off between the passband and the first fold, so it stays short.
    assert len(taps) <= 8 * factor
