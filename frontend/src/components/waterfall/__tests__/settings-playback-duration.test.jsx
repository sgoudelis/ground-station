import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { ThemeProvider } from '@mui/material/styles';
import { expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import { setupTheme } from '../../../theme.js';
import PlaybackAccordion from '../settings-playback.jsx';

// Without a socket the accordion only renders the list it is given.
vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket: null }) }));

const SAMPLE_RATE = 1000000;
// 60 s of cf32_le at 1 MS/s, 120 s of a 4-byte format, 240 s of a 2-byte format.
const DATA_SIZE = 480000000;

function renderRecording(datatype) {
    const recording = {
        type: 'recording',
        name: 'capture',
        data_size: DATA_SIZE,
        metadata: { sample_rate: SAMPLE_RATE, datatype },
    };
    const store = configureStore({
        reducer: {
            filebrowser: () => ({
                playbackRecordings: [recording],
                playbackRecordingsLoading: false,
                playbackRecordingsError: null,
                page: 1,
                pageSize: 5,
            }),
        },
    });
    render(
        <Provider store={store}>
            <ThemeProvider theme={setupTheme()}>
                <PlaybackAccordion
                    expanded
                    onAccordionChange={vi.fn()}
                    isStreaming={false}
                    selectedPlaybackRecording={null}
                    onRecordingSelect={vi.fn()}
                    onPlaybackPlay={vi.fn()}
                    onPlaybackStop={vi.fn()}
                    playbackStartTime={null}
                    playbackRemainingSecondsRef={null}
                />
            </ThemeProvider>
        </Provider>,
    );
    const item = screen.getByText('capture').closest('li');
    // The sample rate chip shows the item rendered its details.
    expect(within(item).getByText('1.00 MS/s')).toBeInTheDocument();
    return item;
}

it.each([
    ['cf32_le', '1:00'],
    ['ci16_le', '2:00'],
    ['ci16', '2:00'],
    ['ci8', '4:00'],
    ['ci8_le', '4:00'],
    ['cu8', '4:00'],
    ['cu8_le', '4:00'],
])('shows the duration of a %s recording from its sample size', (datatype, label) => {
    const item = renderRecording(datatype);
    expect(within(item).getByText(label)).toBeInTheDocument();
});

it.each([null, undefined])('reads a recording with a %s datatype as cf32_le, as playback does', (datatype) => {
    const item = renderRecording(datatype);
    expect(within(item).getByText('1:00')).toBeInTheDocument();
});

it.each(['cf64_le', '', 'toString'])('shows no duration for the unsupported datatype %j', (datatype) => {
    const item = renderRecording(datatype);
    expect(within(item).queryByText(/\d+:\d{2}|NaN/)).not.toBeInTheDocument();
});
