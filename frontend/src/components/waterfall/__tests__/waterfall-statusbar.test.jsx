import React from 'react';
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useMediaQuery } from '@mui/material';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import WaterfallStatusBar from '../waterfall-statusbar.jsx';

vi.mock('../../common/common.jsx', () => ({
    humanizeFrequency: String,
    humanizeNumber: String,
    WaterfallStatusBarPaper: ({ children }) => <div>{children}</div>,
}));
vi.mock('@mui/material', () => ({
    Box: ({ children, component = 'div' }) => React.createElement(component, null, children),
    useMediaQuery: vi.fn(),
}));
vi.mock('@mui/material/styles', () => ({
    useTheme: () => ({ breakpoints: { down: () => 'unused' } }),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key, options) => options?.defaultValue || key }),
}));

const SDRS = [{ id: 'rtl', type: 'rtlsdrusbv3' }, { id: 'hf', type: 'airspyhf' }];
const withReceiver = (selectedSDRId, element) => (
    <Provider store={configureStore({
        reducer: { sdrs: () => ({ sdrs: SDRS }), waterfall: () => ({ selectedSDRId }) },
    })}>
        {element}
    </Provider>
);

afterEach(() => {
    cleanup();
    vi.useRealTimers();
    delete window.getWaterfallTransform;
});

it.each([false, true])('refreshes live counters independently of zoom changes (compact=%s)', (compact) => {
    vi.useFakeTimers();
    useMediaQuery.mockReturnValue(compact);
    window.getWaterfallTransform = () => ({
        scale: 1, startFreq: 251000000, endFreq: 255000000, visibleBandwidth: 4000000,
    });
    const eventMetrics = { current: {
        fftUpdatesPerSecond: 6, renderWaterfallPerSecond: 5, binsPerSecond: 98304,
    } };
    const view = render(withReceiver('rtl', <WaterfallStatusBar
        isStreaming eventMetrics={eventMetrics} centerFrequency={253000000} sampleRate={4000000} gain={20}
        fftTargetRate={12}
    />));

    act(() => {
        eventMetrics.current = {
            fftUpdatesPerSecond: 7.6, renderWaterfallPerSecond: 7.5, binsPerSecond: 124518,
        };
        vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('7.6 / 12')).toBeInTheDocument();
    expect(screen.getByText('7.5')).toBeInTheDocument();
    expect(screen.getByText('124518')).toBeInTheDocument();

    // Counter updates must also work before the zoom/pan getter is available.
    delete window.getWaterfallTransform;
    act(() => {
        eventMetrics.current = {
            fftUpdatesPerSecond: 8, renderWaterfallPerSecond: 7.8, binsPerSecond: 131072,
        };
        vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('8 / 12')).toBeInTheDocument();
    expect(screen.getByText('7.8')).toBeInTheDocument();
    expect(screen.getByText('131072')).toBeInTheDocument();

    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
});

it.each([false, true])('shows the HF+ step as attenuation in dB (compact=%s)', (compact) => {
    useMediaQuery.mockReturnValue(compact);
    const eventMetrics = { current: {} };
    const bar = (gain) => <WaterfallStatusBar
        isStreaming eventMetrics={eventMetrics} centerFrequency={7100000} sampleRate={912000} gain={gain}
        fftTargetRate={12}
    />;
    const view = render(withReceiver('hf', bar(8)));
    expect(screen.getByText('48 dB att.')).toBeInTheDocument();

    view.rerender(withReceiver('rtl', bar(8)));
    expect(screen.getByText('8 dB')).toBeInTheDocument();
});
