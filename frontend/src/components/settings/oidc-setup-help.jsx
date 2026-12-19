/** Copyright (c) 2026 Efstratios Goudelis. SPDX-License-Identifier: GPL-3.0-or-later */
import React, { useState } from 'react';
import { Alert, Box, IconButton, InputAdornment, Stack, TextField, Tooltip, Typography } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import { useTranslation } from 'react-i18next';
import CapsButton from '../common/capsbutton.jsx';

// Must match OIDC_CALLBACK_PATH in backend/server/startup.py.
const CALLBACK_PATH = '/api/auth/oidc/callback';
const TEST_TIMEOUT_MS = 40000;

// The address the backend will send to the provider: the override when one is set, else
// the address this browser reached the app at.
export const redirectAddress = (redirectBaseUrl, origin = window.location.origin) => {
    const base = String(redirectBaseUrl || '').trim() || origin;
    return `${base.replace(/\/+$/, '')}${CALLBACK_PATH}`;
};

// One literal t() per reason, so the strings stay visible to translators.
const failureMessage = (t, reason) => {
    const code = String(reason || '');
    if (code === 'missing_issuer') return t('app_settings.oidc_test_missing_issuer');
    if (code.startsWith('insecure_')) return t('app_settings.oidc_test_insecure');
    if (code.startsWith('unreachable')) return t('app_settings.oidc_test_unreachable');
    if (code.startsWith('http_')) {
        return t('app_settings.oidc_test_http', { status: code.slice('http_'.length) });
    }
    if (code === 'invalid_json') return t('app_settings.oidc_test_not_a_provider');
    if (code === 'discovery_issuer_mismatch') return t('app_settings.oidc_test_issuer_mismatch');
    if (code === 'no_supported_algorithm') return t('app_settings.oidc_test_hs_only');
    if (code === 'invalid_jwks') return t('app_settings.oidc_test_no_keys');
    if (code === 'check_running') return t('app_settings.oidc_test_busy');
    return t('app_settings.oidc_test_failed');
};

/**
 * Two aids for setting up a sign-in provider: the redirect address to register there, and
 * a test of the issuer URL as typed, before it is saved.
 */
export default function OidcSetupHelp({ socket, issuerUrl, redirectBaseUrl, disabled }) {
    const { t } = useTranslation('settings');
    const [copied, setCopied] = useState(false);
    const [testing, setTesting] = useState(false);
    // `{ ok, message }` for the last test, cleared when another one starts.
    const [result, setResult] = useState(null);
    const address = redirectAddress(redirectBaseUrl);

    const handleCopy = async () => {
        try {
            await navigator.clipboard.writeText(address);
            setCopied(true);
        } catch {
            // No clipboard access (plain http on another host): the field can still be selected.
            setCopied(false);
        }
    };

    const handleTest = async () => {
        if (!socket) return;
        setTesting(true);
        setResult(null);
        try {
            const reply = await socket
                .timeout(TEST_TIMEOUT_MS)
                .emitWithAck('api.call', {
                    cmd: 'test-oidc-connection',
                    data: { issuer_url: String(issuerUrl || '').trim() },
                });
            if (reply?.success) {
                const algorithms = (reply.data?.algorithms || []).join(', ');
                setResult({
                    ok: true,
                    message: algorithms
                        ? t('app_settings.oidc_test_ok_algorithms', { algorithms })
                        : t('app_settings.oidc_test_ok'),
                });
            } else {
                setResult({ ok: false, message: failureMessage(t, reply?.error) });
            }
        } catch {
            setResult({ ok: false, message: t('app_settings.oidc_test_failed') });
        } finally {
            setTesting(false);
        }
    };

    return (
        <Box
            sx={{
                mt: 1.25,
                p: 1.5,
                border: '1px solid',
                borderColor: 'divider',
                borderRadius: 1,
            }}
        >
            <Stack spacing={1.25}>
                <Box>
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                        {t('app_settings.oidc_redirect_title')}
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                        {t('app_settings.oidc_redirect_help')}
                    </Typography>
                </Box>
                <TextField
                    size="small"
                    fullWidth
                    value={address}
                    onFocus={(event) => event.target.select()}
                    slotProps={{
                        htmlInput: {
                            readOnly: true,
                            'aria-label': t('app_settings.oidc_redirect_title'),
                        },
                        input: {
                            endAdornment: (
                                <InputAdornment position="end">
                                    <Tooltip
                                        title={copied
                                            ? t('app_settings.oidc_redirect_copied')
                                            : t('app_settings.oidc_redirect_copy')}
                                    >
                                        <IconButton
                                            edge="end"
                                            size="small"
                                            onClick={handleCopy}
                                            onBlur={() => setCopied(false)}
                                            aria-label={t('app_settings.oidc_redirect_copy')}
                                        >
                                            <ContentCopyIcon fontSize="small" />
                                        </IconButton>
                                    </Tooltip>
                                </InputAdornment>
                            ),
                        },
                    }}
                />
                <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
                    <CapsButton
                        variant="outlined"
                        onClick={handleTest}
                        disabled={disabled || testing || !socket}
                    >
                        {testing
                            ? t('app_settings.oidc_test_running')
                            : t('app_settings.oidc_test_button')}
                    </CapsButton>
                    <Typography variant="caption" color="text.secondary">
                        {t('app_settings.oidc_test_help')}
                    </Typography>
                </Stack>
                {result && (
                    <Alert severity={result.ok ? 'success' : 'error'} data-testid="oidc-test-result">
                        {result.message}
                    </Alert>
                )}
            </Stack>
        </Box>
    );
}
