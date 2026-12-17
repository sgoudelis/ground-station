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

import { createAsyncThunk, createSlice } from '@reduxjs/toolkit';
import {
    OIDC_ERROR_UNKNOWN,
    OIDC_INTENT_SIGNIN,
    normalizeOidcErrorCode,
    rememberOidcReturn,
} from './oidc.js';

const AUTH_API_BASE = '/api/auth';
const SETUP_MODE_NONE = 'none';
const SETUP_MODE_FULL = 'full_setup';
const SETUP_MODE_ADMIN_RECOVERY = 'admin_recovery';

const callUsersApi = async (socket, cmd, data = null) => {
    if (!socket?.connected) {
        throw new Error('Socket is disconnected. Reconnect before managing users.');
    }
    try {
        const reply = await socket.timeout(20000).emitWithAck('api.call', { cmd, data });
        if (!reply?.success) {
            throw new Error(reply?.error || 'User-management request failed.');
        }
        if (cmd === 'users.list' ? !Array.isArray(reply.data) : !reply.data?.id) {
            throw new Error('Invalid user-management response.');
        }
        return reply.data;
    } catch (error) {
        // A timed-out mutation may have committed; prompt a refresh before any retry.
        if (/timed out/i.test(error?.message || '')) {
            throw new Error('Request timed out. Refresh the users list before retrying.');
        }
        throw error;
    }
};

const parseErrorMessage = async (response, fallbackMessage = 'Request failed.') => {
    try {
        const payload = await response.json();
        return payload?.detail || payload?.error || fallbackMessage;
    } catch {
        return fallbackMessage;
    }
};

const buildHeaders = (hasJsonBody = false) => {
    const headers = {};
    if (hasJsonBody) {
        headers['Content-Type'] = 'application/json';
    }
    return headers;
};

export const loadAuthStatus = createAsyncThunk(
    'auth/loadStatus',
    async (_unused, { rejectWithValue }) => {
        try {
            const response = await fetch(`${AUTH_API_BASE}/status`, {
                method: 'GET',
                headers: buildHeaders(false),
                credentials: 'same-origin',
            });
            if (!response.ok) {
                return rejectWithValue(await parseErrorMessage(response, 'Failed to get auth status.'));
            }
            return await response.json();
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to get auth status.');
        }
    }
);

// The sign-in screen asks again whether a provider is enabled: an admin may have changed the
// setting since the app loaded, and the answer from startup would hide or show the wrong button.
export const refreshOidcEnabled = createAsyncThunk(
    'auth/refreshOidcEnabled',
    async (_unused, { rejectWithValue }) => {
        try {
            const response = await fetch(`${AUTH_API_BASE}/status`, {
                method: 'GET',
                headers: buildHeaders(false),
                credentials: 'same-origin',
            });
            if (!response.ok) {
                return rejectWithValue(null);
            }
            const payload = await response.json();
            return Boolean(payload?.oidc_enabled);
        } catch {
            return rejectWithValue(null);
        }
    }
);

export const loginUser = createAsyncThunk(
    'auth/login',
    async ({ username, password, keepSessionActive = false }, { rejectWithValue }) => {
        try {
            const response = await fetch(`${AUTH_API_BASE}/login`, {
                method: 'POST',
                headers: buildHeaders(true),
                credentials: 'same-origin',
                body: JSON.stringify({
                    username,
                    password,
                    keep_session_active: Boolean(keepSessionActive),
                }),
            });
            if (!response.ok) {
                return rejectWithValue(await parseErrorMessage(response, 'Login failed.'));
            }
            return await response.json();
        } catch (error) {
            return rejectWithValue(error?.message || 'Login failed.');
        }
    }
);

export const setupAdmin = createAsyncThunk(
    'auth/setupAdmin',
    async ({ username, password }, { rejectWithValue }) => {
        try {
            const response = await fetch(`${AUTH_API_BASE}/setup-admin`, {
                method: 'POST',
                headers: buildHeaders(true),
                credentials: 'same-origin',
                body: JSON.stringify({ username, password }),
            });
            if (!response.ok) {
                return rejectWithValue(
                    await parseErrorMessage(response, 'Failed to create initial admin account.')
                );
            }
            return await response.json();
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to create initial admin account.');
        }
    }
);

export const logoutUser = createAsyncThunk(
    'auth/logout',
    async () => {
        try {
            await fetch(`${AUTH_API_BASE}/logout`, {
                method: 'POST',
                headers: buildHeaders(false),
                credentials: 'same-origin',
            });
        } catch {
            // Logout should still clear local auth state even when network request fails.
        }
        return { success: true };
    }
);

// Ask the backend for the provider's sign-in address, remember where to come back to, and leave
// the app for the provider. Failures carry a short code from the response `detail`.
export const startOidcSignIn = createAsyncThunk(
    'auth/startOidcSignIn',
    // `password` is only sent for a link, which the backend refuses without it.
    async ({ intent = OIDC_INTENT_SIGNIN, returnTo = '/', password } = {}, { rejectWithValue }) => {
        let response;
        try {
            response = await fetch(`${AUTH_API_BASE}/oidc/start`, {
                method: 'POST',
                headers: buildHeaders(true),
                credentials: 'same-origin',
                body: JSON.stringify(password ? { intent, password } : { intent }),
            });
        } catch {
            return rejectWithValue(OIDC_ERROR_UNKNOWN);
        }
        if (!response.ok) {
            return rejectWithValue(normalizeOidcErrorCode(await parseErrorMessage(response, '')));
        }
        let payload = null;
        try {
            payload = await response.json();
        } catch {
            payload = null;
        }
        const authorizationUrl = String(payload?.authorization_url || '');
        if (!/^https?:\/\//i.test(authorizationUrl)) {
            return rejectWithValue(OIDC_ERROR_UNKNOWN);
        }
        rememberOidcReturn(intent, returnTo);
        window.location.assign(authorizationUrl);
        return { intent };
    }
);

export const fetchUsers = createAsyncThunk(
    'auth/fetchUsers',
    async ({ socket }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.list');
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to fetch users.');
        }
    }
);

export const createUser = createAsyncThunk(
    'auth/createUser',
    async ({ socket, username, password, role }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.create', { username, password, role });
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to create user.');
        }
    }
);

export const updateUser = createAsyncThunk(
    'auth/updateUser',
    async ({ socket, userId, role, isActive }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.update', {
                user_id: userId,
                role,
                is_active: isActive,
            });
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to update user.');
        }
    }
);

export const resetUserPassword = createAsyncThunk(
    'auth/resetUserPassword',
    async ({ socket, userId, password }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.reset_password', { user_id: userId, password });
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to reset user password.');
        }
    }
);

export const unlinkUserIdentity = createAsyncThunk(
    'auth/unlinkUserIdentity',
    async ({ socket, userId }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.unlink_identity', { user_id: userId });
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to remove the provider link.');
        }
    }
);

export const deleteUser = createAsyncThunk(
    'auth/deleteUser',
    async ({ socket, userId }, { rejectWithValue }) => {
        try {
            return await callUsersApi(socket, 'users.delete', { user_id: userId });
        } catch (error) {
            return rejectWithValue(error?.message || 'Failed to delete user.');
        }
    }
);

const authSlice = createSlice({
    name: 'auth',
    initialState: {
        user: null,
        station: null,
        authenticated: false,
        showLogoutConfirmation: true,
        setupRequired: false,
        setupMode: SETUP_MODE_NONE,
        statusInitialized: false,
        loadingStatus: true,
        loadingAction: false,
        users: [],
        usersLoading: false,
        error: null,
        // Provider sign-in. `oidcEnabled` is the backend's flag; the button also stays hidden
        // while setup is required, because the backend refuses to start a flow then.
        oidcEnabled: false,
        oidcStarting: false,
        // Short error code from a failed start request.
        oidcStartError: null,
        // `{ intent, errorCode }` read from the callback redirect, until a screen handles it.
        oidcResult: null,
    },
    reducers: {
        clearAuthState: (state) => {
            state.user = null;
            state.authenticated = false;
            state.setupMode = SETUP_MODE_NONE;
            state.error = null;
        },
        setShowLogoutConfirmation: (state, action) => {
            state.showLogoutConfirmation = Boolean(action.payload);
        },
        setOidcResult: (state, action) => {
            state.oidcResult = action.payload || null;
        },
        clearOidcResult: (state) => {
            state.oidcResult = null;
            state.oidcStartError = null;
        },
    },
    extraReducers: (builder) => {
        builder
            .addCase(loadAuthStatus.pending, (state) => {
                // Only the very first auth status bootstrap should block the app shell.
                if (!state.statusInitialized) {
                    state.loadingStatus = true;
                }
                state.error = null;
            })
            .addCase(loadAuthStatus.fulfilled, (state, action) => {
                const payload = action.payload || {};
                const setupMode = String(payload.setup_mode || '').trim().toLowerCase();
                state.loadingStatus = false;
                state.statusInitialized = true;
                state.setupRequired = Boolean(payload.setup_required);
                if (!state.setupRequired) {
                    state.setupMode = SETUP_MODE_NONE;
                } else if (setupMode === SETUP_MODE_ADMIN_RECOVERY) {
                    state.setupMode = SETUP_MODE_ADMIN_RECOVERY;
                } else {
                    // Backward compatibility for backend versions that do not yet return setup_mode.
                    state.setupMode = SETUP_MODE_FULL;
                }
                // The server just ended this session. A request cut off by that has left a connection
                // error behind, which means nothing on the sign-in screen.
                if (state.authenticated && !payload.authenticated) state.error = null;
                state.authenticated = Boolean(payload.authenticated);
                state.user = payload.user || null;
                state.station = payload.station || null;
                state.oidcEnabled = Boolean(payload.oidc_enabled);
            })
            .addCase(loadAuthStatus.rejected, (state, action) => {
                state.loadingStatus = false;
                state.statusInitialized = true;
                state.authenticated = false;
                state.user = null;
                state.station = null;
                state.setupMode = SETUP_MODE_NONE;
                state.error = action.payload || action.error?.message || 'Failed to load auth status.';
            })
            .addCase(loginUser.pending, (state) => {
                state.loadingAction = true;
                state.error = null;
            })
            .addCase(loginUser.fulfilled, (state, action) => {
                state.loadingAction = false;
                state.setupRequired = false;
                state.setupMode = SETUP_MODE_NONE;
                state.authenticated = true;
                state.user = action.payload?.user || null;
            })
            .addCase(loginUser.rejected, (state, action) => {
                state.loadingAction = false;
                state.error = action.payload || action.error?.message || 'Login failed.';
            })
            .addCase(setupAdmin.pending, (state) => {
                state.loadingAction = true;
                state.error = null;
            })
            .addCase(setupAdmin.fulfilled, (state, action) => {
                state.loadingAction = false;
                state.setupRequired = false;
                state.setupMode = SETUP_MODE_NONE;
                state.authenticated = true;
                state.user = action.payload?.user || null;
            })
            .addCase(setupAdmin.rejected, (state, action) => {
                state.loadingAction = false;
                state.error =
                    action.payload || action.error?.message || 'Failed to create initial admin account.';
            })
            .addCase(logoutUser.pending, (state) => {
                state.loadingAction = true;
            })
            .addCase(logoutUser.fulfilled, (state) => {
                state.loadingAction = false;
                state.authenticated = false;
                state.user = null;
            })
            .addCase(logoutUser.rejected, (state) => {
                state.loadingAction = false;
                state.authenticated = false;
                state.user = null;
            })
            // A failed refresh keeps what startup reported.
            .addCase(refreshOidcEnabled.fulfilled, (state, action) => {
                state.oidcEnabled = action.payload;
            })
            .addCase(startOidcSignIn.pending, (state) => {
                state.oidcStarting = true;
                state.oidcStartError = null;
                state.oidcResult = null;
            })
            .addCase(startOidcSignIn.fulfilled, (state) => {
                // The page is navigating to the provider; keep the button disabled until it does.
                state.oidcStarting = true;
            })
            .addCase(startOidcSignIn.rejected, (state, action) => {
                state.oidcStarting = false;
                state.oidcStartError = action.payload || OIDC_ERROR_UNKNOWN;
            })
            .addCase(fetchUsers.pending, (state) => {
                state.usersLoading = true;
                state.error = null;
            })
            .addCase(fetchUsers.fulfilled, (state, action) => {
                state.usersLoading = false;
                state.users = Array.isArray(action.payload) ? action.payload : [];
            })
            .addCase(fetchUsers.rejected, (state, action) => {
                state.usersLoading = false;
                state.error = action.payload || action.error?.message || 'Failed to fetch users.';
            })
            .addCase(createUser.fulfilled, (state, action) => {
                const created = action.payload;
                if (!created) return;
                state.users = [...state.users, created];
            })
            .addCase(updateUser.fulfilled, (state, action) => {
                const updated = action.payload;
                if (!updated) return;
                // Merge: the reply leaves out list-only fields such as has_identity.
                state.users = state.users.map((user) => (user.id === updated.id ? { ...user, ...updated } : user));
            })
            .addCase(resetUserPassword.fulfilled, (state, action) => {
                const updated = action.payload;
                if (!updated) return;
                state.users = state.users.map((user) => (user.id === updated.id ? { ...user, ...updated } : user));
            })
            .addCase(unlinkUserIdentity.fulfilled, (state, action) => {
                const updated = action.payload;
                if (!updated) return;
                state.users = state.users.map((user) => (user.id === updated.id ? { ...user, ...updated } : user));
            })
            .addCase(deleteUser.fulfilled, (state, action) => {
                const deleted = action.payload;
                if (!deleted?.id) return;
                state.users = state.users.filter((user) => user.id !== deleted.id);
            })
            .addMatcher(
                (action) =>
                    action.type === createUser.pending.type ||
                    action.type === updateUser.pending.type ||
                    action.type === resetUserPassword.pending.type ||
                    action.type === unlinkUserIdentity.pending.type ||
                    action.type === deleteUser.pending.type,
                (state) => {
                    // Keep the users table and dialogs in sync with in-flight user-management requests.
                    state.loadingAction = true;
                    state.error = null;
                }
            )
            .addMatcher(
                (action) =>
                    action.type === createUser.fulfilled.type ||
                    action.type === updateUser.fulfilled.type ||
                    action.type === resetUserPassword.fulfilled.type ||
                    action.type === unlinkUserIdentity.fulfilled.type ||
                    action.type === deleteUser.fulfilled.type,
                (state) => {
                    state.loadingAction = false;
                    state.error = null;
                }
            )
            .addMatcher(
                (action) =>
                    action.type === createUser.rejected.type ||
                    action.type === updateUser.rejected.type ||
                    action.type === resetUserPassword.rejected.type ||
                    action.type === unlinkUserIdentity.rejected.type ||
                    action.type === deleteUser.rejected.type,
                (state, action) => {
                    state.loadingAction = false;
                    state.error = action.payload || action.error?.message || 'Auth operation failed.';
                }
            );
    },
});

export const { clearAuthState, setShowLogoutConfirmation, setOidcResult, clearOidcResult } =
    authSlice.actions;
export default authSlice.reducer;
