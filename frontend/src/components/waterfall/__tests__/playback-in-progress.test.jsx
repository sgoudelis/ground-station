import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { ThemeProvider } from '@mui/material/styles';
import { expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import { setupTheme } from '../../../theme.js';
import PlaybackAccordion from '../settings-playback.jsx';
import SdrAccordion from '../settings-sdr.jsx';

vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket: null }) }));
vi.mock('../../filebrowser/recording-dialog.jsx', () => ({ default: () => null }));
vi.mock('../background-stream-control.jsx', () => ({ default: () => null }));

// The recorder writes metadata without a sample rate or capture until it stops.
const active = {
    type: 'recording', name: 'active-pass', playback_path: 'active-pass',
    created: '2026-12-01T10:00:00Z', modified: '2026-12-01T10:05:00Z',
    metadata: { datatype: 'cf32_le', recording_in_progress: true, captures: [] },
    recording_in_progress: true,
};
const finished = {
    type: 'recording', name: 'finished-pass', playback_path: 'finished-pass',
    created: '2026-12-01T09:00:00Z', modified: '2026-12-01T09:05:00Z',
    metadata: { datatype: 'cf32_le', sample_rate: 1000000, captures: [{ 'core:frequency': 437500000 }] },
    recording_in_progress: false,
};
const earlier = { ...finished, name: 'earlier-pass', playback_path: 'earlier-pass' };
const theme = setupTheme();

function playbackList(recordings, props = {}) {
    const store = configureStore({
        reducer: {
            filebrowser: () => ({
                playbackRecordings: recordings, playbackRecordingsLoading: false,
                playbackRecordingsError: null, page: 1, pageSize: 5,
            }),
        },
    });
    const onRecordingSelect = vi.fn();
    render(<Provider store={store}><ThemeProvider theme={theme}>
        <PlaybackAccordion expanded isStreaming={false} selectedPlaybackRecording={null}
            onRecordingSelect={onRecordingSelect} {...props} />
    </ThemeProvider></Provider>);
    return onRecordingSelect;
}

it('shows a recording that is still being written in the playback list but does not offer it', () => {
    const onRecordingSelect = playbackList([active, finished]);

    const unfinished = screen.getByRole('button', { name: /^active-pass/ });
    expect(within(unfinished).getByText('Recording in Progress')).toBeVisible();
    expect(unfinished).toHaveAttribute('aria-disabled', 'true');
    expect(unfinished).toHaveClass('Mui-disabled');

    const complete = screen.getByRole('button', { name: /^finished-pass/ });
    expect(within(complete).queryByText('Recording in Progress')).not.toBeInTheDocument();
    expect(complete).not.toHaveAttribute('aria-disabled');
    fireEvent.click(complete);
    expect(onRecordingSelect).toHaveBeenCalledExactlyOnceWith(finished);
});

it('still disables the other finished recordings while one is playing', () => {
    playbackList([active, finished, earlier], { isStreaming: true, selectedPlaybackRecording: finished });

    expect(screen.getByRole('button', { name: /^active-pass/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: /^earlier-pass/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: /^finished-pass/ })).not.toHaveAttribute('aria-disabled');
});

it('marks a recording that is still being written in the SDR recording menu and does not offer it', () => {
    const changed = vi.fn();
    render(<ThemeProvider theme={theme}>
        <SdrAccordion expanded gettingSDRParameters={false} isStreaming={false} readOnly={false}
            selectedSDRId="sigmf-playback"
            sdrs={[{ id: 'sigmf-playback', name: 'SigMF Playback', type: 'sigmfplayback' }]}
            gainValues={[0]} localGain={0} sampleRateValues={[1000000]} localSampleRate={1000000}
            antennasList={{ rx: ['RX'] }} selectedAntenna="RX" sdrCapabilities={{}} sdrSettings={{}}
            hasBiasT={false} hasTunerAgc={false} hasSoapyAgc={false} hasRtlAgc={false}
            playbackRecordings={[active, finished]} playbackRecordingsLoading={false}
            selectedPlaybackRecordingName="none" onPlaybackRecordingChange={changed} />
    </ThemeProvider>);

    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'IQ Recording' }));
    const unfinished = screen.getByRole('option', { name: /^active-pass/ });
    expect(unfinished).toHaveTextContent(/ - Recording in Progress$/);
    expect(unfinished).toHaveAttribute('aria-disabled', 'true');

    const complete = screen.getByRole('option', { name: /^finished-pass/ });
    expect(complete).not.toHaveTextContent('Recording in Progress');
    expect(complete).not.toHaveAttribute('aria-disabled');
    fireEvent.click(complete);
    expect(changed).toHaveBeenCalledExactlyOnceWith('finished-pass');
});
