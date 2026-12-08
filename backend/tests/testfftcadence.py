# Copyright (c) 2026 Efstratios Goudelis

import logging

import numpy as np
import pytest

from fft.averager import FFTAverager
from fft.cadence import FFTCadence


@pytest.mark.unit
@pytest.mark.parametrize("target", range(5, 16))
def test_fft_cadence_with_fractional_hops_and_uneven_blocks(target):
    sample_rate = 2048
    fft_size = 256
    iq = np.arange(10 * sample_rate, dtype=np.complex64)
    # Large and small blocks cross the scheduled row positions in different places.
    blocks = np.split(iq, np.arange(311, len(iq), 311))
    cadence = FFTCadence(sample_rate, target, fft_size, fft_size, start=500, now=10)
    rows = [row for block in blocks for row in cadence.windows(block)]
    first_end = max(fft_size, round(sample_rate / target))
    expected_ends = [
        first_end + round(index * sample_rate / target) for index in range(10 * target + 1)
    ]
    expected_ends = [end for end in expected_ends if end <= len(iq)]

    np.testing.assert_array_equal([window[-1].real + 1 for window, _, _ in rows], expected_ends)
    assert all(len(window) == fft_size for window, _, _ in rows)
    np.testing.assert_allclose(np.diff([due for _, due, _ in rows]), 1 / target)


@pytest.mark.unit
def test_averaging_emits_every_row_and_clears_history_on_reset():
    average = FFTAverager(logging.getLogger(__name__), averaging_factor=2)
    outputs = [average.add_fft(np.array([value], np.float32)).item() for value in [2, 4, 10]]
    assert outputs == [2, 3, 7]
    average.reset()
    assert average.add_fft(np.array([3], np.float32)).item() == 3
