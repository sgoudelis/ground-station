import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Provider } from 'react-redux';
import { describe, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import authReducer, { loadAuthStatus } from '../../auth/auth-slice.jsx';
import UsersForm from '../users-form.jsx';

const { socket } = vi.hoisted(() => ({
    socket: { connected: true, timeout: vi.fn(), emitWithAck: vi.fn() },
}));

vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));

const account = (id, username, extra) => ({
    id, username, role: 'operator', is_active: true, last_login_at: null,
    created_at: '2026-12-01T00:00:00Z', ...extra,
});

function renderUsers({ oidcEnabled, users }) {
    socket.timeout.mockReturnValue(socket);
    socket.emitWithAck.mockResolvedValue({ success: true, data: users });
    const store = configureStore({
        reducer: { auth: authReducer, dashboard: (state = { connected: true }) => state },
    });
    store.dispatch(loadAuthStatus.fulfilled({
        authenticated: true,
        oidc_enabled: oidcEnabled,
        user: { id: 'admin-1', username: 'admin', role: 'admin' },
    }, 'seed'));
    render(<Provider store={store}><UsersForm /></Provider>);
}

describe('users list sign-in methods', () => {
    it('keeps the table unchanged when provider sign-in is off and nobody is linked', async () => {
        renderUsers({ oidcEnabled: false, users: [account('u1', 'alice', { has_password: true, has_identity: false })] });

        await screen.findByText('alice');
        expect(screen.queryByRole('columnheader', { name: 'Sign-in' })).toBeNull();
    });

    it('shows how each account signs in when provider sign-in is on', async () => {
        renderUsers({
            oidcEnabled: true,
            users: [
                account('u1', 'alice', { has_password: true, has_identity: false }),
                account('u2', 'bob', { has_password: true, has_identity: true }),
                account('u3', 'carol', { has_password: false, has_identity: true }),
            ],
        });

        await screen.findByText('carol');
        expect(screen.getByRole('columnheader', { name: 'Sign-in' })).toBeInTheDocument();
        const rowOf = (name) => screen.getByText(name).closest('[role="row"]');
        expect(within(rowOf('alice')).getByText('Password')).toBeInTheDocument();
        expect(within(rowOf('bob')).getByText('Password and SSO')).toBeInTheDocument();
        expect(within(rowOf('carol')).getByText('SSO only')).toBeInTheDocument();
    });

    it('still shows linked accounts after the feature is turned off', async () => {
        renderUsers({ oidcEnabled: false, users: [account('u3', 'carol', { has_password: false, has_identity: true })] });

        await screen.findByText('carol');
        expect(screen.getByRole('columnheader', { name: 'Sign-in' })).toBeInTheDocument();
    });

    it('keeps password reset available for an SSO-only account and says what it does', async () => {
        renderUsers({ oidcEnabled: true, users: [account('u3', 'carol', { has_password: false, has_identity: true })] });

        const row = (await screen.findByText('carol')).closest('[role="row"]');
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByLabelText(/New Password \(Optional\)/)).toBeEnabled();
        await waitFor(() => expect(within(dialog).getByText(/This account signs in through SSO and has no password/)).toBeInTheDocument());
    });

    const openEditDialog = async (username) => {
        const row = (await screen.findByText(username)).closest('[role="row"]');
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        return screen.findByRole('dialog');
    };

    it('removes the provider link of an account that also has a password', async () => {
        renderUsers({ oidcEnabled: true, users: [account('u2', 'bob', { has_password: true, has_identity: true })] });
        const dialog = await openEditDialog('bob');
        socket.emitWithAck.mockResolvedValue({
            success: true, data: account('u2', 'bob', { has_password: true, has_identity: false }),
        });

        fireEvent.click(within(dialog).getByRole('button', { name: 'Remove provider link' }));

        await waitFor(() => expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'users.unlink_identity', data: { user_id: 'u2' },
        }));
        await waitFor(() => expect(within(dialog).queryByRole('button', { name: 'Remove provider link' })).toBeNull());
        expect(screen.queryByText('Password and SSO')).toBeNull();
    });

    it.each([
        ['has no link', { has_password: true, has_identity: false }],
        ['can sign in only through the provider', { has_password: false, has_identity: true }],
    ])('does not offer to remove the link of an account that %s', async (_case, methods) => {
        renderUsers({ oidcEnabled: true, users: [account('u1', 'alice', methods)] });
        const dialog = await openEditDialog('alice');
        expect(within(dialog).queryByRole('button', { name: 'Remove provider link' })).toBeNull();
    });

    it('keeps showing the link after an edit whose reply does not mention it', async () => {
        renderUsers({ oidcEnabled: true, users: [account('u2', 'bob', { has_password: true, has_identity: true })] });
        const dialog = await openEditDialog('bob');
        socket.emitWithAck.mockResolvedValue({ success: true, data: account('u2', 'bob', { has_password: true }) });

        fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(screen.getByText('Password and SSO')).toBeInTheDocument();
    });
});
