/**
 * @license
 * Copyright (c) 2026 Efstratios Goudelis
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program. If not, see <https://www.gnu.org/licenses/>.
 *
 */

import { describe, expect, test, vi } from 'vitest';
import { clearAuthState, loadAuthStatus, loginUser, logoutUser, setupAdmin } from '../auth/auth-slice.jsx';
import { persistor, store } from '../common/store.jsx';
import {
    fetchPreferences,
    fetchSystemPreferences,
    setPreference,
    updatePreferences,
    updateSystemPreferences,
} from './preferences-slice.jsx';

const API_KEY_NAMES = [
    'stadia_maps_api_key',
    'carto_maps_api_key',
    'gemini_api_key',
    'deepgram_api_key',
    'google_translate_api_key',
];

const setApiKeys = () => API_KEY_NAMES.forEach(
    (name) => store.dispatch(setPreference({ name, value: `secret-${name}` })),
);

const valueOf = (name) => store.getState().preferences.preferences.find((pref) => pref.name === name)?.value;

describe('preferences in browser storage', () => {
    test('only the theme is written, never an API key', async () => {
        setApiKeys();
        store.dispatch(setPreference({ name: 'theme', value: 'light' }));
        await persistor.flush();

        const raw = localStorage.getItem('persist:preferences');
        const stored = JSON.parse(JSON.parse(raw).preferences);

        expect(raw).not.toContain('secret-');
        expect(stored).toEqual([{ id: null, name: 'theme', value: 'light' }]);
    });
});

describe('preferences stored by an older build', () => {
    test('API keys are removed from storage on the next load and the theme is kept', async () => {
        const legacy = [
            { id: 1, name: 'theme', value: 'light' },
            { id: 2, name: 'gemini_api_key', value: 'secret-legacy' },
        ];
        localStorage.setItem('persist:preferences', JSON.stringify({
            preferences: JSON.stringify(legacy),
            _persist: JSON.stringify({ version: -1, rehydrated: true }),
        }));

        // A fresh copy of the store, as on a page load.
        vi.resetModules();
        const fresh = await import('../common/store.jsx');
        await vi.waitFor(() => expect(fresh.persistor.getState().bootstrapped).toBe(true));
        await fresh.persistor.flush();

        expect(localStorage.getItem('persist:preferences')).not.toContain('secret-');
        const theme = fresh.store.getState().preferences.preferences.find((pref) => pref.name === 'theme');
        expect(theme.value).toBe('light');
    });
});

describe('a reload while signed out', () => {
    test('the restored theme survives the auth status check', async () => {
        localStorage.setItem('persist:preferences', JSON.stringify({
            preferences: JSON.stringify([{ id: null, name: 'theme', value: 'light' }]),
            _persist: JSON.stringify({ version: -1, rehydrated: true }),
        }));

        // A fresh copy of the store and slices, as on a page load.
        vi.resetModules();
        const fresh = await import('../common/store.jsx');
        const freshAuth = await import('../auth/auth-slice.jsx');
        await vi.waitFor(() => expect(fresh.persistor.getState().bootstrapped).toBe(true));
        const theme = () => fresh.store.getState().preferences.preferences
            .find((pref) => pref.name === 'theme').value;
        expect(theme()).toBe('light');

        fresh.store.dispatch(freshAuth.loadAuthStatus.fulfilled({ authenticated: false }, 'status'));

        expect(theme()).toBe('light');
    });
});

describe('preferences after sign-out', () => {
    test.each([
        ['sign-out', () => ({ type: logoutUser.fulfilled.type })],
        ['sign-out that failed on the server', () => ({ type: logoutUser.rejected.type })],
        ['a dropped session', () => clearAuthState()],
        ['a status reply for an expired session', () => loadAuthStatus.fulfilled({ authenticated: false }, 'status')],
        ['a status request that failed', () => loadAuthStatus.rejected(null, 'status')],
    ])('%s blanks the API keys and keeps display settings', (_label, action) => {
        setApiKeys();
        store.dispatch(setPreference({ name: 'theme', value: 'light' }));
        store.dispatch(setPreference({ name: 'language', value: 'el_GR' }));

        store.dispatch(action());

        API_KEY_NAMES.forEach((name) => expect(valueOf(name)).toBe(''));
        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');
        expect(valueOf('theme')).toBe('light');
        expect(valueOf('language')).toBe('el_GR');
        // Idle, so the next sign-in fetches that user's values.
        expect(store.getState().preferences.status).toBe('idle');
    });
});

describe('a session that is still valid', () => {
    test('a status reply for a signed-in user keeps the API keys', () => {
        setApiKeys();

        store.dispatch(loadAuthStatus.fulfilled({ authenticated: true, user: { id: 1 } }, 'status'));

        API_KEY_NAMES.forEach((name) => expect(valueOf(name)).toBe(`secret-${name}`));
    });
});

describe('preference replies from a session that has ended', () => {
    // A socket whose replies are held back until the test releases them.
    const heldSocket = () => {
        const replies = [];
        return {
            emit: (_event, _message, reply) => replies.push(reply),
            release: (data) => replies.splice(0).forEach((reply) => reply({ success: true, data })),
        };
    };

    const previousUserReply = [
        { id: 7, name: 'gemini_api_key', value: 'secret-previous-user' },
        { id: 8, name: 'language', value: 'fr_FR' },
    ];

    test.each([
        ['fetch', fetchPreferences],
        ['save', updatePreferences],
        ['system fetch', fetchSystemPreferences],
        ['system save', updateSystemPreferences],
    ])('a pending %s cannot restore the keys after sign-out', async (_label, thunk) => {
        const socket = heldSocket();
        setApiKeys();
        const pending = store.dispatch(thunk({ socket }));

        store.dispatch({ type: logoutUser.fulfilled.type });
        socket.release(previousUserReply);
        await pending;

        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');
        expect(store.getState().preferences.status).toBe('idle');
        expect(store.getState().preferences.systemStatus).toBe('idle');
    });

    test('a late reply does not overwrite the next user\'s preferences', async () => {
        const previous = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket: previous }));
        store.dispatch({ type: logoutUser.fulfilled.type });

        // The next user signs in and their preferences load.
        const next = heldSocket();
        const loading = store.dispatch(fetchPreferences({ socket: next }));
        next.release([{ id: 21, name: 'language', value: 'el_GR' }]);
        await loading;

        previous.release(previousUserReply);
        await pending;

        expect(valueOf('language')).toBe('el_GR');
        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');
        expect(store.getState().preferences.status).toBe('succeeded');
    });

    test('a reply within the same session is still applied', async () => {
        const socket = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket }));
        socket.release([{ id: 30, name: 'language', value: 'de_DE' }]);
        await pending;

        expect(valueOf('language')).toBe('de_DE');
        expect(store.getState().preferences.activeRequestIds).toEqual([]);
        expect(store.getState().preferences.abandonedRequestIds).toEqual([]);
    });
});

describe('a signed-in account that changes without a sign-out', () => {
    const heldSocket = () => {
        const replies = [];
        return {
            emit: (_event, _message, reply) => replies.push(reply),
            release: (data) => replies.splice(0).forEach((reply) => reply({ success: true, data })),
        };
    };
    // Auth status uses user_id; login and initial setup serialize the same ID as id.
    const statusFor = (id, username = `user-${id}`) => loadAuthStatus.fulfilled({
        authenticated: true,
        user: { user_id: id, username },
    }, 'status');
    const signedInAs = (id) => {
        store.dispatch({ type: logoutUser.fulfilled.type });
        store.dispatch(statusFor(id));
    };

    test.each([
        ['an auth refresh', () => statusFor('second')],
        ['a sign-in', () => loginUser.fulfilled({ user: { id: 'second' } }, 'login', {})],
    ])('%s for another account drops the previous keys and pending replies', async (_label, action) => {
        signedInAs('first');
        setApiKeys();
        const previous = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket: previous }));

        store.dispatch(action());
        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');

        // The new account's preferences load, then the old account's reply arrives.
        const next = heldSocket();
        const loading = store.dispatch(fetchPreferences({ socket: next }));
        next.release([{ id: 41, name: 'language', value: 'el_GR' }]);
        await loading;
        previous.release([
            { id: 7, name: 'gemini_api_key', value: 'secret-previous-user' },
            { id: 8, name: 'language', value: 'fr_FR' },
        ]);
        await pending;

        expect(valueOf('language')).toBe('el_GR');
        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');
    });

    test('an auth refresh for the same account keeps the keys and pending replies', async () => {
        signedInAs('first');
        setApiKeys();
        const socket = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket }));

        store.dispatch(statusFor('first'));
        API_KEY_NAMES.forEach((name) => expect(valueOf(name)).toBe(`secret-${name}`));

        socket.release([{ id: 50, name: 'language', value: 'it_IT' }]);
        await pending;
        expect(valueOf('language')).toBe('it_IT');
    });

    const signedInReply = (thunk) => thunk.fulfilled({
        success: true,
        user: { id: 'first', username: 'operator' },
    }, 'sign-in', {});

    test.each([
        ['sign-in then status', () => signedInReply(loginUser), () => statusFor('first', 'operator')],
        ['initial setup then status', () => signedInReply(setupAdmin), () => statusFor('first', 'operator')],
        ['status then sign-in', () => statusFor('first', 'operator'), () => signedInReply(loginUser)],
    ])('%s for the same account keeps keys and pending replies', async (_label, first, refresh) => {
        store.dispatch({ type: logoutUser.fulfilled.type });
        store.dispatch(first());
        setApiKeys();
        const socket = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket }));

        store.dispatch(refresh());

        API_KEY_NAMES.forEach((name) => expect(valueOf(name)).toBe(`secret-${name}`));
        socket.release([{ id: 51, name: 'language', value: 'de_DE' }]);
        await pending;
        expect(valueOf('language')).toBe('de_DE');
        expect(store.getState().preferences.activeRequestIds).toEqual([]);
        expect(store.getState().preferences.abandonedRequestIds).toEqual([]);
    });

    test('a different account ID clears keys even when the username is reused', async () => {
        store.dispatch({ type: logoutUser.fulfilled.type });
        store.dispatch(statusFor('first', 'operator'));
        setApiKeys();
        const previous = heldSocket();
        const pending = store.dispatch(fetchPreferences({ socket: previous }));

        store.dispatch(statusFor('second', 'operator'));
        previous.release([{ id: 52, name: 'gemini_api_key', value: 'secret-previous-user' }]);
        await pending;

        API_KEY_NAMES.forEach((name) => expect(valueOf(name)).toBe(''));
        expect(JSON.stringify(store.getState().preferences)).not.toContain('secret-');
        expect(store.getState().preferences.status).toBe('idle');
    });
});
