/**
 * @license
 * Copyright (c) 2025 Efstratios Goudelis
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

// Sign-in through an OpenID Connect provider leaves the app for the provider's page and comes
// back through /api/auth/oidc/callback, which always redirects to /?oidc=<intent> on success or
// /?oidc_error=<code> on failure. This module remembers where the person started and reads that
// result back before the router's index redirect to /earthview drops the query string.

export const OIDC_INTENT_SIGNIN = 'signin';
export const OIDC_INTENT_LINK = 'link';
export const OIDC_INTENT_REAUTH = 'reauth';
export const OIDC_INTENTS = [OIDC_INTENT_SIGNIN, OIDC_INTENT_LINK, OIDC_INTENT_REAUTH];

// Every code the backend can put in `oidc_error` or in an HTTP error `detail`. Anything else is
// shown as OIDC_ERROR_UNKNOWN: text from the URL is never rendered.
export const OIDC_ERROR_CODES = [
    'disabled',
    'flow_invalid',
    'provider_error',
    'token_invalid',
    'no_role',
    'cancelled',
    'busy',
    'setup_required',
    'user_disabled',
    'username_taken',
    'identity_in_use',
    'already_linked',
    'identity_mismatch',
    'session_required',
    'password_incorrect',
    'account_locked',
];
export const OIDC_ERROR_UNKNOWN = 'unknown';

const PENDING_KEY = 'gs.oidc.pending';

export function normalizeOidcErrorCode(value) {
    const code = String(value || '').trim();
    return OIDC_ERROR_CODES.includes(code) ? code : OIDC_ERROR_UNKNOWN;
}

// Only same-origin paths: a stored value is never allowed to send the person off-site.
function safeReturnPath(value) {
    const path = String(value || '');
    return path.startsWith('/') && !path.startsWith('//') ? path : '/';
}

function getSessionStorage(win) {
    try {
        return win?.sessionStorage || null;
    } catch {
        // Storage can be blocked by browser privacy settings; the flow still works without it.
        return null;
    }
}

/**
 * Remember which flow is starting and where to land afterwards. sessionStorage survives the
 * round trip through the provider in the same tab and is not shared with other tabs.
 */
export function rememberOidcReturn(intent, returnTo = '/', win = window) {
    const storage = getSessionStorage(win);
    if (!storage) return;
    try {
        storage.setItem(PENDING_KEY, JSON.stringify({ intent, returnTo: safeReturnPath(returnTo) }));
    } catch {
        // A full or blocked storage only costs the return path, not the sign-in.
    }
}

function takePending(win) {
    const storage = getSessionStorage(win);
    if (!storage) return null;
    try {
        const raw = storage.getItem(PENDING_KEY);
        storage.removeItem(PENDING_KEY);
        const parsed = raw ? JSON.parse(raw) : null;
        return parsed && typeof parsed === 'object' ? parsed : null;
    } catch {
        return null;
    }
}

/**
 * Read and remove `oidc` / `oidc_error` from the address bar. Call once at startup, before the
 * router is created. Returns null when the page was not opened by the provider's callback,
 * otherwise `{ intent, errorCode }` where errorCode is null on success.
 *
 * Link and reauth start from a page inside the app; on return the address is rewritten to that
 * page so the router lands there instead of on the default /earthview.
 */
export function consumeOidcRedirect(win = window) {
    const location = win?.location;
    if (!location) return null;
    const params = new URLSearchParams(location.search || '');
    if (!params.has('oidc') && !params.has('oidc_error')) {
        return null;
    }

    const succeeded = params.has('oidc') && !params.has('oidc_error');
    const pending = takePending(win);
    const pendingIntent = OIDC_INTENTS.includes(pending?.intent) ? pending.intent : null;
    const reportedIntent = OIDC_INTENTS.includes(params.get('oidc')) ? params.get('oidc') : null;
    // The error redirect carries no intent, so the remembered one says which flow failed.
    const intent = (succeeded ? reportedIntent : pendingIntent) || pendingIntent || OIDC_INTENT_SIGNIN;
    const errorCode = succeeded ? null : normalizeOidcErrorCode(params.get('oidc_error'));

    params.delete('oidc');
    params.delete('oidc_error');
    const path = intent === OIDC_INTENT_SIGNIN ? location.pathname : safeReturnPath(pending?.returnTo);
    const query = params.toString();
    win.history?.replaceState?.(win.history.state, '', `${path}${query ? `?${query}` : ''}${location.hash || ''}`);

    return { intent, errorCode };
}
