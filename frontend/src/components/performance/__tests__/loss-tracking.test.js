import { describe, expect, it } from 'vitest';
import { collectLossSources, lossAlerts, NEW_LOSS_WINDOW_S, updateLossTracking } from '../loss-tracking.js';
import reducer, { clearMetrics, setDialogOpen, updateMetrics } from '../performance-slice.jsx';

const snapshot = (timestamp, worker = {}, recorder = null) => ({
    timestamp,
    sdrs: {
        'sdr-1': {
            worker: { stats: worker },
            recorders: recorder ? { 'session-1': recorder } : {},
        },
    },
});

const recording = (stats, name = 'NOAA-19_20261210') => ({ recording_name: name, stats });

describe('collectLossSources', () => {
    it('keeps receiver loss and the loss a recorder saw as separate sources', () => {
        const sources = collectLossSources(snapshot(1, { overflows: 3, lost_samples: 900 }, recording({
            sample_gap_events: 4, missing_samples: 2000, missing_chunks: 1,
        })));

        expect(sources).toEqual({
            'sdr:sdr-1': { kind: 'sdr', sdrId: 'sdr-1', counters: { overflows: 3, lostSamples: 900 } },
            'recording:sdr-1:session-1': {
                kind: 'recording',
                sdrId: 'sdr-1',
                recordingName: 'NOAA-19_20261210',
                counters: { gaps: 4, missingSamples: 2000, missingChunks: 1 },
            },
        });
    });

    it('reads the Airspy device loss and marks counters a worker does not report', () => {
        const sources = collectLossSources(snapshot(1, { dropped_samples: 500 }));
        expect(sources['sdr:sdr-1'].counters).toEqual({ overflows: null, lostSamples: 500 });

        expect(collectLossSources(snapshot(1, {}))['sdr:sdr-1'].counters)
            .toEqual({ overflows: null, lostSamples: null });
    });

    it('names a recording by its id when the metrics carry no file name', () => {
        const sources = collectLossSources(snapshot(1, {}, {}));
        expect(sources['recording:sdr-1:session-1']).toMatchObject({
            recordingName: 'session-1',
            counters: { gaps: null, missingSamples: null, missingChunks: null },
        });
    });

    it('returns nothing for an empty snapshot', () => {
        expect(collectLossSources(null)).toEqual({});
        expect(collectLossSources({ sdrs: { 'sdr-1': null } })).toEqual({
            'sdr:sdr-1': { kind: 'sdr', sdrId: 'sdr-1', counters: { overflows: null, lostSamples: null } },
        });
        const withoutRecorder = collectLossSources({ sdrs: { 'sdr-1': { recorders: { 'session-1': null } } } });
        expect(withoutRecorder['recording:sdr-1:session-1'].counters)
            .toEqual({ gaps: null, missingSamples: null, missingChunks: null });
    });
});

describe('updateLossTracking and lossAlerts', () => {
    const track = (snapshots) => snapshots.reduce(updateLossTracking, {});

    it('treats loss already present in the first snapshot as earlier', () => {
        // Even with a timestamp inside the window, a baseline is never new.
        const tracked = track([snapshot(5, { overflows: 2, lost_samples: 50 })]);

        expect(tracked['sdr:sdr-1'].lastIncreaseAt).toBeNull();
        expect(lossAlerts(tracked, 5)).toEqual([
            expect.objectContaining({ key: 'sdr:sdr-1', isNew: false }),
        ]);
    });

    it('marks a loss new while it grows and earlier once it has not grown for the window', () => {
        const tracked = track([
            snapshot(100, { overflows: 2, lost_samples: 50 }),
            snapshot(101, { overflows: 3, lost_samples: 50 }),
            snapshot(105, { overflows: 3, lost_samples: 50 }),
        ]);

        expect(tracked['sdr:sdr-1'].lastIncreaseAt).toBe(101);
        expect(lossAlerts(tracked, 101 + NEW_LOSS_WINDOW_S)[0].isNew).toBe(true);
        expect(lossAlerts(tracked, 101 + NEW_LOSS_WINDOW_S + 1)[0].isNew).toBe(false);
    });

    it('notices a rise in any one counter', () => {
        const tracked = track([
            snapshot(100, {}, recording({ sample_gap_events: 1, missing_samples: 10, missing_chunks: 0 })),
            snapshot(101, {}, recording({ sample_gap_events: 1, missing_samples: 10, missing_chunks: 1 })),
        ]);

        expect(tracked['recording:sdr-1:session-1'].lastIncreaseAt).toBe(101);
    });

    it('starts a new baseline when the counters go down, as for a new stream', () => {
        const tracked = track([
            snapshot(100, { overflows: 2, lost_samples: 50 }),
            snapshot(101, { overflows: 5, lost_samples: 80 }),
            snapshot(102, { overflows: 1, lost_samples: 90 }),
        ]);

        expect(tracked['sdr:sdr-1'].lastIncreaseAt).toBeNull();
        expect(lossAlerts(tracked, 102)[0].isNew).toBe(false);
    });

    it('never marks a loss new from a snapshot without a timestamp', () => {
        const tracked = track([snapshot(100, { overflows: 1 }), { ...snapshot(0, { overflows: 2 }), timestamp: undefined }]);

        expect(tracked['sdr:sdr-1'].lastIncreaseAt).toBeNull();
        expect(updateLossTracking(tracked, null)).toEqual({});
    });

    it('drops a source that left the snapshot and alerts only on actual loss', () => {
        const tracked = track([
            snapshot(100, { overflows: 1 }, recording({ sample_gap_events: 1 })),
            snapshot(101, { overflows: 0, lost_samples: 0 }),
        ]);

        expect(Object.keys(tracked)).toEqual(['sdr:sdr-1']);
        expect(lossAlerts(tracked, 101)).toEqual([]);
        expect(lossAlerts(undefined, 101)).toEqual([]);
    });
});

describe('performance slice', () => {
    it('tracks loss on each snapshot and restarts the baseline when the dialog opens or closes', () => {
        let state = reducer(undefined, setDialogOpen(true));
        state = reducer(state, updateMetrics(snapshot(100, { overflows: 1 })));
        state = reducer(state, updateMetrics(snapshot(101, { overflows: 2 })));
        expect(state.lossTracking['sdr:sdr-1'].lastIncreaseAt).toBe(101);

        // A rise across a closed dialog may be old, so it is not reported as new.
        state = reducer(state, setDialogOpen(false));
        expect(state.lossTracking).toEqual({});
        state = reducer(state, setDialogOpen(true));
        state = reducer(state, updateMetrics(snapshot(500, { overflows: 9 })));
        expect(state.lossTracking['sdr:sdr-1'].lastIncreaseAt).toBeNull();

        state = reducer(state, clearMetrics());
        expect(state.lossTracking).toEqual({});
    });
});
