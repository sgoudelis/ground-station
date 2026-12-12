import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { createTheme, ThemeProvider } from '@mui/material/styles';
import { act, render, screen } from '@testing-library/react';
import { ReactFlowProvider } from 'reactflow';
import { describe, expect, it, vi } from 'vitest';
import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import common from '../../../i18n/locales/en/common.json';
import performance, { setDialogOpen, updateMetrics } from '../performance-slice.jsx';
import PerformanceMetricsDialog from '../performance-metrics-dialog.jsx';
import { ComponentNode } from '../flow-node.jsx';

await i18n.use(initReactI18next).init({ lng: 'en', resources: { en: { common } } });

const { socket } = vi.hoisted(() => ({ socket: { emit: vi.fn(), on: vi.fn(), off: vi.fn() } }));
vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));
// The topology graph is not under test here. Like the real one, it hands the dialog its
// auto-arrange handler once mounted.
vi.mock('../performance-flow.jsx', () => ({
    default: ({ onAutoArrangeCallback }) => {
        const handed = React.useRef(false);
        React.useEffect(() => {
            if (!handed.current) {
                handed.current = true;
                onAutoArrangeCallback(() => {});
            }
        });
        return <div data-testid="topology" />;
    },
}));

const snapshot = (timestamp, { overflows, lost, gaps, missing, chunks }) => ({
    timestamp,
    sdrs: {
        'sdr-1': {
            worker: { stats: { overflows, lost_samples: lost } },
            recorders: {
                'session-1': {
                    recording_name: 'NOAA-19_20261210',
                    stats: { sample_gap_events: gaps, missing_samples: missing, missing_chunks: chunks },
                },
            },
        },
    },
});

function renderDialog() {
    const store = configureStore({
        reducer: {
            performance,
            sdrs: () => ({ sdrs: [{ id: 'sdr-1', name: 'B210 roof' }] }),
        },
    });
    render(
        <Provider store={store}>
            <ThemeProvider theme={createTheme()}>
                <PerformanceMetricsDialog />
            </ThemeProvider>
        </Provider>,
    );
    act(() => {
        store.dispatch(setDialogOpen(true));
    });
    return (metrics) => act(() => {
        store.dispatch(updateMetrics(metrics));
    });
}

describe('performance dialog loss alert', () => {
    it('names the SDR and the recording, and tells new loss from earlier loss', () => {
        const send = renderDialog();

        // Present when the dialog opened: earlier, not new.
        send(snapshot(100, { overflows: 2, lost: 5000, gaps: 0, missing: 0, chunks: 0 }));
        expect(screen.getByText('SDR: B210 roof · Earlier in this stream')).toBeInTheDocument();
        expect(screen.getByRole('alert').className).toMatch(/Warning/);
        expect(screen.getByText('Receiver overflows: 2 · Samples lost at the receiver: 5,000'))
            .toBeInTheDocument();
        expect(screen.queryByText(/^Recording:/)).not.toBeInTheDocument();
        expect(screen.getByTestId('topology')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Auto Arrange' })).toBeEnabled();

        send(snapshot(101, { overflows: 3, lost: 6000, gaps: 1, missing: 1048576, chunks: 1 }));
        expect(screen.getByText('SDR: B210 roof · New losses')).toBeInTheDocument();
        expect(screen.getAllByRole('alert').map((alert) => alert.className))
            .toEqual([expect.stringMatching(/Error/), expect.stringMatching(/Error/)]);
        expect(screen.getByText('Recording: NOAA-19_20261210 (B210 roof) · New losses')).toBeInTheDocument();
        // The recorder's own counters, not added to the receiver's.
        expect(screen.getByText('Gaps: 1 · Missing samples: 1,048,576 · Missing chunks: 1'))
            .toBeInTheDocument();

        send(snapshot(112, { overflows: 3, lost: 6000, gaps: 1, missing: 1048576, chunks: 1 }));
        expect(screen.getByText('SDR: B210 roof · Earlier in this stream')).toBeInTheDocument();
        expect(screen.getByText('Recording: NOAA-19_20261210 (B210 roof) · Earlier in this recording'))
            .toBeInTheDocument();
    });

    it('leaves out a counter the worker does not report and shows no alert without loss', () => {
        const send = renderDialog();

        send(snapshot(100, { lost: 0, gaps: 0, missing: 0, chunks: 0 }));
        expect(screen.queryByTestId('loss-alerts')).not.toBeInTheDocument();

        send(snapshot(101, { lost: 700, gaps: 0, missing: 0, chunks: 0 }));
        expect(screen.getByText('Samples lost at the receiver: 700')).toBeInTheDocument();
    });

    it('falls back to the SDR id when the SDR is not in the list', () => {
        const send = renderDialog();
        const metrics = snapshot(100, { overflows: 1, lost: 1, gaps: 0, missing: 0, chunks: 0 });
        metrics.sdrs['sdr-2'] = metrics.sdrs['sdr-1'];
        delete metrics.sdrs['sdr-1'];

        send(metrics);
        expect(screen.getByText('SDR: sdr-2 · Earlier in this stream')).toBeInTheDocument();
    });
});

describe('loss counters on the topology nodes', () => {
    const renderNode = (type, stats) => render(
        <Provider store={configureStore({ reducer: () => ({ preferences: { preferences: [] } }) })}>
            <ThemeProvider theme={createTheme()}>
                <ReactFlowProvider>
                    <ComponentNode data={{ type, label: type, component: { stats, rates: {} } }} />
                </ReactFlowProvider>
            </ThemeProvider>
        </Provider>,
    );

    it('shows receiver loss rows only for workers that count it', () => {
        const uhd = renderNode('worker', { overflows: 3, lost_samples: 900 });
        expect(screen.getByText('Overflows')).toBeInTheDocument();
        expect(screen.getByText('Lost')).toBeInTheDocument();
        expect(screen.getByText('900')).toBeInTheDocument();
        uhd.unmount();

        const airspy = renderNode('worker', { dropped_samples: 512 });
        expect(screen.queryByText('Overflows')).not.toBeInTheDocument();
        expect(screen.getByText('512')).toBeInTheDocument();
        airspy.unmount();

        renderNode('worker', {});
        expect(screen.queryByText('Overflows')).not.toBeInTheDocument();
        expect(screen.queryByText('Lost')).not.toBeInTheDocument();
    });

    it('shows the gap counters on an IQ recorder', () => {
        renderNode('recorder', { sample_gap_events: 4, missing_samples: 250, missing_chunks: 2 });
        expect(screen.getByText('Gaps')).toBeInTheDocument();
        expect(screen.getByText('Missing')).toBeInTheDocument();
        expect(screen.getByText('Missing chunks')).toBeInTheDocument();
        expect(screen.getByText('250')).toBeInTheDocument();
    });
});
