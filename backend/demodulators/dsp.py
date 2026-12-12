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
