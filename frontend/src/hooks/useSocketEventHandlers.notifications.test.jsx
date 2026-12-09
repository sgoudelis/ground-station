/**
 * @license
 * Copyright (c) 2026 Efstratios Goudelis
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

import { act, renderHook } from '@testing-library/react';
import { Provider } from 'react-redux';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { store } from '../components/common/store.jsx';
import { fetchScheduledObservations } from '../components/scheduler/scheduler-slice.jsx';
import {
    clearGnssOutputsForDecoder,
    decoderOutputReceived,
    decoderProgressUpdated,
    decoderStatusChanged,
} from '../components/decoders/decoders-slice.jsx';
import {
    updateGnssFixLifecycleFromOutput,
    updateGnssFixLifecycleFromStatus,
} from '../components/waterfall/gnss-slice.jsx';
import { toast } from '../utils/toast-with-timestamp.jsx';
import { useSocketEventHandlers } from './useSocketEventHandlers.jsx';

vi.mock('../services/data-sync.js', () => ({
    initializeAppData: vi.fn(),
}));

const TOAST_KINDS = ['success', 'error', 'warning'];

const mountHandlers = () => {
    const listeners = new Map();
    const socket = {
        connected: false,
        on: vi.fn((event, handler) => listeners.set(event, handler)),
        off: vi.fn((event) => listeners.delete(event)),
        emit: vi.fn(),
    };
    const toasts = Object.fromEntries(
        TOAST_KINDS.map((kind) => [kind, vi.spyOn(toast, kind).mockImplementation(() => {})]),
    );
    // Installed before the hook mounts so both store.dispatch and useDispatch() are recorded.
    const dispatched = vi.spyOn(store, 'dispatch');
    const wrapper = ({ children }) => <Provider store={store}>{children}</Provider>;
    const { unmount } = renderHook(() => useSocketEventHandlers(socket), { wrapper });
    dispatched.mockClear();
    TOAST_KINDS.forEach((kind) => toasts[kind].mockClear());
    const send = (event, data) => act(() => listeners.get(event)(data));
    const actionTypes = () => dispatched.mock.calls.map(([action]) => action?.type);
    const toastCount = () => TOAST_KINDS.reduce((sum, kind) => sum + toasts[kind].mock.calls.length, 0);
    return { send, toasts, dispatched, actionTypes, toastCount, unmount };
};

const seedObservations = (observations) => store.dispatch({
    type: fetchScheduledObservations.fulfilled.type,
    payload: observations,
});

const observation = (overrides = {}) => ({
    id: 'obs-1',
    name: 'Morning pass',
    enabled: true,
    status: 'scheduled',
    satellite: { name: 'NOAA 19' },
    ...overrides,
});

const statusOf = (id) => store.getState().scheduler.observations.find((obs) => obs.id === id)?.status;

afterEach(() => {
    vi.restoreAllMocks();
    seedObservations([]);
});

describe('observation-status-update', () => {
    test('completed observation shows a success toast with duration and task count', () => {
        seedObservations([observation({
            task_start: '2026-11-03T08:00:00Z',
            task_end: '2026-11-03T08:02:05Z',
            tasks: [{}, {}, {}],
        })]);
        const { send, toasts, toastCount, unmount } = mountHandlers();

        send('observation-status-update', { id: 'obs-1', status: 'completed' });

        expect(statusOf('obs-1')).toBe('completed');
        expect(toastCount()).toBe(1);
        const [message, options] = toasts.success.mock.calls[0];
        expect(message.props.title).toContain('Morning pass');
        expect(message.props.body.split('\n')).toHaveLength(3);
        expect(message.props.body).toContain('NOAA 19');
        expect(message.props.body).toContain('2m 5s');
        expect(message.props.body).toContain('3');
        expect(options.autoClose).toBe(8000);
        unmount();
    });

    test('completed observation falls back to pass times and omits missing details', () => {
        seedObservations([
            observation({ id: 'short', pass: { event_start: '2026-11-03T08:00:00Z', event_end: '2026-11-03T08:00:42Z' } }),
            observation({ id: 'bare', name: '', tasks: [] }),
        ]);
        const { send, toasts, unmount } = mountHandlers();

        send('observation-status-update', { id: 'short', status: 'completed' });
        send('observation-status-update', { id: 'bare', status: 'completed' });

        const [short, bare] = toasts.success.mock.calls.map(([message]) => message.props);
        expect(short.body.split('\n')).toHaveLength(2);
        expect(short.body).toContain('42s');
        expect(short.body).not.toContain('0m');
        // No name: the satellite name stands in for it; no times or tasks: one line only.
        expect(bare.title).toContain('NOAA 19');
        expect(bare.body.split('\n')).toHaveLength(1);
        unmount();
    });

    test.each([
        ['failed', 'error', 10000],
        ['cancelled', 'warning', 6000],
    ])('%s observation shows one %s toast', (status, kind, autoClose) => {
        seedObservations([observation({ satellite: null })]);
        const { send, toasts, toastCount, unmount } = mountHandlers();

        send('observation-status-update', { id: 'obs-1', status });

        expect(statusOf('obs-1')).toBe(status);
        expect(toastCount()).toBe(1);
        const [message, options] = toasts[kind].mock.calls[0];
        expect(message.props.title).toContain('Morning pass');
        expect(typeof message.props.body).toBe('string');
        expect(options.autoClose).toBe(autoClose);
        unmount();
    });

    test.each([
        ['running status', { id: 'obs-1', status: 'running' }, 'running'],
        ['status with no toast of its own', { id: 'obs-1', status: 'constructor' }, 'constructor'],
        ['disabled observation', { id: 'disabled', status: 'completed' }, 'completed'],
        ['unknown observation', { id: 'missing', status: 'failed' }, undefined],
    ])('%s updates the store without a toast', (_label, update, expectedStatus) => {
        seedObservations([observation(), observation({ id: 'disabled', enabled: false })]);
        const { send, toastCount, unmount } = mountHandlers();

        send('observation-status-update', update);

        expect(statusOf(update.id)).toBe(expectedStatus);
        expect(toastCount()).toBe(0);
        unmount();
    });
});

describe('decoder-data', () => {
    test.each([
        ['null', null],
        ['a string', 'decoder-status'],
        ['a payload without a type', { session_id: 's' }],
        ['a non-string type', { type: 7 }],
    ])('%s is ignored', (_label, payload) => {
        const { send, dispatched, toastCount, unmount } = mountHandlers();

        send('decoder-data', payload);

        expect(dispatched).not.toHaveBeenCalled();
        expect(toastCount()).toBe(0);
        unmount();
    });

    test('unknown event type only warns', () => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const { send, dispatched, unmount } = mountHandlers();

        send('decoder-data', { type: 'decoder-mystery' });

        expect(warn).toHaveBeenCalledWith('Unknown decoder event type:', 'decoder-mystery');
        expect(dispatched).not.toHaveBeenCalled();
        unmount();
    });

    test('status of a non-GNSS decoder is stored with exactly the forwarded fields', () => {
        const { send, dispatched, unmount } = mountHandlers();
        const status = {
            type: 'decoder-status', session_id: 'notif-a', vfo: 2, status: 'decoding', mode: 'Robot 36',
            decoder_type: 'sstv', decoder_id: 'dec-1', worker_started_at: 5, timestamp: 100,
            progress: 0.4, info: { baudrate: 1200 }, ignored_field: 'not forwarded',
        };

        send('decoder-data', status);

        const { type, ignored_field, ...forwarded } = status;
        expect(dispatched.mock.calls).toEqual([[decoderStatusChanged(forwarded)]]);
        unmount();
    });

    test('starting GNSS decoder updates the fix lifecycle and clears old outputs first', () => {
        const { send, dispatched, actionTypes, unmount } = mountHandlers();
        const status = {
            type: 'decoder-status', session_id: 'notif-gnss', vfo: 1, status: 'Starting',
            decoder_type: 'gnss', decoder_id: 'gnss-1', timestamp: 100,
        };

        send('decoder-data', status);

        expect(actionTypes()).toEqual([
            updateGnssFixLifecycleFromStatus.type,
            clearGnssOutputsForDecoder.type,
            decoderStatusChanged.type,
        ]);
        expect(dispatched.mock.calls[0][0]).toEqual(updateGnssFixLifecycleFromStatus(status));
        expect(dispatched.mock.calls[1][0]).toEqual(clearGnssOutputsForDecoder({ session_id: 'notif-gnss', vfo: 1 }));
        unmount();
    });

    test('running GNSS decoder keeps its outputs', () => {
        const { send, actionTypes, unmount } = mountHandlers();

        send('decoder-data', {
            type: 'decoder-status', session_id: 'notif-gnss-run', vfo: 1, status: 'decoding',
            decoder_type: 'gnss', decoder_id: 'gnss-2', timestamp: 100,
        });

        expect(actionTypes()).toEqual([updateGnssFixLifecycleFromStatus.type, decoderStatusChanged.type]);
        unmount();
    });

    test('stale status from a replaced decoder is dropped before any side effect', () => {
        const { send, dispatched, unmount } = mountHandlers();
        send('decoder-data', {
            type: 'decoder-status', session_id: 'notif-stale', vfo: 1, status: 'decoding',
            decoder_type: 'gnss', decoder_id: 'new', timestamp: 200,
        });
        dispatched.mockClear();

        send('decoder-data', {
            type: 'decoder-status', session_id: 'notif-stale', vfo: 1, status: 'closed',
            decoder_type: 'gnss', decoder_id: 'old', timestamp: 100,
        });

        expect(dispatched).not.toHaveBeenCalled();
        expect(store.getState().decoders.active['notif-stale_vfo1'].decoder_id).toBe('new');
        unmount();
    });

    test('progress is stored with exactly the forwarded fields', () => {
        const { send, dispatched, unmount } = mountHandlers();
        const progress = {
            type: 'decoder-progress', session_id: 'notif-a', decoder_id: 'dec-1', vfo: 2,
            progress: 0.7, timestamp: 101, info: { line: 12 }, ignored_field: 'not forwarded',
        };

        send('decoder-data', progress);

        const { type, ignored_field, ...forwarded } = progress;
        expect(dispatched.mock.calls).toEqual([[decoderProgressUpdated(forwarded)]]);
        unmount();
    });

    test('text output is stored without a toast', () => {
        const { send, dispatched, toastCount, unmount } = mountHandlers();
        const output = {
            type: 'decoder-output', session_id: 'notif-a', vfo: 2, decoder_type: 'aprs',
            output: { text: 'N0CALL>APRS' }, timestamp: 102,
        };

        send('decoder-data', output);

        expect(dispatched.mock.calls).toEqual([[decoderOutputReceived(output)]]);
        expect(toastCount()).toBe(0);
        unmount();
    });

    test('GNSS output updates the fix lifecycle before it is stored', () => {
        const { send, dispatched, toastCount, unmount } = mountHandlers();
        const output = {
            type: 'decoder-output', session_id: 'notif-gnss', vfo: 1, decoder_type: 'gnss',
            output: { fix: { lat: 1, lon: 2 } }, timestamp: 103,
        };

        send('decoder-data', output);

        expect(dispatched.mock.calls).toEqual([
            [updateGnssFixLifecycleFromOutput(output)],
            [decoderOutputReceived(output)],
        ]);
        expect(toastCount()).toBe(0);
        unmount();
    });

    test.each([
        ['GeoScan image', 'geoscanimage', { image_data: 'QUJD', format: 'image/jpeg', filename: 'geo.jpg' }, 1],
        ['GeoScan output without an image', 'geoscanimage', { filename: 'geo.jpg' }, 0],
        ['SSTV image', 'sstv', { image_data: 'QUJD', format: 'image/png', filename: 'sstv.png' }, 0],
    ])('%s output is stored and shows %i toast(s)', (_label, decoderType, output, expectedToasts) => {
        const { send, toasts, toastCount, actionTypes, unmount } = mountHandlers();

        send('decoder-data', {
            type: 'decoder-output', session_id: 'notif-img', vfo: 1, decoder_type: decoderType,
            output, timestamp: 104,
        });

        expect(actionTypes()).toEqual([decoderOutputReceived.type]);
        expect(toastCount()).toBe(expectedToasts);
        if (expectedToasts) {
            const [message, options] = toasts.success.mock.calls[0];
            const [text, image] = message.props.children;
            expect(text.props.body).toBe('GEOSCANIMAGE: geo.jpg');
            expect(image.props.src).toBe('data:image/jpeg;base64,QUJD');
            expect(image.props.alt).toBe('geo.jpg');
            expect(options.autoClose).toBe(10000);
        }
        unmount();
    });
});
