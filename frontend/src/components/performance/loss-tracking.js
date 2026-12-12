/**
 * @license
 * Copyright (c) 2025 Efstratios Goudelis
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program. If not, see <https://www.gnu.org/licenses/>.
 *
 */

// A loss counts as new while its counter rose within this many seconds of the latest snapshot.
export const NEW_LOSS_WINDOW_S = 10;

const counter = (value) => value ?? null;

/**
 * The loss counters in a metrics snapshot: one source per SDR worker and one per IQ recording.
 *
 * Loss at the receiver and loss a recorder observes are separate sources. A recorder also
 * sees chunks dropped between the worker and itself, so the two are never added together.
 * A counter the worker does not report is null.
 */
export function collectLossSources(metrics) {
    const sources = {};
    Object.entries(metrics?.sdrs || {}).forEach(([sdrId, sdr]) => {
        const stats = sdr?.worker?.stats || {};
        sources[`sdr:${sdrId}`] = {
            kind: 'sdr',
            sdrId,
            counters: {
                overflows: counter(stats.overflows),
                // The Airspy workers report their device's loss as dropped_samples.
                lostSamples: counter(stats.lost_samples ?? stats.dropped_samples),
            },
        };
        Object.entries(sdr?.recorders || {}).forEach(([recorderId, recorder]) => {
            const recorderStats = recorder?.stats || {};
            sources[`recording:${sdrId}:${recorderId}`] = {
                kind: 'recording',
                sdrId,
                recordingName: recorder?.recording_name || recorderId,
                counters: {
                    gaps: counter(recorderStats.sample_gap_events),
                    missingSamples: counter(recorderStats.missing_samples),
                    missingChunks: counter(recorderStats.missing_chunks),
                },
            };
        });
    });
    return sources;
}

/**
 * Track when each source's loss counters last rose, from one snapshot to the next.
 *
 * A source seen for the first time, or whose counters went down (a new stream or recording
 * under the same id), starts a new baseline: what it already shows was lost before these
 * snapshots began, so it is not new.
 */
export function updateLossTracking(previous, metrics) {
    const timestamp = metrics?.timestamp ?? null;
    const tracked = {};
    Object.entries(collectLossSources(metrics)).forEach(([key, source]) => {
        const before = previous?.[key];
        const names = Object.keys(source.counters);
        const now = (name) => source.counters[name] ?? 0;
        const then = (name) => before.counters[name] ?? 0;
        let lastIncreaseAt = null;
        if (before && !names.some((name) => now(name) < then(name))) {
            lastIncreaseAt = names.some((name) => now(name) > then(name))
                ? timestamp
                : before.lastIncreaseAt;
        }
        tracked[key] = { ...source, lastIncreaseAt };
    });
    return tracked;
}

/** The sources that have lost samples, each marked new or earlier as of `timestamp`. */
export function lossAlerts(tracked, timestamp) {
    return Object.entries(tracked || {})
        .filter(([, source]) => Object.values(source.counters).some((value) => value > 0))
        .map(([key, source]) => ({
            key,
            ...source,
            isNew: source.lastIncreaseAt !== null
                && timestamp - source.lastIncreaseAt <= NEW_LOSS_WINDOW_S,
        }));
}
