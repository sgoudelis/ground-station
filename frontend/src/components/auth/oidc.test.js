import { describe, expect, it, vi } from 'vitest';

import { OIDC_ERROR_CODES, consumeOidcRedirect, rememberOidcReturn } from './oidc.js';

// A stand-in window: the code only touches location, history and sessionStorage.
function fakeWindow(search, { pathname = '/', hash = '', stored = {} } = {}) {
    const data = { ...stored };
    return {
        location: { pathname, search, hash },
        history: { state: { idx: 0 }, replaceState: vi.fn() },
        sessionStorage: {
            getItem: (key) => (key in data ? data[key] : null),
            setItem: (key, value) => { data[key] = String(value); },
            removeItem: (key) => { delete data[key]; },
        },
        data,
    };
}

describe('provider sign-in redirect', () => {
    it('does nothing when the page was not opened by the callback', () => {
        const win = fakeWindow('?tab=1');

        expect(consumeOidcRedirect(win)).toBeNull();
        expect(win.history.replaceState).not.toHaveBeenCalled();
    });

    it('reads a successful sign-in and strips the parameter, keeping the rest of the address', () => {
        const win = fakeWindow('?oidc=signin&keep=1', { hash: '#top' });

        expect(consumeOidcRedirect(win)).toEqual({ intent: 'signin', errorCode: null });
        expect(win.history.replaceState).toHaveBeenCalledWith({ idx: 0 }, '', '/?keep=1#top');
    });

    it('sends a link or reauth result back to the page the flow started from', () => {
        const win = fakeWindow('?oidc=reauth');
        rememberOidcReturn('reauth', '/account/tokens', win);

        expect(consumeOidcRedirect(win)).toEqual({ intent: 'reauth', errorCode: null });
        expect(win.history.replaceState).toHaveBeenCalledWith({ idx: 0 }, '', '/account/tokens');
        // The remembered flow is used once.
        expect(win.data).toEqual({});
    });

    it('takes the intent of a failed flow from what was remembered, since the error has none', () => {
        const win = fakeWindow('?oidc_error=identity_mismatch');
        rememberOidcReturn('link', '/preferences', win);

        expect(consumeOidcRedirect(win)).toEqual({ intent: 'link', errorCode: 'identity_mismatch' });
        expect(win.history.replaceState).toHaveBeenCalledWith({ idx: 0 }, '', '/preferences');
    });

    it.each(OIDC_ERROR_CODES)('passes the known error code %s through', (code) => {
        expect(consumeOidcRedirect(fakeWindow(`?oidc_error=${code}`)).errorCode).toBe(code);
    });

    it('never passes text from the address bar through as an error', () => {
        const win = fakeWindow('?oidc_error=%3Cb%3EYou%20have%20been%20hacked%3C%2Fb%3E');

        expect(consumeOidcRedirect(win)).toEqual({ intent: 'signin', errorCode: 'unknown' });
    });

    it('refuses a remembered return address that leaves the site', () => {
        const win = fakeWindow('?oidc=link', {
            stored: { 'gs.oidc.pending': JSON.stringify({ intent: 'link', returnTo: '//evil.example/x' }) },
        });

        consumeOidcRedirect(win);

        expect(win.history.replaceState).toHaveBeenCalledWith({ idx: 0 }, '', '/');
    });
});
