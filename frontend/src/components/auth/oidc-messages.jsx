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

import * as React from 'react';
import { useTranslation } from 'react-i18next';

/**
 * Translated text for each provider sign-in error code. Every key is a literal `t()` call so
 * the i18n coverage check can see it; never build these keys from the code itself.
 * Uses the `dashboard` namespace whatever namespace the calling screen uses.
 */
export function useOidcErrorMessage() {
    const { t } = useTranslation('dashboard');
    return React.useCallback(
        (code) => {
            switch (code) {
                case 'disabled':
                    return t('oidc.errors.disabled', { defaultValue: 'Sign-in through a provider is turned off on this station.' });
                case 'flow_invalid':
                    return t('oidc.errors.flow_invalid', { defaultValue: 'This sign-in attempt expired or was already used. Please try again.' });
                case 'provider_error':
                    return t('oidc.errors.provider_error', { defaultValue: 'The sign-in provider could not be reached or returned an error. Try again, or sign in with your password.' });
                case 'token_invalid':
                    return t('oidc.errors.token_invalid', { defaultValue: 'The answer from the sign-in provider could not be verified. Ask your administrator to check the provider settings.' });
                case 'no_role':
                    return t('oidc.errors.no_role', { defaultValue: 'Your provider account is not in a group that has access to this station.' });
                case 'cancelled':
                    return t('oidc.errors.cancelled', { defaultValue: 'Sign-in was cancelled.' });
                case 'busy':
                    return t('oidc.errors.busy', { defaultValue: 'Too many sign-ins are in progress. Wait a moment and try again.' });
                case 'setup_required':
                    return t('oidc.errors.setup_required', { defaultValue: 'Finish setting up the station before signing in through a provider.' });
                case 'user_disabled':
                    return t('oidc.errors.user_disabled', { defaultValue: 'This account is disabled.' });
                case 'username_taken':
                    return t('oidc.errors.username_taken', { defaultValue: 'A local account already uses this name. Sign in with its password, then link your provider account from your account settings.' });
                case 'identity_in_use':
                    return t('oidc.errors.identity_in_use', { defaultValue: 'This provider account is already linked to another user.' });
                case 'already_linked':
                    return t('oidc.errors.already_linked', { defaultValue: 'Your account is already linked to a provider account.' });
                case 'identity_mismatch':
                    return t('oidc.errors.identity_mismatch', { defaultValue: 'You signed in at the provider as a different person. Sign in there as yourself to confirm.' });
                case 'session_required':
                    return t('oidc.errors.session_required', { defaultValue: 'Your session has ended. Sign in again.' });
                case 'password_incorrect':
                    return t('oidc.errors.password_incorrect', { defaultValue: 'Incorrect password.' });
                case 'account_locked':
                    return t('oidc.errors.account_locked', { defaultValue: 'This account is temporarily locked. Try again later.' });
                default:
                    return t('oidc.errors.unknown', { defaultValue: 'Sign-in through the provider failed. Please try again.' });
            }
        },
        [t]
    );
}
