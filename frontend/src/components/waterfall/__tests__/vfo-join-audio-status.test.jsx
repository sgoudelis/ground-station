import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { ThemeProvider } from '@mui/material/styles';
import { beforeEach, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import { setupTheme } from '../../../theme.js';
import WaterfallSettings from '../settings-column.jsx';
import reducer from '../waterfall-slice.jsx';
import vfoReducer, { addStreamingVFO, restoreReceivingSession } from '../vfo-marker/vfo-slice.jsx';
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

// The settings column with the real VFO panel and the real store slices.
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

// A reception that runs in the background: VFO 1 decodes packets and sends no audio, VFO 2 is an FM voice channel.
const running = {
    session_id: 'receiving-1',
    vfos: {
        1: { active: true, decoder: 'fsk', center_freq: 437100000, bandwidth: 25000 },
        2: { active: true, selected: true, modulation: 'FM', center_freq: 437200000, bandwidth: 12500 },
    },
};

const icons = (number) => {
    // The tab's name holds its number and, for an active VFO, the label of its status dot.
    const tab = screen.getAllByRole('tab').find((item) => item.textContent.trim() === String(number));
    return ['VolumeUpIcon', 'VolumeMuteIcon', 'VolumeOffIcon'].filter((name) => tab.querySelector(`[data-testid="${name}"]`));
};

it('shows no VFO as playing after joining, before any audio has arrived', () => {
    const store = panel();
    act(() => { store.dispatch(restoreReceivingSession(running)); });

    expect(store.getState().vfo.vfoActive).toMatchObject({ 1: true, 2: true, 3: false });
    expect(store.getState().vfo.streamingVFOs).toEqual([]);
    expect(icons(1)).toEqual(['VolumeMuteIcon']);
    expect(icons(2)).toEqual(['VolumeMuteIcon']);
});

it('shows a joined VFO as playing once its audio arrives', () => {
    const store = panel();
    act(() => { store.dispatch(restoreReceivingSession(running)); });
    // What the dashboard dispatches for the first audio block of a VFO.
    act(() => { store.dispatch(addStreamingVFO(2)); });

    expect(store.getState().vfo.streamingVFOs).toEqual([2]);
    expect(icons(1)).toEqual(['VolumeMuteIcon']);
    expect(icons(2)).toEqual(['VolumeUpIcon']);
});

it('forgets which VFOs played before the join', () => {
    const store = panel({ streamingVFOs: [1, 3] });
    act(() => { store.dispatch(restoreReceivingSession(running)); });

    expect(store.getState().vfo.streamingVFOs).toEqual([]);
});
