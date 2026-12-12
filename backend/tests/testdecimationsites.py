"""Decoders that decimate raw IQ give the same samples however the stream is chunked.

A decimation filter that starts again on each chunk, and picks its kept samples from
the start of each chunk, puts a transient and a timing slip at every chunk boundary.
"""

import importlib
import queue
from collections import deque
from types import SimpleNamespace

import numpy as np
import pytest
from scipy import signal

from pipeline.config.decoderconfigservice import DecoderConfigService

pytestmark = pytest.mark.unit

LENGTHS = [4097, 1, 30, 607, 10_000, 2048, 333]


def _decoder(module_name, class_name, config_name):
    module = importlib.import_module(module_name)
    return getattr(module, class_name)(
        queue.Queue(),
        queue.Queue(),
        "decimation-test",
        DecoderConfigService().get_config(config_name),
        vfo=1,
    )


def _packet_decoder(module_name, class_name, config_name):
    pytest.importorskip("gnuradio")  # Present in the container image.
    decoder = _decoder(module_name, class_name, config_name)
    rate, bandwidth, factor = 2_400_000, 20_000, 31
    # As the decoder's run loop sets it up.
    decoder.decimation_filter = decoder._design_decimation_filter(factor, bandwidth, rate)
    taps = signal.firwin(1001, bandwidth / 2, fs=rate)
    return lambda samples: decoder._decimate_iq(samples, factor), taps, factor


def fsk():
    return _packet_decoder("demodulators.fskdecoder", "FSKDecoder", "fsk")


def bpsk():
    return _packet_decoder("demodulators.bpskdecoder", "BPSKDecoder", "bpsk")


def aprs():
    pytest.importorskip("gnuradio")
    decoder = _decoder("demodulators.aprsdecoder", "APRSDecoder", "aprs")
    decoder._initialize_dsp(2_400_000, 144_000_000, {"center_freq": 144_390_000})
    taps = signal.firwin(1001, decoder.INTERNAL_RF_BANDWIDTH / 2, fs=2_400_000)
    return decoder._decimate_iq, taps, 50


def gnss():
    decoder = _decoder("demodulators.gnsssdrdecoder", "GNSSSdrDecoder", "gnss")
    decoder.gnss_sample_rate = 2_000_000
    decoder._configure_sample_rate_path(10_000_000, 2_000_000)
    taps = signal.firwin(101, 1_000_000, fs=10_000_000)
    return decoder._decimate_iq, taps, 5


@pytest.mark.parametrize("site", [fsk, bpsk, aprs, gnss], ids=lambda site: site.__name__)
def test_chunked_decimation_matches_filtering_the_whole_stream(site):
    decimate, taps, factor = site()
    samples = (
        np.random.default_rng(4).standard_normal((sum(LENGTHS), 2)).view(np.complex128)[:, 0]
    ).astype(np.complex64)
    expected = signal.lfilter(taps, 1, samples)[::factor]

    pieces, start = [], 0
    for length in LENGTHS:
        pieces.append(decimate(samples[start : start + length]))
        start += length
    decimated = np.concatenate(pieces)

    assert len(decimated) == len(expected)
    assert np.max(np.abs(decimated - expected)) < 1e-5 * np.max(np.abs(expected))


class _ScriptedIQ:
    """Finite input for exercising decoder loops without a hardware process."""

    def __init__(self, chunks):
        self.chunks = deque(chunks)
        self.decoder = None

    def get(self, **_kwargs):
        if not self.chunks:
            self.decoder.running.value = 0
            raise queue.Empty
        chunk = self.chunks.popleft()
        if chunk is None:
            # A timeout alone does not mean any signal samples were lost.
            raise queue.Empty
        return chunk


BREAKS = [
    "discontinuity",
    "stream_discontinuity",
    "sequence",
    "sample_index",
    "stream_restart",
    "inactive",
    "missing_vfo",
    "out_of_band",
    "empty_gap",
]
CONTINUOUS = ["consecutive", "without_metadata", "empty", "timeout"]


def _segment_chunks(kind, boundary):
    rate = 10_000_000 if kind == "gnss" else 2_400_000
    bandwidth = 2_000_000 if kind == "gnss" else 20_000
    count = 4097  # Not a multiple of any of the four decimation factors.
    state = {"active": True, "center_freq": 100e6, "bandwidth": bandwidth}

    def chunk(value, sequence, start, count=count):
        return {
            "samples": np.full(count, value, dtype=np.complex64),
            "center_freq": 100e6,
            "sample_rate": rate,
            "vfo_states": {1: state.copy()},
            "iq_sequence": sequence,
            "stream_start_sample": start,
            "stream_sample_count": count,
        }

    first, last = chunk(1.0, 1, 0), chunk(0.0, 2, count)
    chunks = [first, last]
    if boundary in ("discontinuity", "stream_discontinuity"):
        last[boundary] = True  # Unknown-size loss: the sample index need not jump.
    elif boundary == "sequence":
        last["iq_sequence"] = 3
    elif boundary == "sample_index":
        last["stream_start_sample"] += 123
    elif boundary == "stream_restart":
        last.update(iq_sequence=1, stream_start_sample=0)
    elif boundary in ("inactive", "missing_vfo", "out_of_band"):
        skipped = chunk(1.0, 2, count)
        if boundary == "inactive":
            skipped["vfo_states"][1]["active"] = False
        elif boundary == "missing_vfo":
            skipped["vfo_states"] = {}
        else:
            skipped["vfo_states"][1]["center_freq"] += 2 * rate
        last.update(iq_sequence=3, stream_start_sample=2 * count)
        chunks.insert(1, skipped)
    elif boundary in ("empty", "empty_gap"):
        empty = chunk(0.0, 2, count, count=0)
        empty["discontinuity"] = boundary == "empty_gap"
        last["iq_sequence"] = 3
        chunks.insert(1, empty)
    elif boundary == "timeout":
        chunks.insert(1, None)
    elif boundary == "without_metadata":
        for item in chunks:
            for name in ("iq_sequence", "stream_start_sample", "stream_sample_count"):
                item.pop(name)
    return chunks


def _run_segment_decoder(monkeypatch, kind, chunks):
    names = {
        "fsk": "FSKDecoder",
        "bpsk": "BPSKDecoder",
        "aprs": "APRSDecoder",
        "gnss": "GNSSSdrDecoder",
    }
    module_name = "gnsssdrdecoder" if kind == "gnss" else f"{kind}decoder"
    module = importlib.import_module(f"demodulators.{module_name}")
    iq = _ScriptedIQ(chunks)
    overrides = {"baudrate": 9600} if kind in ("fsk", "bpsk") else {}
    config = DecoderConfigService().get_config(kind, overrides=overrides)
    decoder = getattr(module, names[kind])(iq, queue.Queue(), "segment-test", config, vfo=1)
    iq.decoder = decoder
    outputs = []

    def consume(samples, *_args):
        outputs.append(samples.copy())
        if len(outputs) == 2:
            decoder.running.value = 0

    if kind == "gnss":
        # Exercise the actual GNSS ingest loop without starting gnss-sdr or ZMQ.
        decoder.gnss_sample_rate = 2_000_000
        decoder.zmq_startup_delay_s = 0
        monkeypatch.setattr(module, "setproctitle", SimpleNamespace(setproctitle=lambda *_: None))
        monkeypatch.setattr(module, "shutil", SimpleNamespace(which=lambda *_: "gnss-sdr"))
        monkeypatch.setattr(
            module,
            "subprocess",
            SimpleNamespace(
                Popen=lambda *_args, **_kwargs: SimpleNamespace(poll=lambda: None),
                PIPE=-1,
                STDOUT=-2,
            ),
        )
        monkeypatch.setattr(decoder, "_prepare_runtime", lambda: None)
        monkeypatch.setattr(decoder, "_cleanup_runtime", lambda: None)
        monkeypatch.setattr(decoder, "_gnss_command", lambda: ["gnss-sdr"])
        monkeypatch.setattr(decoder, "_read_gnss_stdout", lambda: None)

        def write(payload, count):
            consume(np.frombuffer(payload, dtype=np.complex64))
            return count, 0, 0, 0, 0

        monkeypatch.setattr(decoder, "_write_zmq_payload", write)
    else:
        monkeypatch.setattr(module, "HAS_SETPROCTITLE", False)
        monkeypatch.setattr(
            module,
            f"{kind.upper()}Flowgraph",
            lambda **_kwargs: SimpleNamespace(
                process_samples=consume,
                flush_buffer=lambda *_args: None,
            ),
        )
    decoder.run()
    if kind == "gnss":
        decoder.gnss_stdout_thread.join(timeout=1)
    assert decoder.stats["errors"] == 0
    assert len(outputs) == 2
    return decoder.decimation_filter, outputs


@pytest.mark.parametrize("kind", ["fsk", "bpsk", "aprs", "gnss"])
@pytest.mark.parametrize("boundary", BREAKS + CONTINUOUS)
def test_decoder_loop_resets_only_at_a_signal_segment_boundary(monkeypatch, kind, boundary):
    if kind != "gnss":
        pytest.importorskip("gnuradio")
    chunks = _segment_chunks(kind, boundary)
    decimator, outputs = _run_segment_decoder(monkeypatch, kind, chunks)
    first, last = chunks[0]["samples"], chunks[-1]["samples"]
    expected_first = signal.lfilter(decimator.taps, 1, first)[:: decimator.factor]
    if boundary in BREAKS:
        # A fresh zero-valued segment must not contain the old signal's FIR tail,
        # and its first sample must be kept rather than continuing the old phase.
        expected_last = signal.lfilter(decimator.taps, 1, last)[:: decimator.factor]
    else:
        whole = signal.lfilter(decimator.taps, 1, np.concatenate((first, last)))[
            :: decimator.factor
        ]
        expected_last = whole[len(expected_first) :]
    np.testing.assert_allclose(outputs[0], expected_first, rtol=0, atol=1e-6)
    np.testing.assert_allclose(outputs[1], expected_last, rtol=0, atol=1e-6)
