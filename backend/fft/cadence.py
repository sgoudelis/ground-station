# Copyright (c) 2026 Efstratios Goudelis

import numpy as np


class FFTCadence:
    """Select continuous IQ windows at regular sample positions."""

    def __init__(self, sample_rate, rows_per_second, fft_size, window_length, start, now):
        self.sample_rate = sample_rate
        self.hop = max(1, sample_rate / rows_per_second)
        self.window_length = window_length
        self.end = start
        self.first_row_end = start + max(fft_size, round(self.hop))
        self.row_number = 0
        # Blocks arrive after capture. Present from a delayed sample clock so
        # multiple rows derived from one block can arrive at regular intervals.
        # Leave a short margin for queue transit and transform time.
        self.first_presentation = now + (self.first_row_end - start) / sample_rate + 0.025
        self.tail = np.empty(0, dtype=np.complex64)

    @property
    def next_presentation(self):
        return self.first_presentation + self.row_number * self.hop / self.sample_rate

    def windows(self, samples):
        block_start = self.end
        self.end += len(samples)
        tail = self.tail
        history_start = block_start - len(tail)

        while True:
            # Round positions relative to the origin so fractional hops never drift.
            row_end = self.first_row_end + round(self.row_number * self.hop)
            if row_end > self.end:
                break
            row_start = max(history_start, row_end - self.window_length)
            window = samples[max(0, row_start - block_start) : row_end - block_start]
            if row_start < block_start:
                # Join only the window that crosses a read boundary.
                window = np.concatenate((tail[row_start - history_start :], window))
            due = self.next_presentation
            self.row_number += 1
            yield window, due, (self.end - row_end) / self.sample_rate

        # Retain a compact tail, even when a driver read is shorter than an FFT.
        keep = self.window_length - len(samples)
        if keep > 0 and len(tail):
            self.tail = np.concatenate((tail[-keep:], samples))
        else:
            self.tail = samples[-self.window_length :].copy()
