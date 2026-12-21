import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { ThemeProvider } from '@mui/material/styles';
import { beforeEach, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import { setupTheme } from '../../../theme.js';
import WaterfallSettings from '../settings-column.jsx';
import reducer from '../waterfall-slice.jsx';
import vfoReducer, { setSelectedVFOTab } from '../vfo-marker/vfo-slice.jsx';
import backendSyncMiddleware, { setSocketForMiddleware } from '../vfo-marker/vfo-middleware.jsx';
import decodersReducer from '../../decoders/decoders-slice.jsx';
import continuousReducer from '../../scheduler/continuous-observations-slice.js';
import schedulerReducer from '../../scheduler/scheduler-slice.jsx';

const { socket, audio, fixed } = vi.hoisted(() => ({
    socket: { id: 'browser', connected: true, emit: vi.fn() },
    // The same functions on every render, as the real audio provider gives them.
    audio: { setVfoMute: () => {}, getAudioBufferLength: () => 0, getVfoAudioLevel: () => 0, getVfoRfPower: () => null },
    fixed: {
        sdrs: { sdrs: [{ id: 'sdr-a', name: 'SDR a', type: 'rtlsdr' }] },
        preferences: { preferences: [] },
        filebrowser: { playbackRecordings: [] },
        targetSatTrack: {},
        trackerInstances: { instances: [] },
    },
}));

vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));
vi.mock('../../common/common.jsx', () => ({
    TitleBar: ({ children }) => children,
    getClassNamesBasedOnGridEditing: () => '',
}));
vi.mock('../../dashboard/audio-provider.jsx', () => ({ useAudio: () => audio }));
vi.mock('../background-stream-control.jsx', () => ({ default: () => null }));
vi.mock('../settings-frequency.jsx', () => ({ default: () => null }));
vi.mock('../settings-fft.jsx', () => ({ default: () => null }));
vi.mock('../settings-recording.jsx', () => ({ default: () => null }));
vi.mock('../settings-playback.jsx', () => ({ default: () => null }));
vi.mock('../../../utils/toast-with-timestamp.jsx', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

beforeEach(() => {
    socket.emit.mockReset();
    socket.emit.mockImplementation((_event, _request, callback) => callback?.({ success: true, data: {} }));
    setSocketForMiddleware(socket);
});

// The settings column with the real VFO panel, the real store slices and the middleware that
// sends VFO changes to the backend.
function panel(vfo = {}) {
    const store = configureStore({
        reducer: {
            waterfall: reducer, vfo: vfoReducer, decoders: decodersReducer,
            continuousObservations: continuousReducer, scheduler: schedulerReducer,
            sdrs: () => fixed.sdrs, preferences: () => fixed.preferences, filebrowser: () => fixed.filebrowser,
            targetSatTrack: () => fixed.targetSatTrack, trackerInstances: () => fixed.trackerInstances,
        },
        preloadedState: {
            waterfall: { ...reducer(undefined, { type: '@@INIT' }), selectedSDRId: 'sdr-a', isStreaming: true },
            vfo: { ...vfoReducer(undefined, { type: '@@INIT' }), ...vfo },
        },
        middleware: (getDefault) => getDefault({ serializableCheck: false, immutableCheck: false }).concat(backendSyncMiddleware),
    });
    render(<Provider store={store}><ThemeProvider theme={setupTheme()}>
        <WaterfallSettings />
    </ThemeProvider></Provider>);
    socket.emit.mockClear();
    return store;
}

const sent = () => socket.emit.mock.calls
    .filter(([, request]) => request?.cmd === 'update-vfo-parameters')
    .map(([, request]) => request.data);

it('selects the VFO that is activated from the tab that was open from the start', () => {
    const store = panel();
    expect(store.getState().vfo.selectedVFOTab).toBe(0);
    expect(store.getState().vfo.selectedVFO).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Activate VFO' }));

    expect(store.getState().vfo.vfoActive[1]).toBe(true);
    expect(store.getState().vfo.selectedVFO).toBe(1);
    const updates = sent();
    expect(updates[0]).toEqual({ vfoNumber: 1, selected: true });
    expect(updates[1]).toMatchObject({ vfoNumber: 1, active: true, selected: true });
    expect(updates).toHaveLength(2);
});

it('does not select a VFO again that is selected already', () => {
    const store = panel({ selectedVFO: 1 });

    fireEvent.click(screen.getByRole('button', { name: 'Activate VFO' }));

    expect(store.getState().vfo.selectedVFO).toBe(1);
    const updates = sent();
    expect(updates).toHaveLength(1);
    expect(updates[0]).toMatchObject({ vfoNumber: 1, active: true, selected: true });
});

it('takes the selection from another VFO to the one that is activated', () => {
    // The open tab follows the selected VFO, so the page does not get here on its own.
    const store = panel({ selectedVFO: 3 });
    act(() => { store.dispatch(setSelectedVFOTab(0)); });
    socket.emit.mockClear();

    fireEvent.click(screen.getByRole('button', { name: 'Activate VFO' }));

    expect(store.getState().vfo.selectedVFO).toBe(1);
    expect(sent()[0]).toEqual({ vfoNumber: 1, selected: true });
});

it('leaves the selection alone when a VFO is deactivated', () => {
    const store = panel({ selectedVFO: 1, vfoActive: { 1: true, 2: false, 3: false, 4: false } });

    fireEvent.click(screen.getByRole('button', { name: 'Deactivate VFO' }));

    expect(store.getState().vfo.vfoActive[1]).toBe(false);
    expect(store.getState().vfo.selectedVFO).toBe(1);
    expect(sent().some((update) => 'selected' in update && Object.keys(update).length === 2)).toBe(false);
});
