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

from collections import Counter
from fractions import Fraction

import numpy as np
from scipy import signal

TWO_PI = 2.0 * np.pi


class OverlapRepeats:
    """Tell the packets a batch decoded again from the samples it shares with the last one.

    A decoder that starts each batch with the end of the previous one decodes a frame in
    those shared samples in both batches. The bytes alone cannot tell that frame from one
    the transmitter sent again, so the samples decide. A packet is a repeat only if the
    previous batch decoded the same bytes and the shared samples, decoded on their own,
    yield them too. Each packet the shared samples yield accounts for one repeat, and never
    for more of them than the previous batch decoded.

    The shared samples are decoded only for a batch that has a packet the previous batch
    decoded as well. A packet that this second decode does not yield is kept.
    """

    def __init__(self):
        self._previous: Counter = Counter()

    def new_packets(self, packets, shared_samples, decode):
        """Return the packets of a batch that are not repeats, in the order they were decoded.

        Args:
            packets: The packets the batch decoded, in order, each a tuple that starts with
                the payload.
            shared_samples: The samples at the start of the batch that the previous batch
                ended with.
            decode: Called with ``shared_samples`` when one of the payloads was in the
                previous batch too. Returns the packets those samples yield.
        """
        payloads = [bytes(packet[0]) for packet in packets]
        repeats: Counter = Counter()
        if len(shared_samples) and any(payload in self._previous for payload in payloads):
            shared = Counter(bytes(packet[0]) for packet in decode(shared_samples))
            repeats = shared & self._previous
        # A repeat counts as decoded here too, for the batch after this one may hold it again.
        self._previous = Counter(payloads)
        new = []
        for packet, payload in zip(packets, payloads):
            if repeats[payload]:
                repeats[payload] -= 1
            else:
                new.append(packet)
        return new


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


class StreamResampler:
    """Causal polyphase resampling with a shared clock across input chunks.

    Every block of ``down`` input samples gives ``up`` output samples, each with taps of its
    own. A :class:`FilterBank` computes them, several times as fast as
    ``scipy.signal.upfirdn``. The more output samples a block has, the more of what the bank
    multiplies is zero, and above ``MOST_FILTERS`` of them it is not reliably the faster one.
    Those ratios stay with upfirdn, as do factors the bank is not made for.
    """

    MOST_FILTERS = 32

    def __init__(self, input_rate, output_rate):
        ratio = (Fraction(str(output_rate)) / Fraction(str(input_rate))).limit_denominator(100000)
        self.up, self.down = ratio.numerator, ratio.denominator
        scale = max(self.up, self.down)
        self.taps = (
            signal.firwin(20 * scale + 1, 1.0 / scale, window=("kaiser", 5.0)) * self.up
            if scale > 1
            else np.ones(1)
        )
        self.bank = None
        if self.up <= self.MOST_FILTERS and 2 <= self.down <= FilterBank.PRODUCT_TERMS // 4:
            self.bank = self._filter_bank()
        self.history = np.empty(0, dtype=np.float32)
        self.base = 0
        self.received = 0
        self.emitted = 0

    def _filter_bank(self):
        """Return a filter for each output sample of a block, over the input up to its end."""
        # Output sample r of a block takes input sample i of it with tap r * down - i * up.
        # Filters count back from the last input sample, into the blocks before this one.
        inputs = np.arange(self.down - 1, -((len(self.taps) - 1) // self.up) - 1, -1)
        tap = np.arange(self.up)[:, np.newaxis] * self.down - inputs * self.up
        # A zero on each side of the taps stands for all that lie beyond them.
        return FilterBank(np.take(np.pad(self.taps, 1), tap + 1, mode="clip"), self.down)

    def _filter(self, data, begin, end):
        """Return output samples ``begin`` to ``end`` of filtering ``data``."""
        if self.bank is None:
            return signal.upfirdn(self.taps, data, up=self.up, down=self.down)[begin:end]
        first, last = begin // self.up, -(-end // self.up)  # The blocks they are in.
        blocks = self.bank.filter(data, (first + 1) * self.down - 1, last - first)
        result = blocks.reshape(-1)[begin - first * self.up : end - first * self.up]
        if not np.iscomplexobj(data):
            result = result.real
        return result.astype(np.result_type(data, np.float64))  # As upfirdn returns it.

    def process(self, samples):
        if not len(samples):
            return np.empty(0)
        data = np.concatenate((self.history, samples))
        self.received += len(samples)
        available = (self.received * self.up + self.down - 1) // self.down
        # History starts on a down-factor boundary, keeping the polyphase grid fixed.
        origin = self.base * self.up // self.down
        result = self._filter(data, self.emitted - origin, available - origin)
        self.emitted = available
        memory = (len(self.taps) + self.up - 1) // self.up
        base = max(0, (self.received - memory) // self.down * self.down)
        self.history = data[base - self.base :].copy()
        self.base = base
        return result


class FilterBank:
    """Run FIR filters over the same samples, each giving one output per ``factor`` of them.

    ``taps`` has a row for each filter. Only the outputs asked for are computed, as matrix
    products (the polyphase form).

    The work is split into many small real products instead of one large complex one. A
    BLAS library hands a large product to all of its threads, and those then keep a core
    busy each for a while after it, waiting for the next. With a chunk every few
    milliseconds they never stop. OpenBLAS runs a real product on the calling thread up
    to 262,144 multiplications, or 125,000 on some ARM server cores, and a complex one
    only up to 32,768. So the real and the imaginary part are filtered separately, in
    products of at most ``PRODUCT_TERMS`` multiplications. That holds up to a factor of
    ``PRODUCT_TERMS / 4``, because the smallest product has two rows and two columns.
    """

    # Most multiplications in one matrix product.
    PRODUCT_TERMS = 1 << 16
    # Input samples filtered per block, about 1 MB of complex64.
    BLOCK_SAMPLES = 1 << 17
    # Most entries in the products of one block, about 8 MB of float32.
    BLOCK_PRODUCTS = 1 << 21

    def __init__(self, taps, factor):
        self.taps = np.asarray(taps, dtype=np.float32)
        self.factor = int(factor)
        self._filters, count = self.taps.shape
        rows = self._filters * -(-count // self.factor)
        # One product takes a group of matrix rows and a run of input rows, at least two
        # of each. numpy hands a product with one row or one column to another BLAS
        # routine, which some OpenBLAS versions thread from 9,216 multiplications.
        area = max(4, self.PRODUCT_TERMS // self.factor)
        self._groups = -(-rows // (area // 2))
        group_rows = max(2, -(-rows // self._groups))
        self._input_rows = area // group_rows
        rows = self._groups * group_rows
        self._matrix = np.zeros((rows, self.factor), dtype=np.float32)
        self._rows = rows // self._filters  # Matrix rows of each filter. Some may be left over.
        padded = np.zeros((self._filters, self._rows * self.factor), dtype=np.float32)
        padded[:, :count] = self.taps
        # Row j of a filter holds its taps j * factor to (j + 1) * factor - 1, last first.
        self._matrix[: self._filters * self._rows] = padded.reshape(-1, self.factor)[:, ::-1]
        # Outputs of each filter computed per block.
        self._block = max(1, min(self.BLOCK_SAMPLES // self.factor, self.BLOCK_PRODUCTS // rows))

    def filter(self, data, first, count):
        """Return ``count`` outputs of every filter, with a column for each, as complex64.

        The newest sample of the first outputs is ``data[first]``, and of the next ones
        ``data[first + factor]``. Samples before and after ``data`` count as zero.
        """
        # Input row r is the factor samples from start + r * factor. Output m of a filter
        # is the sum over its matrix rows j of row j times input row m + rows - 1 - j. The
        # products give every matrix row against every input row, and each output is the
        # sum along one diagonal of them.
        filters, rows, factor = self._filters, self._rows, self.factor
        start = first - rows * factor + 1
        widest = min(self._block, count) + rows - 1  # Input rows of the largest block.
        part = np.empty((widest, factor), dtype=np.float32)
        products = np.empty((len(self._matrix), widest), dtype=np.float32)
        out = np.empty((count, filters), dtype=np.complex64)
        parts = out.view(np.float32).reshape(count, filters, 2)
        for done in range(0, count, self._block):
            size = min(self._block, count - done)
            width = size + rows - 1
            begin = start + done * factor
            before = max(0, -begin)  # Samples of this block that lie before the data.
            held = data[begin + before : max(0, begin + width * factor)]
            for index, source in enumerate((held.real, held.imag)):
                flat = part[:width].reshape(-1)
                flat[:before] = 0
                flat[before : before + len(held)] = source
                flat[before + len(held) :] = 0
                self._multiply(part[:width], products[:, :width])
                # products[j, m + rows - 1 - j] for every j and m, without a loop over j,
                # and the same in the rows of the next filters.
                item = products.itemsize
                diagonals = np.lib.stride_tricks.as_strided(
                    products.reshape(-1)[rows - 1 :],
                    shape=(filters, rows, size),
                    strides=(rows * widest * item, (widest - 1) * item, item),
                )
                parts[done : done + size, :, index] = diagonals.sum(axis=1).T
        return out

    def _multiply(self, inputs, products):
        """Set ``products`` to every matrix row times every input row, in small products."""
        rows, factor = self._matrix.shape
        matrix = self._matrix.reshape(1, self._groups, rows // self._groups, factor)
        width = len(inputs)
        step = min(self._input_rows, width)
        runs = [(0, width - width % step)]
        if width % step:
            # The input rows left over go in one more product, with the rows before them
            # to make a full run.
            runs.append((width - step, width))
        for begin, end in runs:
            np.matmul(
                matrix,
                inputs[begin:end].reshape(-1, 1, step, factor).swapaxes(2, 3),
                out=products[:, begin:end]
                .reshape(self._groups, rows // self._groups, -1, step)
                .transpose(2, 0, 1, 3),
            )


class Decimator(FilterBank):
    """Low-pass filter complex samples and keep every ``factor``-th one, chunk by chunk.

    The output is the same as ``scipy.signal.lfilter(taps, 1, stream)[::factor]`` run over
    the whole stream at once: the input history and the position of the next kept sample
    carry over from one chunk to the next.

    From a factor of ``MATRIX_FROM_FACTOR`` up, only the kept samples are computed, with a
    :class:`FilterBank` of one filter. At a factor of 1 there is nothing to skip and its
    products have a single column, so they move more memory than they save work, and plain
    convolution of every input sample is faster.
    """

    MATRIX_FROM_FACTOR = 2

    def __init__(self, taps, factor):
        super().__init__(np.asarray(taps, dtype=np.float32)[np.newaxis], factor)
        self.taps = self.taps[0]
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
        return self.filter(data, first, count)[:, 0]


# What a decimation stage leaves of a signal that it folds onto the channel, in dB.
ANTI_ALIAS_REJECTION = 80.0


def anti_alias_taps(sample_rate, factor, passband):
    """Design the low-pass FIR filter for decimating by ``factor``, for a :class:`Decimator`.

    Keeping one sample in ``factor`` folds every multiple of the new rate onto 0 Hz. The
    filter passes 0 Hz to ``passband`` and attenuates by about ``ANTI_ALIAS_REJECTION`` dB
    whatever would fold onto that band, which starts at ``sample_rate / factor - passband``.
    In between it is free to roll off, and that keeps it short: about six taps per unit
    of ``factor`` for a passband that is a tenth of the new rate.
    """
    return fold_free_taps(sample_rate, factor, passband, passband)


def fold_free_taps(sample_rate, factor, passband, kept):
    """Design the filter of ``anti_alias_taps`` for a filter after it that passes more.

    It passes 0 Hz to ``passband`` as it is, and attenuates whatever would fold onto 0 Hz
    to ``kept``. That is for a channel filter which lets through a part of what is past
    ``passband``, up to ``kept``: nothing may be folded onto that part either.
    """
    stop = sample_rate / factor - kept
    count, beta = signal.kaiserord(ANTI_ALIAS_REJECTION, (stop - passband) / (sample_rate / 2))
    return signal.firwin(count, (passband + stop) / 2, window=("kaiser", beta), fs=sample_rate)


# An FM channel is brought down to about this rate. A channel wider than 160 kHz gets
# FM_RATE_PER_WIDTH times its width, so that a 200 kHz broadcast channel is held whole.
FM_TARGET_RATE = 200e3
FM_RATE_PER_WIDTH = 1.25
# Lowest cutoff of the 4th-order FM channel filter, as a part of the Nyquist rate it runs at.
# It is applied as b and a, and below this that form loses accuracy.
FM_LOWEST_CUTOFF = 0.001
# From this width up the channel filter has a straight phase. It rejects by
# FM_STRAIGHT_REJECTION dB from FM_STRAIGHT_SKIRT times the channel edge.
FM_STRAIGHT_FROM = 50e3
FM_STRAIGHT_REJECTION = 70.0
FM_STRAIGHT_SKIRT = 1.25


def straight_channel_stop(rate, edge):
    """Where the filter of ``straight_channel_taps`` has come down: past this it passes nothing."""
    return min(FM_STRAIGHT_SKIRT * edge, 0.49 * rate)


def straight_channel_taps(rate, edge):
    """Design the FIR channel filter that passes 0 Hz to ``edge`` with a straight phase.

    A filter that bends the phase near its edge delays the outer parts of a wide FM
    signal by another time than its middle, and the detector turns that into noise under
    the programme. This one delays every frequency alike. It is ``FM_STRAIGHT_REJECTION``
    dB down from ``FM_STRAIGHT_SKIRT`` times the edge, and no later than 0.49 of the rate.
    """
    stop = straight_channel_stop(rate, edge)
    count, beta = signal.kaiserord(FM_STRAIGHT_REJECTION, (stop - edge) / (rate / 2.0))
    return signal.firwin(count | 1, (edge + stop) / 2.0, window=("kaiser", beta), fs=rate)


def fm_decimation_stages(sample_rate, bandwidth):
    """Design the stages that bring an FM channel ``bandwidth`` Hz wide down from ``sample_rate``.

    Returns the stages, each as ((b, a), factor), and the total decimation, which brings
    the rate down to about ``FM_TARGET_RATE``, or to ``FM_RATE_PER_WIDTH`` times the
    bandwidth where that is more. Up to a decimation of 10 one FIR stage does it. From 11
    up one decimates by 5 and a second by the rest, so that neither is long. Each passes
    the channel and rejects by ``ANTI_ALIAS_REJECTION`` dB whatever it folds onto what
    the channel filter lets through.

    The channel filter comes last, at the new rate, with its edge at half the bandwidth
    and at most 0.4 of that rate. From ``FM_STRAIGHT_FROM`` up it is the FIR filter of
    ``straight_channel_taps``. A narrower channel keeps the 4th-order Butterworth filter,
    where a straight-phase filter would be hundreds of taps long.
    """
    target = max(FM_TARGET_RATE, FM_RATE_PER_WIDTH * bandwidth)
    total = max(1, int(sample_rate / target))
    factors = [total] if total <= 10 else [5, total // 5]
    decimation = int(np.prod(factors))
    rate = sample_rate / decimation
    normalized = max(FM_LOWEST_CUTOFF, min(bandwidth / 2.0, 0.4 * rate) / (rate / 2.0))
    edge = normalized * rate / 2.0
    straight = bandwidth >= FM_STRAIGHT_FROM
    # Keep folds off the skirt too. The Butterworth is only 3 dB down at the
    # edge. Four poles give at least 80 dB at ten times the edge, or by
    # Nyquist if that comes first.
    kept = straight_channel_stop(rate, edge) if straight else min(10 * edge, rate / 2)
    stages = []
    for factor in factors:
        if factor > 1:
            taps = fold_free_taps(sample_rate, factor, edge, kept)
            stages.append(((taps, np.ones(1)), factor))
        sample_rate /= factor
    if straight:
        stages.append(((straight_channel_taps(rate, edge), np.ones(1)), 1))
    else:
        stages.append((signal.butter(4, normalized, btype="low"), 1))
    return stages, decimation


class FMFilterStart:
    """Keep the start of a new FM filter out of the power reading and the audio.

    The first outputs of a zero-filled FIR can change sign even on a steady
    carrier. The detector reads each change as half a turn in one sample.
    """

    def __init__(self, stages):
        # Count outputs that still depend on the missing history. Each stage
        # needs its own history as well as the unsettled part of its input.
        history = 0
        for (b, a), factor in stages:
            if len(a) == 1:
                history += len(b) - 1
                history = (history + factor - 1) // factor
        # The first phase difference still uses the previous IQ sample.
        self.remaining = history + 1 if history else 0

    def take(self, count):
        """Number of samples to ignore at the start of this chunk."""
        skip = min(count, self.remaining)
        self.remaining -= skip
        return skip


class IIRDecimator:
    """Filter complex samples with the IIR filter ``b``, ``a`` and keep every ``factor``-th one.

    The output is the same as ``scipy.signal.lfilter(b, a, stream)[::factor]`` run over the
    whole stream at once, as complex64: the filter starts at rest, and its state and the
    position of the next kept sample carry over from one chunk to the next.

    The filter's recursion has to run on every input sample, kept or not. A
    :class:`Decimator` computes only the kept samples, and gives the same output when its
    taps are the filter's impulse response. That response is cut where the absolute sum of
    the part left out is at most ``TOLERANCE`` of the absolute sum of the whole. The output
    then differs from the recursion's by at most that fraction of the largest output the
    input could give.

    The response is computed over twice the longest length that may be used. The part after
    that is bounded with the filter's poles, weighted to fit the second half of the computed
    response. Repeated poles are found only approximately, which makes their weights and
    the bound large. Such a filter keeps the recursion unless its response dies out well
    within the computed part. A fit that cannot uniquely determine every pole's weight
    also keeps the recursion.

    The response is used when it is short enough to be the faster of the two. It may be
    ``ROWS_PER_FACTOR * factor`` times the factor long, because at a small factor few
    samples are skipped. It may be ``MOST_ROWS`` times the factor long, because the work
    per input sample grows with that number. And it may be an eighth of
    ``Decimator.PRODUCT_TERMS`` long, because a longer one is multiplied fewer than eight
    input rows at a time, which is slow. At those limits it measured at least 1.6 times
    as fast as the recursion, on x86 and on ARM, for factors of 2 to 1500.
    """

    TOLERANCE = 1e-6
    ROWS_PER_FACTOR = 10
    MOST_ROWS = 75

    def __init__(self, b, a, factor):
        self._b = np.asarray(b, dtype=np.float64)
        self._a = np.asarray(a, dtype=np.float64)
        self.factor = int(factor)
        rows = min(self.ROWS_PER_FACTOR * self.factor, self.MOST_ROWS)
        taps = self._cut_response(min(rows * self.factor, Decimator.PRODUCT_TERMS // 8))
        self._response = None if taps is None else Decimator(taps, self.factor)
        self.reset()

    def _cut_response(self, longest):
        """Return the impulse response cut to within ``TOLERANCE``.

        Return None when that takes more than ``longest`` taps, or when a pole is on or
        outside the unit circle, since the response then never dies out. A pole-weight
        fit that is underdetermined or rank-deficient also keeps the recursion.
        """
        half = max(longest, len(self._b))
        poles = np.roots(self._a)
        radius = np.abs(poles)
        if np.any(radius >= 1):
            return None
        if len(poles) > half:
            # Too few observations can hide feedback delayed beyond the computed response.
            return None
        impulse = np.zeros(2 * half)
        impulse[0] = 1.0
        response = signal.lfilter(self._b, self._a, impulse)
        # Past the numerator, the response is a weighted sum of powers of the poles. Fit the
        # weights to the second half, and bound what comes after the computed part with them.
        powers = poles ** np.arange(len(response) - half)[:, None]
        weights, _, rank, _ = np.linalg.lstsq(powers, response[half:].astype(complex), rcond=None)
        if rank < len(poles):
            # Dependent columns leave weights undetermined, so their tail is not bounded.
            return None
        rest = np.sum(np.abs(weights) * radius ** len(powers) / (1 - radius))
        size = np.abs(response)
        # left_out[n] is the absolute sum of what a cut to n taps leaves out.
        left_out = np.cumsum(size[::-1])[::-1] + rest
        within = np.flatnonzero(left_out[1 : longest + 1] <= self.TOLERANCE * size.sum())
        return response[: within[0] + 1] if len(within) else None

    def reset(self):
        """Forget the filter state, for a new stream."""
        if self._response is not None:
            self._response.reset()
        self._state = np.zeros(max(len(self._a), len(self._b)) - 1, dtype=np.complex128)
        self._next = 0  # Index in the next chunk of the first sample to keep.

    def process(self, samples):
        """Return the kept samples of the filtered chunk, as complex64."""
        if self._response is not None:
            return self._response.process(samples)
        if not len(samples):
            # lfilter returns a wrong final state for an empty input.
            return np.zeros(0, dtype=np.complex64)
        filtered, self._state = signal.lfilter(self._b, self._a, samples, zi=self._state)
        kept = filtered[self._next :: self.factor]
        self._next = (self._next - len(filtered)) % self.factor
        return kept.astype(np.complex64)
