# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import ast
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

import demodulators.dsp
from demodulators.dsp import Decimator, Mixer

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


@pytest.mark.parametrize("tap_count, factor", [(81, 2), (1001, 3), (1001, 31)])
def test_the_matrix_form_gives_the_same_output_in_small_blocks(monkeypatch, tap_count, factor):
    monkeypatch.setattr(Decimator, "MATRIX_ENTRIES", 50)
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
