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
import { clearAuthState, logoutUser } from '../auth/auth-slice.jsx';
import { persistor, store } from '../common/store.jsx';
import { setPreference } from './preferences-slice.jsx';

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

describe('preferences after sign-out', () => {
    test.each([
        ['sign-out', () => ({ type: logoutUser.fulfilled.type })],
        ['sign-out that failed on the server', () => ({ type: logoutUser.rejected.type })],
        ['a dropped session', () => clearAuthState()],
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
