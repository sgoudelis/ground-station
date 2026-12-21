import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Provider } from 'react-redux';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import '../../i18n/config.js';
import authReducer, { loadAuthStatus, setOidcResult } from './auth-slice.jsx';
import ApiTokensPage from './tokens.jsx';

const { socket } = vi.hoisted(() => ({
    socket: {
        connected: true,
        timeout: vi.fn(),
        emitWithAck: vi.fn(),
        on: vi.fn(),
        off: vi.fn(),
    },
}));

vi.mock('../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));

const scope = { id: 'station:read', description: 'Read station' };
const token = {
    id: 'token-1', name: 'Home Assistant', hint: 'gs_pat_test…',
    scopes: ['station:read'], status: 'active', created_at: '2026-10-13T00:00:00Z',
    expires_at: null, last_used_at: null,
};

// The page reads the signed-in account and the provider flag from the auth slice.
function renderPage({ status = {}, oidcResult = null } = {}) {
    const store = configureStore({ reducer: { auth: authReducer } });
    store.dispatch(loadAuthStatus.fulfilled({ authenticated: true, ...status }, 'seed'));
    if (oidcResult) store.dispatch(setOidcResult(oidcResult));
    render(<Provider store={store}><ApiTokensPage /></Provider>);
    return store;
}

describe('API Tokens page', () => {
    beforeEach(() => {
        socket.connected = true;
        socket.timeout.mockReset().mockReturnValue(socket);
        socket.emitWithAck.mockReset();
        socket.on.mockReset();
        socket.off.mockReset();
    });

    it('shows a newly created secret once and keeps it out of the token list', async () => {
        const secret = 'gs_pat_test.secret-once';
        let created = false;
        socket.emitWithAck.mockImplementation(async (_event, { cmd }) => {
            if (cmd === 'tokens.scopes') return { success: true, data: [scope] };
            if (cmd === 'tokens.create') {
                created = true;
                return { success: true, data: { token: secret, data: token } };
            }
            return { success: true, data: created ? [token] : [] };
        });

        renderPage();
        await screen.findByText('You have no API tokens yet.');
        fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
        fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Home Assistant' } });
        expect(screen.queryByLabelText('Current password')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        expect(screen.getByRole('heading', { name: 'Verify your identity' })).toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'password123' } });
        fireEvent.click(screen.getByRole('button', { name: 'Verify and create token' }));

        await waitFor(() => expect(screen.getByDisplayValue(secret)).toBeInTheDocument());
        expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'tokens.create',
            data: { name: 'Home Assistant', password: 'password123', scopes: ['station:read'], expires_in_days: 365 },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Done' }));
        await waitFor(() => expect(screen.queryByDisplayValue(secret)).not.toBeInTheDocument());
        expect(screen.getByText('Home Assistant')).toBeInTheDocument();
        expect(screen.queryByText(secret)).not.toBeInTheDocument();
    });

    it('returns to token settings without creating a token when verification is canceled', async () => {
        socket.emitWithAck.mockImplementation(async (_event, { cmd }) => ({
            success: true, data: cmd === 'tokens.scopes' ? [scope] : [],
        }));
        renderPage();
        await screen.findByText('You have no API tokens yet.');
        fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
        fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Home Assistant' } });
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'password123' } });
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));

        expect(screen.getByLabelText('Name')).toHaveValue('Home Assistant');
        await waitFor(() => expect(screen.queryByLabelText('Current password')).not.toBeInTheDocument());
        expect(socket.emitWithAck.mock.calls.some(([, payload]) => payload.cmd === 'tokens.create')).toBe(false);
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        expect(screen.getByLabelText('Current password')).toHaveValue('');
    });

    it('loads token management after the socket reconnects', async () => {
        socket.connected = false;
        socket.emitWithAck.mockImplementation(async (_event, { cmd }) => ({
            success: true, data: cmd === 'tokens.scopes' ? [scope] : [token],
        }));
        renderPage();
        expect(screen.getByText('Loading tokens…')).toBeInTheDocument();
        expect(socket.emitWithAck).not.toHaveBeenCalled();

        socket.connected = true;
        socket.on.mock.calls.find(([event]) => event === 'connect')[1]();
        await screen.findByText('Home Assistant');
        expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'tokens.list', data: null,
        });
    });

    it('renames and revokes through Socket.IO', async () => {
        let status = 'active';
        let name = token.name;
        socket.emitWithAck.mockImplementation(async (_event, { cmd, data }) => {
            if (cmd === 'tokens.scopes') return { success: true, data: [scope] };
            if (cmd === 'tokens.rename') name = data.name;
            if (cmd === 'tokens.revoke') status = 'revoked';
            return { success: true, data: [{ ...token, name, status }] };
        });
        renderPage();
        await screen.findByText('Home Assistant');
        fireEvent.click(screen.getByRole('button', { name: 'Rename token' }));
        fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Updated' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await screen.findByText('Updated');
        expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'tokens.rename', data: { token_id: 'token-1', name: 'Updated' },
        });
        const revokeButton = await screen.findByRole('button', { name: 'Revoke token' });
        fireEvent.click(revokeButton);
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Revoke token' })).getByRole('button', { name: 'Revoke token' }));
        await screen.findByText('revoked');
        expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'tokens.revoke', data: { token_id: 'token-1' },
        });
    });

    describe('with provider sign-in', () => {
        const PROVIDER_ADDRESS = 'https://idp.example/authorize?state=abc';
        const startReply = () => ({ ok: true, json: async () => ({ authorization_url: PROVIDER_ADDRESS }) });
        const providerUser = { user: { id: 'user-1', has_password: false, has_identity: true } };
        let assign;

        beforeEach(() => {
            socket.emitWithAck.mockImplementation(async (_event, { cmd }) => ({
                success: true, data: cmd === 'tokens.scopes' ? [scope] : [],
            }));
            assign = vi.fn();
            vi.stubGlobal('location', { ...window.location, assign });
            vi.stubGlobal('fetch', vi.fn().mockResolvedValue(startReply()));
        });

        afterEach(() => {
            vi.unstubAllGlobals();
            window.sessionStorage.clear();
        });

        const openVerification = async () => {
            await screen.findByText('You have no API tokens yet.');
            fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
            fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Home Assistant' } });
            fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        };

        it('leaves the page as it was when the feature is off', async () => {
            renderPage({ status: { oidc_enabled: false, user: { id: 'user-1', has_password: true, has_identity: false } } });

            await screen.findByText('You have no API tokens yet.');
            expect(screen.queryByText('Sign-in methods')).toBeNull();
            expect(screen.queryByRole('button', { name: 'Link provider account' })).toBeNull();
        });

        it('lets a password user link a provider account', async () => {
            renderPage({ status: { oidc_enabled: true, user: { id: 'user-1', has_password: true, has_identity: false } } });

            expect(await screen.findByText('Sign-in methods')).toBeInTheDocument();
            expect(screen.getByText('Not linked')).toBeInTheDocument();
            fireEvent.click(screen.getByRole('button', { name: 'Link provider account' }));

            // Nothing is sent until the current password is typed into the dialog.
            const dialog = await screen.findByRole('dialog');
            expect(fetch).not.toHaveBeenCalled();
            const typed = 'typed-in-the-dialog';
            fireEvent.change(within(dialog).getByLabelText('Current password'), { target: { value: typed } });
            fireEvent.click(within(dialog).getByRole('button', { name: 'Link provider account' }));

            await waitFor(() => expect(assign).toHaveBeenCalledWith(PROVIDER_ADDRESS));
            const sent = JSON.parse(fetch.mock.calls[0][1].body);
            expect(sent.intent).toBe('link');
            expect(Object.values(sent)).toContain(typed);
            expect(JSON.parse(window.sessionStorage.getItem('gs.oidc.pending'))).toEqual({
                intent: 'link', returnTo: '/account/tokens',
            });
        });

        it('keeps the link dialog open and says why when the password is refused', async () => {
            fetch.mockResolvedValue({ ok: false, status: 403, json: async () => ({ detail: 'password_incorrect' }) });
            renderPage({ status: { oidc_enabled: true, user: { id: 'user-1', has_password: true, has_identity: false } } });

            fireEvent.click(await screen.findByRole('button', { name: 'Link provider account' }));
            const dialog = await screen.findByRole('dialog');
            fireEvent.change(within(dialog).getByLabelText('Current password'), { target: { value: 'mistyped' } });
            fireEvent.click(within(dialog).getByRole('button', { name: 'Link provider account' }));

            expect(await within(dialog).findByText('Incorrect password.')).toBeInTheDocument();
            expect(assign).not.toHaveBeenCalled();
        });

        it('offers no link to an account without a password', async () => {
            renderPage({ status: { oidc_enabled: true, user: { id: 'user-1', has_password: false, has_identity: false } } });

            expect(await screen.findByText('Not linked')).toBeInTheDocument();
            expect(screen.queryByRole('button', { name: 'Link provider account' })).toBeNull();
        });

        it('hides the link action once an identity is linked', async () => {
            renderPage({ status: { oidc_enabled: true, user: { id: 'user-1', has_password: true, has_identity: true } } });

            expect(await screen.findByText('Linked')).toBeInTheDocument();
            expect(screen.queryByRole('button', { name: 'Link provider account' })).toBeNull();
        });

        it('reports the outcome of a link when the person comes back', async () => {
            renderPage({
                status: { oidc_enabled: true, user: { id: 'user-1', has_password: true, has_identity: false } },
                oidcResult: { intent: 'link', errorCode: 'identity_in_use' },
            });

            expect(await screen.findByText('This provider account is already linked to another user.')).toBeInTheDocument();
        });

        it('asks an account without a password to confirm at the provider, keeping the form', async () => {
            renderPage({ status: { oidc_enabled: true, ...providerUser } });
            await openVerification();

            expect(screen.queryByLabelText('Current password')).toBeNull();
            fireEvent.click(screen.getByRole('button', { name: 'Confirm with SSO' }));

            await waitFor(() => expect(assign).toHaveBeenCalledWith(PROVIDER_ADDRESS));
            expect(fetch).toHaveBeenCalledWith('/api/auth/oidc/start', expect.objectContaining({
                body: JSON.stringify({ intent: 'reauth' }),
            }));
            expect(JSON.parse(window.sessionStorage.getItem('gs.tokens.pending'))).toEqual({
                name: 'Home Assistant', scopes: ['station:read'], expiry: '365',
            });
            expect(socket.emitWithAck.mock.calls.some(([, payload]) => payload.cmd === 'tokens.create')).toBe(false);
        });

        it('creates the token with an empty password after the provider confirmed', async () => {
            window.sessionStorage.setItem('gs.tokens.pending', JSON.stringify({
                name: 'Home Assistant', scopes: ['station:read'], expiry: '90',
            }));
            socket.emitWithAck.mockImplementation(async (_event, { cmd }) => {
                if (cmd === 'tokens.scopes') return { success: true, data: [scope] };
                if (cmd === 'tokens.create') return { success: true, data: { token: 'shown-once', data: token } };
                return { success: true, data: [] };
            });
            renderPage({ status: { oidc_enabled: true, ...providerUser }, oidcResult: { intent: 'reauth', errorCode: null } });

            expect(await screen.findByText('Identity confirmed. You can create the token now.')).toBeInTheDocument();
            fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Create token' }));

            await waitFor(() => expect(screen.getByDisplayValue('shown-once')).toBeInTheDocument());
            const createCall = socket.emitWithAck.mock.calls.find(([, payload]) => payload.cmd === 'tokens.create');
            expect(createCall[1].data).toEqual({
                name: 'Home Assistant', password: '', scopes: ['station:read'], expires_in_days: 90,
            });
        });

        it('offers the provider again when the confirmation has expired', async () => {
            socket.emitWithAck.mockImplementation(async (_event, { cmd }) => {
                if (cmd === 'tokens.scopes') return { success: true, data: [scope] };
                if (cmd === 'tokens.create') {
                    return { success: false, error: 'Confirm with your sign-in provider to create a token.', error_code: 'reauth_required' };
                }
                return { success: true, data: [] };
            });
            renderPage({ status: { oidc_enabled: true, ...providerUser }, oidcResult: { intent: 'reauth', errorCode: null } });

            fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Create token' }));

            expect(await screen.findByText('Your confirmation has expired. Confirm with SSO again.')).toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Confirm with SSO' })).toBeEnabled();
        });

        it('shows why a confirmation failed when the person comes back', async () => {
            renderPage({ status: { oidc_enabled: true, ...providerUser }, oidcResult: { intent: 'reauth', errorCode: 'identity_mismatch' } });

            expect(await screen.findByText(/You signed in at the provider as a different person/)).toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Confirm with SSO' })).toBeEnabled();
        });
    });
});
