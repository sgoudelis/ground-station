import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { fireEvent, render, screen } from '@testing-library/react';
import { Provider } from 'react-redux';
import { afterEach, describe, expect, it, vi } from 'vitest';
import '../../i18n/config.js';
import en from '../../i18n/locales/en/dashboard.json';
import reducer, { loadAuthStatus, setOidcResult } from './auth-slice.jsx';
import { OIDC_ERROR_CODES } from './oidc.js';
import { LoginScreen } from './screens.jsx';

vi.mock('../common/socket.jsx', () => ({ useSocket: () => ({ socket: null }) }));

const PROVIDER_BUTTON = /sign in with sso/i;

function renderLogin(status, oidcResult = null) {
    const store = configureStore({ reducer: { auth: reducer } });
    store.dispatch(loadAuthStatus.fulfilled({ authenticated: false, ...status }, 'seed'));
    if (oidcResult) store.dispatch(setOidcResult(oidcResult));
    render(<Provider store={store}><LoginScreen /></Provider>);
    return store;
}

describe('sign-in screen with a provider', () => {
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('shows only password sign-in when the feature is off', () => {
        renderLogin({ oidc_enabled: false });

        expect(screen.queryByRole('button', { name: PROVIDER_BUTTON })).toBeNull();
        expect(screen.getByLabelText(/password/i)).toBeInTheDocument();
    });

    it('hides the provider button while setup is still required', () => {
        renderLogin({ oidc_enabled: true, setup_required: true });

        expect(screen.queryByRole('button', { name: PROVIDER_BUTTON })).toBeNull();
    });

    it('shows the provider button next to password sign-in when the feature is on', () => {
        renderLogin({ oidc_enabled: true });

        expect(screen.getByRole('button', { name: PROVIDER_BUTTON })).toBeEnabled();
        expect(screen.getByLabelText(/password/i)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^sign in$/i })).toBeEnabled();
    });

    it('shows the provider button when the feature was turned on after the app loaded', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({ authenticated: false, oidc_enabled: true }),
        }));
        // What the app learned at startup, before an admin enabled the provider.
        renderLogin({ oidc_enabled: false });

        expect(await screen.findByRole('button', { name: PROVIDER_BUTTON })).toBeEnabled();
    });

    it('keeps the startup answer when the status cannot be read again', async () => {
        vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
        const store = renderLogin({ oidc_enabled: true });

        await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
        expect(store.getState().auth.oidcEnabled).toBe(true);
        expect(screen.getByRole('button', { name: PROVIDER_BUTTON })).toBeEnabled();
    });

    it('starts the sign-in flow from the provider button', async () => {
        const fetch = vi.fn().mockResolvedValue({ ok: false, status: 429, json: async () => ({ detail: 'busy' }) });
        vi.stubGlobal('fetch', fetch);
        renderLogin({ oidc_enabled: true });

        fireEvent.click(screen.getByRole('button', { name: PROVIDER_BUTTON }));

        expect(await screen.findByText(en.oidc.errors.busy)).toBeInTheDocument();
        expect(fetch).toHaveBeenCalledWith('/api/auth/oidc/start', expect.objectContaining({
            body: JSON.stringify({ intent: 'signin' }),
        }));
    });

    it.each([...OIDC_ERROR_CODES, 'unknown'])('renders the translated message for %s', (code) => {
        renderLogin({ oidc_enabled: true }, { intent: 'signin', errorCode: code });

        expect(screen.getByTestId('oidc-error')).toHaveTextContent(en.oidc.errors[code]);
    });
});
