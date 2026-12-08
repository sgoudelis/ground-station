# Copyright (c) 2025 Efstratios Goudelis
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


from collections import deque

import numpy as np
from numpy.typing import NDArray


class FFTAverager:
    def __init__(self, logger, averaging_factor=4):
        self.averaging_factor = averaging_factor
        self.accumulated_ffts: deque[NDArray[np.float32]] = deque(maxlen=averaging_factor)
        self.logger = logger
        self.current_fft_size = None

    def add_fft(self, fft_data):
        """Average the available recent spectra while emitting one row per input."""
        if self.averaging_factor == 1:
            return fft_data
        if self.current_fft_size != len(fft_data):
            self.accumulated_ffts.clear()
            self.current_fft_size = len(fft_data)
        self.accumulated_ffts.append(fft_data)
        return np.mean(self.accumulated_ffts, axis=0)

    def update_averaging_factor(self, new_factor):
        """Update averaging factor and clear accumulator."""
        if new_factor != self.averaging_factor:
            self.averaging_factor = new_factor
            self.accumulated_ffts = deque(maxlen=new_factor)
            self.logger.info(f"Updated FFT averaging factor to: {new_factor}")

    def reset(self):
        """Reset the averager, clearing all accumulated data."""
        self.accumulated_ffts.clear()
        self.current_fft_size = None
        self.logger.debug("FFT averager reset")
