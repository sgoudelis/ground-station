import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { ThemeProvider } from '@mui/material/styles';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import '../../i18n/config.js';
import { SetupScreen } from './screens.jsx';
import { setupTheme } from '../../theme.js';

// A socket that delivers events to whatever the screen has subscribed to.
const { socket } = vi.hoisted(() => {
    const listeners = new Map();
    return {
        socket: {
            connected: true,
            listeners,
            on: (event, handler) => {
                listeners.set(event, [...(listeners.get(event) || []), handler]);
            },
            off: (event, handler) => {
                listeners.set(event, (listeners.get(event) || []).filter((item) => item !== handler));
            },
            deliver: (event, payload) => {
                (listeners.get(event) || []).forEach((handler) => handler(payload));
            },
        },
    };
});

vi.mock('../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));
// Every thunk the screen dispatches resolves; setup is still required. One stable
// function, as the real hook returns: a new one per render would re-run the effect.
const { dispatch } = vi.hoisted(() => ({
    dispatch: () => ({ unwrap: async () => ({ setup_required: true }) }),
}));

vi.mock('react-redux', () => ({
    useDispatch: () => dispatch,
    useSelector: (selector) => selector({ auth: { station: null, setupMode: 'wizard' } }),
}));
vi.mock('./auth-slice.jsx', () => ({
    loadAuthStatus: () => ({}),
    loginUser: () => ({}),
    setupAdmin: () => ({}),
}));
vi.mock('../settings/location-slice.jsx', () => ({ fetchLocationForUserId: () => ({}) }));
// The wizard itself is not under test; show what the screen tells it.
vi.mock('../settings/location-form.jsx', () => ({
    default: ({ wizardBackendReady }) => (
        <div>{wizardBackendReady ? 'wizard: backend ready' : 'wizard: backend not ready'}</div>
    ),
}));

// The overlay reads colours that only the app theme defines.
const renderSetupScreen = () =>
    render(<ThemeProvider theme={setupTheme('dark')}><SetupScreen /></ThemeProvider>);

const serverDisconnects = () => act(async () => {
    socket.connected = false;
    socket.deliver('disconnect', 'io server disconnect');
});

describe('Setup wizard screen', () => {
    beforeEach(() => {
        socket.connected = true;
        socket.listeners.clear();
    });

    it('treats the disconnect after a completed setup as expected', async () => {
        renderSetupScreen();
        await screen.findByText('wizard: backend ready');

        await act(async () => {
            socket.deliver('setup:status', { state: 'completed' });
        });
        await serverDisconnects();

        // The last step, signing in, goes over HTTP: no overlay, wizard still usable.
        expect(screen.queryByText('Backend disconnected')).not.toBeInTheDocument();
        expect(screen.getByText('wizard: backend ready')).toBeInTheDocument();
    });

    it('still reports a disconnect while setup is running', async () => {
        renderSetupScreen();
        await screen.findByText('wizard: backend ready');

        await act(async () => {
            socket.deliver('setup:status', { state: 'running' });
        });
        await serverDisconnects();

        expect(screen.getByText('Backend disconnected')).toBeInTheDocument();
        expect(screen.getByText('wizard: backend not ready')).toBeInTheDocument();
    });
});
