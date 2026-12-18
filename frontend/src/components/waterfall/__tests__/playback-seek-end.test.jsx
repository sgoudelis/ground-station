import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { Provider } from 'react-redux';
import { ThemeProvider } from '@mui/material/styles';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import '../../../i18n/config.js';
import { setupTheme } from '../../../theme.js';
import waterfallReducer from '../waterfall-slice.jsx';
import vfoReducer from '../vfo-marker/vfo-slice.jsx';
import decodersReducer from '../../decoders/decoders-slice.jsx';
import MainWaterfallDisplay from '../waterfall-island.jsx';

const TOTAL_SECONDS = 60;

const { engine, socket } = vi.hoisted(() => {
    const engine = {
        frameListener: null,
        workerRef: { current: null },
        postWorkerMessage: () => {},
        attachCanvases: () => false,
        detachCanvases: () => {},
        subscribeToWorkerMessages: () => () => {},
        subscribeToFftData: (listener) => {
            engine.frameListener = listener;
            return () => {};
        },
    };
    const socket = {
        on: () => {},
        off: () => {},
        emit: vi.fn((_event, _request, reply) => reply({ success: true })),
    };
    return { engine, socket };
});

vi.mock('../waterfall-engine-provider.jsx', () => ({ useWaterfallEngine: () => engine }));
vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));
vi.mock('../../common/common.jsx', () => ({
    TitleBar: ({ children }) => <div>{children}</div>,
    getClassNamesBasedOnGridEditing: () => '',
}));
vi.mock('../../dashboard/audio-provider.jsx', () => ({
    useAudio: () => ({ getAudioState: () => null, initializeAudio: () => {} }),
}));
vi.mock('../use-sdr-takeover-dialog.jsx', () => ({
    useSdrTakeoverDialog: () => ({ requestTakeoverConfirmation: () => {}, takeoverDialog: null }),
}));
vi.mock('../waterfall-bandscope.jsx', () => ({ default: () => null }));
vi.mock('../waterfall-toolbar.jsx', () => ({ default: () => null }));
vi.mock('../waterfall-statusbar.jsx', () => ({ default: () => null }));
vi.mock('../waterfall-right-sidebar.jsx', () => ({ default: () => null }));
vi.mock('../waterfall-error-dialog.jsx', () => ({ default: () => null }));

beforeEach(() => {
    vi.useFakeTimers();
    socket.emit.mockClear();
});
afterEach(() => vi.useRealTimers());

// The waterfall with a 60 second recording playing. The stream hook is the real one,
// so the position reaches the slider the way it does in the application.
const renderPlayback = () => {
    const store = configureStore({
        reducer: {
            waterfall: waterfallReducer,
            vfo: vfoReducer,
            decoders: decodersReducer,
            targetSatTrack: (state = {}) => state,
        },
        preloadedState: {
            waterfall: {
                ...waterfallReducer(undefined, { type: '@@INIT' }),
                isStreaming: true,
                selectedSDRId: 'sigmf-playback',
            },
        },
    });
    const refs = [React.createRef(), React.createRef(), React.createRef()];
    render(
        <Provider store={store}>
            <ThemeProvider theme={setupTheme()}>
                <MainWaterfallDisplay
                    playbackElapsedSecondsRef={refs[0]}
                    playbackRemainingSecondsRef={refs[1]}
                    playbackTotalSecondsRef={refs[2]}
                />
            </ThemeProvider>
        </Provider>
    );
};

// A waterfall frame from the playback worker, and time for the slider to pick it up.
const playbackReaches = (elapsedSeconds) => act(() => {
    engine.frameListener({
        fft: [],
        playbackElapsedSeconds: elapsedSeconds,
        playbackRemainingSeconds: TOTAL_SECONDS - elapsedSeconds,
        playbackTotalSeconds: TOTAL_SECONDS,
    });
    vi.advanceTimersByTime(250);
});

const seekTo = (seconds) => {
    const slider = screen.getByRole('slider', { name: 'Playback position' });
    fireEvent.change(slider, { target: { value: seconds } });
};

const shownPosition = () => screen.getByText(/ \/ 01:00$/).textContent.split(' / ')[0];

test('the slider follows a looping recording that is taken to its end', () => {
    renderPlayback();
    playbackReaches(10);
    expect(shownPosition()).toBe('00:10');

    seekTo(TOTAL_SECONDS);

    expect(socket.emit).toHaveBeenCalledWith(
        'api.call',
        { cmd: 'sdr.seek-playback', data: { selectedSDRId: 'sigmf-playback', positionSeconds: 60 } },
        expect.any(Function)
    );
    expect(shownPosition()).toBe('01:00');

    // The worker plays the last moment of the recording and goes on from the start.
    playbackReaches(0.2);
    expect(shownPosition()).toBe('00:00');
    playbackReaches(2.4);
    expect(shownPosition()).toBe('00:02');
});

test('the slider waits at the new position until playback gets there', () => {
    renderPlayback();
    playbackReaches(10);

    seekTo(30);
    // A frame from before the seek took effect.
    playbackReaches(10.3);
    expect(shownPosition()).toBe('00:30');

    playbackReaches(30.2);
    playbackReaches(31.6);
    expect(shownPosition()).toBe('00:31');
});

test('the slider waits for a seek from the end of the recording back to its start', () => {
    renderPlayback();
    playbackReaches(59.6);

    seekTo(0.2);
    // Still playing the end of the recording.
    playbackReaches(59.9);
    expect(shownPosition()).toBe('00:00');

    playbackReaches(0.4);
    playbackReaches(1.7);
    expect(shownPosition()).toBe('00:01');
});
