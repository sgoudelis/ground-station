"""The IQ recorder writes gaps in the sample stream to the recording's metadata."""

import json
import queue

import numpy as np
import pytest

from demodulators import iqrecorder

RATE = 48_000


def _chunk(chunk_id, start, count, **extra):
    """One stream message whose samples carry their own stream position."""
    return {
        "samples": np.arange(start, start + count).astype(np.complex64),
        "center_freq": 100e6,
        "sample_rate": RATE,
        "timestamp": 1_700_000_000.0,
        "stream_chunk_id": chunk_id,
        "stream_start_sample": start,
        "stream_sample_count": count,
        **extra,
    }


def _record(tmp_path, chunks, **options):
    """Record the chunks and return (metadata, recorded samples)."""
    iq_queue: queue.Queue = queue.Queue()
    path = tmp_path / "recording"
    recorder = iqrecorder.IQRecorder(iq_queue, None, "session", str(path), **options)
    recorder.start()
    for chunk in chunks:
        iq_queue.put(chunk)
    # The recorder polls its queue; wait until it has taken everything.
    for _ in range(500):
        if recorder.stats["iq_chunks_in"] == len(chunks):
            break
        recorder.join(0.01)
    recorder.stop()

    metadata = json.loads((tmp_path / "recording.sigmf-meta").read_text())
    samples = np.fromfile(tmp_path / "recording.sigmf-data", dtype=np.complex64)
    return metadata, samples


def _gaps(metadata):
    return [item for item in metadata["annotations"] if item.get("core:label") == "gap"]


def test_gap_in_the_stream_is_annotated_where_it_falls_in_the_file(tmp_path):
    # 600 samples, 250 lost, then 1024 more: the layout the worker produces at an overflow.
    metadata, samples = _record(
        tmp_path,
        [
            _chunk(0, 0, 600),
            _chunk(1, 850, 1024, stream_discontinuity=True, stream_lost_samples=250),
        ],
    )

    assert _gaps(metadata) == [
        {
            "core:sample_start": 600,
            "core:label": "gap",
            "core:comment": "250 samples missing from the stream before this sample",
            "gs:missing_samples": 250,
            "gs:missing_seconds": 250 / RATE,
        }
    ]
    # The file holds exactly what was received: nothing is filled in.
    assert len(samples) == 600 + 1024
    assert samples[599].real == 599 and samples[600].real == 850
    stats = metadata["global"]["gs:recorder_stats"]
    assert (stats["sample_gap_events"], stats["missing_samples"]) == (1, 250)


def test_chunk_dropped_on_the_way_to_the_recorder_is_annotated_too(tmp_path):
    # Chunk 1 never arrives, so nothing flags the loss; the index jump shows it.
    metadata, _samples = _record(tmp_path, [_chunk(0, 0, 1024), _chunk(2, 2048, 1024)])

    gaps = _gaps(metadata)
    assert [(gap["core:sample_start"], gap["gs:missing_samples"]) for gap in gaps] == [(1024, 1024)]


def test_loss_of_unknown_size_is_annotated_without_a_count(tmp_path):
    metadata, _samples = _record(
        tmp_path,
        [
            _chunk(0, 0, 600),
            _chunk(1, 600, 1024, stream_discontinuity=True, stream_lost_samples=0),
        ],
    )

    assert _gaps(metadata) == [
        {
            "core:sample_start": 600,
            "core:label": "gap",
            "core:comment": "Samples missing from the stream before this sample (count unknown)",
        }
    ]
    stats = metadata["global"]["gs:recorder_stats"]
    assert stats["sample_gap_events"] == 1
    # The event is known, but there is no measured sample count to invent.
    assert stats["missing_samples"] == 0


def test_continuous_stream_has_no_gap_annotations(tmp_path):
    metadata, _samples = _record(tmp_path, [_chunk(0, 0, 1024), _chunk(1, 1024, 1024)])

    assert _gaps(metadata) == []
    assert "gs:gap_annotations_truncated" not in metadata["global"]


def test_gap_position_is_in_recorded_samples_when_decimating(tmp_path):
    metadata, samples = _record(
        tmp_path,
        [_chunk(0, 0, 1000), _chunk(1, 1500, 1000)],
        decimation_factor=4,
    )

    # 1000 input samples are 250 in the file; the count stays in input samples.
    gaps = _gaps(metadata)
    assert [(gap["core:sample_start"], gap["gs:missing_samples"]) for gap in gaps] == [(250, 500)]
    assert len(samples) == 500


@pytest.mark.parametrize("unknown_size", [False, True], ids=["measured", "unknown"])
def test_gap_annotations_are_capped(tmp_path, monkeypatch, unknown_size):
    monkeypatch.setattr(iqrecorder, "MAX_GAP_ANNOTATIONS", 2)
    chunks = [
        _chunk(
            index,
            index * (100 if unknown_size else 200),
            100,
            stream_discontinuity=index > 0,
            stream_lost_samples=0 if unknown_size else 100,
        )
        for index in range(5)
    ]

    metadata, _samples = _record(tmp_path, chunks)

    assert len(_gaps(metadata)) == 2
    assert metadata["global"]["gs:gap_annotations_truncated"] is True
    # The stats still count every gap.
    assert metadata["global"]["gs:recorder_stats"]["sample_gap_events"] == 4
    assert metadata["global"]["gs:recorder_stats"]["missing_samples"] == (
        0 if unknown_size else 400
    )


def _stream(count, seed=1):
    """Complex noise standing in for a received band."""
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def _record_in_chunks(tmp_path, name, stream, sizes, factor):
    chunks, start = [], 0
    for index, size in enumerate(sizes):
        chunk = _chunk(index, start, size)
        chunk["samples"] = stream[start : start + size]
        chunks.append(chunk)
        start += size
    folder = tmp_path / name
    folder.mkdir()
    return _record(folder, chunks, decimation_factor=factor)


@pytest.mark.parametrize("factor", [4, 10])
def test_a_decimated_recording_does_not_depend_on_how_the_stream_was_chunked(tmp_path, factor):
    # Chunk sizes that the factor does not divide, as at 2.4 MS/s with a factor of 10.
    sizes = [1001, 0, 777, 1500, 2048]
    stream = _stream(sum(sizes))

    _metadata, chunked = _record_in_chunks(tmp_path, "chunked", stream, sizes, factor)
    _metadata, whole = _record_in_chunks(tmp_path, "whole", stream, [sum(sizes)], factor)

    # One output sample for every factor input samples, from the first one on.
    assert len(chunked) == len(whole) == -(-sum(sizes) // factor)
    np.testing.assert_allclose(chunked, whole, rtol=0, atol=1e-5)


@pytest.mark.parametrize("factor", [4, 10])
@pytest.mark.parametrize(
    "boundary", ["measured_gap", "unknown_gap", "empty_gap", "retune", "rate", "rewind"]
)
def test_decimation_starts_fresh_at_a_stream_boundary(tmp_path, factor, boundary):
    # This length also leaves the old decimation clock partway through its cycle.
    count = 1001
    first = _chunk(0, 0, count)
    first["samples"] = np.ones(count, dtype=np.complex64)
    second = _chunk(1, count, count)
    second["samples"] = np.zeros(count, dtype=np.complex64)
    chunks = [first, second]
    if boundary == "measured_gap":
        # A dropped queue message need not have an explicit discontinuity flag.
        second["stream_start_sample"] += 1000
    elif boundary == "unknown_gap":
        second.update(stream_discontinuity=True, stream_lost_samples=0)
    elif boundary == "empty_gap":
        # An empty notification must survive until the next samples are written.
        second["stream_chunk_id"] = 2
        chunks.insert(1, _chunk(1, count, 0, stream_discontinuity=True))
    elif boundary == "retune":
        second["center_freq"] += 1e6
    elif boundary == "rate":
        second["sample_rate"] = 2 * RATE
    else:
        second.update(stream_chunk_id=0, stream_start_sample=0)

    metadata, samples = _record(tmp_path, chunks, decimation_factor=factor)

    # Silence in a new segment cannot contain the previous segment's filter tail.
    position = -(-count // factor)
    np.testing.assert_array_equal(samples[position:], 0)
    # Each independent segment starts at its first input sample, regardless of
    # the number of input samples consumed before the boundary.
    assert len(samples) == 2 * position
    if "gap" in boundary:
        assert _gaps(metadata)[0]["core:sample_start"] == position
    elif boundary in {"retune", "rate"}:
        assert metadata["captures"][1]["core:sample_start"] == position


@pytest.mark.parametrize(
    "offset, level",
    [
        # Well inside the recorded band: kept at its level, also across chunk boundaries.
        (RATE / 40, (0.99, 1.01)),
        # Just outside it: filtered out, not folded into the band at -0.03 * RATE.
        (RATE * 0.07, (0.0, 0.01)),
    ],
    ids=["in band", "out of band"],
)
def test_decimation_keeps_the_band_and_removes_what_would_fold_into_it(tmp_path, offset, level):
    factor, count = 10, 4096 * 6
    tone = np.exp(2j * np.pi * offset / RATE * np.arange(count)).astype(np.complex64)

    _metadata, samples = _record_in_chunks(tmp_path, "tone", tone, [4096] * 6, factor)

    # The first samples are the filter filling up.
    magnitude = np.abs(samples[30:])
    assert level[0] <= magnitude.min() and magnitude.max() <= level[1]
