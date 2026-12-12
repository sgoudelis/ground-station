# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""DSP building blocks for the demodulators and decoders.

This module imports only the standard library, numpy and scipy, nothing else from the
backend, so a decoder kept outside this repository can use it as well.
"""

import numpy as np

TWO_PI = 2.0 * np.pi


class Mixer:
    """Shift complex samples in frequency, continuing the oscillator from one chunk to the next.

    A new oscillator that starts at phase zero on every chunk puts a phase step at each
    chunk boundary. Here the phase carries on, also when the frequency changes, so the
    output is one continuous signal.

    The oscillator is built from two short tables instead of one ``np.exp`` per sample:
    ``BLOCK`` steps within a block, and one value per block start. Their product is
    accurate to a few parts in ten million, well below the noise of an 8 to 16 bit SDR.
    """

    BLOCK = 1024

    def __init__(self):
        self.phase = 0.0
        self._step = 0.0
        self._steps = np.ones(self.BLOCK, dtype=np.complex64)

    def reset(self):
        """Start the oscillator again at phase zero, for a new stream."""
        self.phase = 0.0

    def shift(self, samples, frequency, sample_rate):
        """Return ``samples`` shifted up by ``frequency`` Hz, as complex64.

        A negative ``frequency`` shifts down: ``shift(x, -offset, rate)`` moves a signal
        at ``offset`` Hz to 0 Hz.
        """
        count = len(samples)
        step = TWO_PI * frequency / sample_rate
        if not step:
            if not self.phase:
                return np.asarray(samples, dtype=np.complex64)
            # Hold the phase reached so far, so a retune to 0 Hz doesn't jump.
            return np.multiply(samples, np.complex64(np.exp(1j * self.phase)), dtype=np.complex64)

        if step != self._step:
            self._step = step
            self._steps = np.exp(1j * step * np.arange(self.BLOCK)).astype(np.complex64)
        blocks = -(-count // self.BLOCK)
        starts = np.exp(1j * (self.phase + step * self.BLOCK * np.arange(blocks)))
        oscillator = (starts.astype(np.complex64)[:, None] * self._steps).reshape(-1)[:count]
        self.phase = float((self.phase + step * count) % TWO_PI)
        return np.multiply(samples, oscillator, dtype=np.complex64)


class Decimator:
    """Low-pass filter complex samples and keep every ``factor``-th one, chunk by chunk.

    The output is the same as ``scipy.signal.lfilter(taps, 1, stream)[::factor]`` run over
    the whole stream at once: the input history and the position of the next kept sample
    carry over from one chunk to the next.

    From a factor of ``MATRIX_FROM_FACTOR`` up, only the kept samples are computed, as one
    matrix product per block of output (the polyphase form). At a factor of 1 there is
    nothing to skip and that product has a single column, so it moves more memory than it
    saves work, and plain convolution of every input sample is faster.
    """

    MATRIX_FROM_FACTOR = 2
    # Size of the matrix product's result per block, about 8 MB of complex64.
    MATRIX_ENTRIES = 1 << 20

    def __init__(self, taps, factor):
        self.taps = np.asarray(taps, dtype=np.float32)
        self.factor = int(factor)
        rows = -(-len(self.taps) // self.factor)
        padded = np.zeros(rows * self.factor, dtype=np.float32)
        padded[: len(self.taps)] = self.taps
        # Row j holds taps j * factor to (j + 1) * factor - 1, last first.
        self._matrix = padded.reshape(rows, self.factor)[:, ::-1].astype(np.complex64)
        self.reset()

    def reset(self):
        """Forget the input history, for a new stream."""
        # The input before the first kept sample that its filter needs, for either form.
        self._history = np.zeros(self._matrix.size - 1, dtype=np.complex64)
        self._next = 0  # Index in the next chunk of the first sample to keep.

    def process(self, samples):
        """Return the kept samples of the filtered chunk, as complex64."""
        samples = np.asarray(samples, dtype=np.complex64)
        data = np.concatenate((self._history, samples))
        first = len(self._history) + self._next  # Index in data of the first sample to keep.
        count = len(range(self._next, len(samples), self.factor))
        self._next = (self._next - len(samples)) % self.factor
        self._history = data[len(data) - len(self._history) :]
        if not count:
            return np.zeros(0, dtype=np.complex64)
        if self.factor < self.MATRIX_FROM_FACTOR:
            return self._filter_every_sample(data, first)
        return self._filter_kept_samples(data, first, count)

    def _filter_every_sample(self, data, first):
        window = data[first - (len(self.taps) - 1) :]
        return np.convolve(window, self.taps, mode="valid")[:: self.factor]

    def _filter_kept_samples(self, data, first, count):
        # Input row r is the factor samples from start + r * factor. Output m is the sum
        # over the matrix rows j of row j times input row m + rows - 1 - j. One product
        # gives every matrix row against every input row, and each output is the sum
        # along one diagonal of it.
        rows, factor = self._matrix.shape
        start = first - self._matrix.size + 1
        block = max(1, self.MATRIX_ENTRIES // rows)
        out = np.empty(count, dtype=np.complex64)
        for done in range(0, count, block):
            size = min(block, count - done)
            width = size + rows - 1
            begin = start + done * factor
            inputs = data[begin : begin + width * factor].reshape(width, factor)
            products = self._matrix @ inputs.T
            # products[j, m + rows - 1 - j] for every j and m, without a loop over j.
            diagonals = np.lib.stride_tricks.as_strided(
                products.reshape(-1)[rows - 1 :],
                shape=(rows, size),
                strides=((width - 1) * products.itemsize, products.itemsize),
            )
            out[done : done + size] = diagonals.sum(axis=0)
        return out
