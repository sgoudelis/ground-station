import React from 'react';
import {Alert,Box,Checkbox,Chip,Dialog,DialogActions,DialogContent,DialogContentText,DialogTitle,FormControlLabel,FormGroup,IconButton,Link,MenuItem,Paper,Stack,TextField,Typography,} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import EditOutlinedIcon from '@mui/icons-material/EditOutlined';
import LockOutlinedIcon from '@mui/icons-material/LockOutlined';
import { alpha } from '@mui/material/styles';
import { useTranslation } from 'react-i18next';
import { useDispatch, useSelector } from 'react-redux';
import CapsButton from '../common/capsbutton.jsx';
import { useSocket } from '../common/socket.jsx';
import { clearOidcResult, startOidcSignIn } from './auth-slice.jsx';
import { OIDC_INTENT_LINK, OIDC_INTENT_REAUTH } from './oidc.js';
import { useOidcErrorMessage } from './oidc-messages.jsx';
import { SettingsSection, SettingsSurface, SettingsSurfaceHeader } from '../settings/shared/index.js';

const tokenCardSx = {
    p: { xs: 1.5, sm: 2 },
    borderRadius: 1,
    bgcolor: (theme) => theme.palette.mode === 'dark'
        ? alpha(theme.palette.grey[700], 0.18)
        : alpha(theme.palette.grey[100], 0.9),
};

async function request(socket, cmd, data = null) {
    if (!socket?.connected) {
        throw new Error('Socket is disconnected. Reconnect before managing API tokens.');
    }
    const reply = await socket.timeout(20000).emitWithAck('api.call', { cmd, data });
    if (!reply?.success) {
        const failure = new Error(reply?.error || 'API-token request failed.');
        // `reauth_required`: the account has no password and must confirm at its provider.
        failure.code = reply?.error_code || null;
        throw failure;
    }
    return reply.data;
}

const TOKENS_PAGE = '/account/tokens';
// The token form waits here while an account without a password confirms at its provider.
// Name, scopes and expiry only: nothing secret.
const PENDING_FORM_STORAGE = 'gs.tokens.pending';

function savePendingForm(form) {
    try {
        window.sessionStorage.setItem(PENDING_FORM_STORAGE, JSON.stringify(form));
    } catch {
        // Without storage the person only has to fill the form in again.
    }
}

function takePendingForm() {
    try {
        const raw = window.sessionStorage.getItem(PENDING_FORM_STORAGE);
        window.sessionStorage.removeItem(PENDING_FORM_STORAGE);
        const parsed = raw ? JSON.parse(raw) : null;
        return parsed && typeof parsed === 'object' ? parsed : null;
    } catch {
        return null;
    }
}

function showDate(value) {
    return value ? new Date(value).toLocaleString() : '—';
}

export default function ApiTokensPage() {
    const { t } = useTranslation('dashboard');
    const { socket } = useSocket();
    const dispatch = useDispatch();
    const oidcErrorMessage = useOidcErrorMessage();
    const { user, oidcEnabled, oidcStarting, oidcStartError, oidcResult } = useSelector((state) => state.auth);
    // Older status replies carry neither field, so treat those as password accounts.
    const hasPassword = user?.has_password !== false;
    const hasIdentity = Boolean(user?.has_identity);
    // True once an account without a password has confirmed at the provider moments ago; the
    // backend then accepts an empty password until its fresh-session window closes.
    const [reauthConfirmed, setReauthConfirmed] = React.useState(false);
    // Outcome of a link attempt, shown once in the sign-in section.
    const [linkNotice, setLinkNotice] = React.useState(null);
    const [pendingIntent, setPendingIntent] = React.useState(null);
    const [linkOpen, setLinkOpen] = React.useState(false);
    const [linkPassword, setLinkPassword] = React.useState('');
    const [linkError, setLinkError] = React.useState('');
    const [tokens, setTokens] = React.useState([]);
    const [scopes, setScopes] = React.useState([]);
    const [loading, setLoading] = React.useState(true);
    const [busy, setBusy] = React.useState(false);
    const [error, setError] = React.useState('');
    const [createOpen, setCreateOpen] = React.useState(false);
    const [verificationOpen, setVerificationOpen] = React.useState(false);
    const [verificationError, setVerificationError] = React.useState('');
    const [name, setName] = React.useState('');
    const [password, setPassword] = React.useState('');
    const [selectedScopes, setSelectedScopes] = React.useState(['station:read']);
    const [expiry, setExpiry] = React.useState('365');
    const [createdSecret, setCreatedSecret] = React.useState('');
    const [copyError, setCopyError] = React.useState('');
    const [renameTarget, setRenameTarget] = React.useState(null);
    const [renameValue, setRenameValue] = React.useState('');
    const [revokeTarget, setRevokeTarget] = React.useState(null);

    const reload = React.useCallback(async () => {
        const data = await request(socket, 'tokens.list');
        setTokens(data || []);
    }, [socket]);

    React.useEffect(() => {
        let active = true;
        const load = () => {
            setLoading(true);
            Promise.all([request(socket, 'tokens.list'), request(socket, 'tokens.scopes')])
                .then(([tokenData, scopeData]) => {
                    if (!active) return;
                    setTokens(tokenData || []);
                    setScopes(scopeData || []);
                    setError('');
                })
                .catch((cause) => { if (active) setError(cause.message); })
                .finally(() => { if (active) setLoading(false); });
        };
        if (socket?.connected) load();
        socket?.on('connect', load);
        if (!socket) {
            setError('Socket is unavailable.');
            setLoading(false);
        }
        return () => { active = false; socket?.off('connect', load); };
    }, [socket]);

    // Coming back from the provider: finish what the person started on this page.
    React.useEffect(() => {
        if (!oidcResult) return;
        if (oidcResult.intent === OIDC_INTENT_REAUTH) {
            const pending = takePendingForm();
            if (pending) {
                setName(String(pending.name || ''));
                if (Array.isArray(pending.scopes)) setSelectedScopes(pending.scopes);
                if (pending.expiry) setExpiry(String(pending.expiry));
            }
            setReauthConfirmed(!oidcResult.errorCode);
            setVerificationError(oidcResult.errorCode ? oidcErrorMessage(oidcResult.errorCode) : '');
            setVerificationOpen(true);
            dispatch(clearOidcResult());
        } else if (oidcResult.intent === OIDC_INTENT_LINK) {
            setLinkNotice({ errorCode: oidcResult.errorCode });
            dispatch(clearOidcResult());
        }
    }, [oidcResult, dispatch, oidcErrorMessage]);

    // A start request that failed shows next to the action that sent it.
    React.useEffect(() => {
        if (!oidcStartError) return;
        if (pendingIntent === OIDC_INTENT_REAUTH) {
            setVerificationError(oidcErrorMessage(oidcStartError));
        } else if (pendingIntent === OIDC_INTENT_LINK) {
            // The dialog stays open, so a mistyped entry can be corrected.
            setLinkError(oidcErrorMessage(oidcStartError));
        }
    }, [oidcStartError, pendingIntent, oidcErrorMessage]);

    const openLink = () => {
        setLinkNotice(null);
        setLinkError('');
        setLinkPassword('');
        setLinkOpen(true);
    };

    const closeLink = () => {
        setLinkOpen(false);
        setLinkError('');
        setLinkPassword('');
    };

    // Linking adds a way to sign in, so the backend wants what the person typed in the dialog.
    const startLink = (password) => {
        setLinkError('');
        setPendingIntent(OIDC_INTENT_LINK);
        dispatch(startOidcSignIn({ intent: OIDC_INTENT_LINK, returnTo: TOKENS_PAGE, password }));
        setLinkPassword('');
    };

    const startReauth = () => {
        setVerificationError('');
        setPendingIntent(OIDC_INTENT_REAUTH);
        savePendingForm({ name, scopes: selectedScopes, expiry });
        dispatch(startOidcSignIn({ intent: OIDC_INTENT_REAUTH, returnTo: TOKENS_PAGE }));
    };

    const createToken = async () => {
        setBusy(true);
        setVerificationError('');
        try {
            const payload = await request(socket, 'tokens.create', {
                name,
                password,
                scopes: selectedScopes,
                expires_in_days: expiry === 'never' ? null : Number(expiry),
            });
            setVerificationOpen(false);
            setReauthConfirmed(false);
            setCreatedSecret(payload.token);
            setCopyError('');
            setName('');
            setSelectedScopes(['station:read']);
            // A list refresh failure must not prompt a retry of an already-created token.
            try {
                await reload();
            } catch (cause) {
                setError(cause.message);
            }
        } catch (cause) {
            if (cause.code === 'reauth_required') {
                // The confirmation is too old, or never happened, so offer the provider again.
                setReauthConfirmed(false);
                setVerificationError(t('api_tokens.verify_provider_expired', { defaultValue: 'Your confirmation has expired. Confirm with SSO again.' }));
            } else {
                setVerificationError(cause.message);
            }
        } finally {
            setPassword('');
            setBusy(false);
        }
    };

    const closeVerification = () => {
        if (busy) return;
        setVerificationOpen(false);
        setVerificationError('');
        setPassword('');
        setCreateOpen(true);
    };

    const renameToken = async () => {
        setBusy(true);
        setError('');
        try {
            await request(socket, 'tokens.rename', { token_id: renameTarget.id, name: renameValue });
            setRenameTarget(null);
            await reload();
        } catch (cause) {
            setError(cause.message);
        } finally {
            setBusy(false);
        }
    };

    const revokeToken = async () => {
        setBusy(true);
        setError('');
        try {
            await request(socket, 'tokens.revoke', { token_id: revokeTarget.id });
            setRevokeTarget(null);
            await reload();
        } catch (cause) {
            setError(cause.message);
        } finally {
            setBusy(false);
        }
    };

    const scopeLabel = (id) => scopes.find((scope) => scope.id === id)?.description || id;

    return (
        <SettingsSurface>
            <Stack spacing={2}>
                <SettingsSurfaceHeader
                    title={t('api_tokens.title', { defaultValue: 'API Tokens' })}
                    subtitle={t('api_tokens.intro', { defaultValue: 'Create personal tokens for external applications. Each token has only the access you select.' })}
                    actions={(
                        <CapsButton size="small" variant="contained" startIcon={<AddIcon />}
                            onClick={() => { setError(''); setCreateOpen(true); }} disabled={loading || scopes.length === 0}>
                            {t('api_tokens.create', { defaultValue: 'Create token' })}
                        </CapsButton>
                    )}
                />

                <Alert severity="info">
                    {t('api_tokens.reference_help', { defaultValue: 'Building a custom app or Home Assistant integration? The API reference lists endpoints and lets you try requests using a token from this page.' })}
                    {' '}
                    <Link href="/api/docs" target="_blank" rel="noopener noreferrer">
                        {t('api_tokens.reference_link', { defaultValue: 'Open API reference' })}
                    </Link>
                </Alert>

                {error && <Alert severity="error" onClose={() => setError('')}>{error}</Alert>}
                {/* Only when provider sign-in is on, so the page is unchanged otherwise. */}
                {oidcEnabled && (
                    <SettingsSection
                        title={t('api_tokens.signin_title', { defaultValue: 'Sign-in methods' })}
                        description={t('api_tokens.signin_help', { defaultValue: 'How you can sign in to this station.' })}
                    >
                        <Stack spacing={1.5}>
                            {linkNotice && (
                                <Alert severity={linkNotice.errorCode ? 'error' : 'success'} onClose={() => setLinkNotice(null)}>
                                    {linkNotice.errorCode
                                        ? oidcErrorMessage(linkNotice.errorCode)
                                        : t('api_tokens.link_success', { defaultValue: 'Your provider account is linked. You can now sign in with SSO.' })}
                                </Alert>
                            )}
                            <Stack direction="row" spacing={1} alignItems="center">
                                <Typography variant="body2" sx={{ minWidth: 160 }}>
                                    {t('api_tokens.method_password', { defaultValue: 'Password' })}
                                </Typography>
                                <Chip size="small" variant="outlined" color={hasPassword ? 'success' : 'default'}
                                    label={hasPassword
                                        ? t('api_tokens.method_on', { defaultValue: 'Set up' })
                                        : t('api_tokens.method_off', { defaultValue: 'Not set up' })} />
                            </Stack>
                            <Stack direction="row" spacing={1} alignItems="center">
                                <Typography variant="body2" sx={{ minWidth: 160 }}>
                                    {t('api_tokens.method_provider', { defaultValue: 'Provider account (SSO)' })}
                                </Typography>
                                <Chip size="small" variant="outlined" color={hasIdentity ? 'success' : 'default'}
                                    label={hasIdentity
                                        ? t('api_tokens.method_linked', { defaultValue: 'Linked' })
                                        : t('api_tokens.method_not_linked', { defaultValue: 'Not linked' })} />
                            </Stack>
                            {/* Linking is confirmed with the password, so an account without one cannot start it. */}
                            {!hasIdentity && hasPassword && (
                                <Box>
                                    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                                        {t('api_tokens.link_help', { defaultValue: 'Link your provider account so you can also sign in with SSO. Your password keeps working.' })}
                                    </Typography>
                                    <CapsButton size="small" variant="outlined" onClick={openLink} disabled={oidcStarting}>
                                        {t('api_tokens.link_provider', { defaultValue: 'Link provider account' })}
                                    </CapsButton>
                                </Box>
                            )}
                        </Stack>
                    </SettingsSection>
                )}
                <SettingsSection
                    title={t('api_tokens.list_title', { defaultValue: 'Your tokens' })}
                    description={t('api_tokens.list_help', { defaultValue: 'Review access, expiration, and usage. Revoke tokens you no longer need.' })}
                >
                    {loading ? (
                        <Typography variant="body2">{t('api_tokens.loading', { defaultValue: 'Loading tokens…' })}</Typography>
                    ) : tokens.length === 0 ? (
                        <Box sx={{ py: 3, textAlign: 'center' }}>
                            <Typography variant="body2" color="text.secondary">
                                {t('api_tokens.empty', { defaultValue: 'You have no API tokens yet.' })}
                            </Typography>
                        </Box>
                    ) : (
                        <Stack spacing={1.5}>
                            {tokens.map((token) => (
                                <Paper key={token.id} variant="outlined" sx={tokenCardSx}>
                                    <Stack direction={{ xs: 'column', sm: 'row' }} justifyContent="space-between" spacing={1}>
                                        <Box sx={{ minWidth: 0 }}>
                                            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                                                <Typography variant="subtitle1" fontWeight={600}>{token.name}</Typography>
                                                <Chip size="small" label={token.status} color={token.status === 'active' ? 'success' : 'default'} />
                                            </Stack>
                                            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5, fontFamily: 'monospace' }}>
                                                {token.hint}
                                            </Typography>
                                        </Box>
                                        {token.status === 'active' && (
                                            <Stack direction="row" alignItems="center">
                                                <IconButton size="small" aria-label={t('api_tokens.rename', { defaultValue: 'Rename token' })}
                                                    onClick={() => { setError(''); setRenameTarget(token); setRenameValue(token.name); }}>
                                                    <EditOutlinedIcon fontSize="small" />
                                                </IconButton>
                                                <IconButton size="small" color="error" aria-label={t('api_tokens.revoke', { defaultValue: 'Revoke token' })}
                                                    onClick={() => { setError(''); setRevokeTarget(token); }}>
                                                    <DeleteOutlineIcon fontSize="small" />
                                                </IconButton>
                                            </Stack>
                                        )}
                                    </Stack>
                                    <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap sx={{ mt: 1.5 }}>
                                        {token.scopes.map((scope) => <Chip key={scope} size="small" label={scope} variant="outlined" />)}
                                    </Stack>
                                    <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1.5 }}>
                                        {t('api_tokens.created', { defaultValue: 'Created' })}: {showDate(token.created_at)} ·
                                        {' '}{t('api_tokens.last_used', { defaultValue: 'Last used' })}: {showDate(token.last_used_at)} ·
                                        {' '}{t('api_tokens.expires', { defaultValue: 'Expires' })}: {token.expires_at ? showDate(token.expires_at) : t('api_tokens.never', { defaultValue: 'Never' })}
                                    </Typography>
                                </Paper>
                            ))}
                        </Stack>
                    )}
                </SettingsSection>
            </Stack>

            <Dialog open={createOpen} onClose={() => setCreateOpen(false)} fullWidth maxWidth="sm">
                <DialogTitle>{t('api_tokens.create', { defaultValue: 'Create token' })}</DialogTitle>
                <DialogContent sx={{ pt: '16px !important' }}>
                    <Stack spacing={2}>
                        {error && <Alert severity="error">{error}</Alert>}
                        <TextField label={t('api_tokens.name', { defaultValue: 'Name' })} value={name}
                            onChange={(event) => setName(event.target.value)} inputProps={{ maxLength: 80 }} autoFocus fullWidth size="small" />
                        <Box>
                            <Typography variant="subtitle2" gutterBottom>{t('api_tokens.scopes', { defaultValue: 'Access scopes' })}</Typography>
                            <FormGroup>
                                {scopes.map((scope) => (
                                    <FormControlLabel key={scope.id}
                                        control={<Checkbox checked={selectedScopes.includes(scope.id)} onChange={(event) => {
                                            setSelectedScopes((current) => event.target.checked
                                                ? [...current, scope.id]
                                                : current.filter((id) => id !== scope.id));
                                        }} />}
                                        label={<><Typography variant="body2">{scope.id}</Typography>
                                            <Typography variant="caption" color="text.secondary">{scopeLabel(scope.id)}</Typography></>}
                                    />
                                ))}
                            </FormGroup>
                        </Box>
                        <TextField select label={t('api_tokens.expiry', { defaultValue: 'Expires after' })}
                            value={expiry} onChange={(event) => setExpiry(event.target.value)} fullWidth size="small">
                            <MenuItem value="30">30 {t('api_tokens.days', { defaultValue: 'days' })}</MenuItem>
                            <MenuItem value="90">90 {t('api_tokens.days', { defaultValue: 'days' })}</MenuItem>
                            <MenuItem value="365">365 {t('api_tokens.days', { defaultValue: 'days' })}</MenuItem>
                            <MenuItem value="never">{t('api_tokens.never', { defaultValue: 'Never' })}</MenuItem>
                        </TextField>
                        <Typography variant="caption" color="text.secondary">
                            {t('api_tokens.fixed_scopes', { defaultValue: 'Scopes cannot be changed later. Create a replacement token to change access.' })}
                        </Typography>
                    </Stack>
                </DialogContent>
                <DialogActions>
                    <CapsButton onClick={() => setCreateOpen(false)}>{t('api_tokens.cancel', { defaultValue: 'Cancel' })}</CapsButton>
                    <CapsButton onClick={() => {
                        setError('');
                        setVerificationError('');
                        setCreateOpen(false);
                        setVerificationOpen(true);
                    }} variant="contained" disabled={!name.trim() || selectedScopes.length === 0}>
                        {t('api_tokens.continue', { defaultValue: 'Continue' })}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            <Dialog open={linkOpen} onClose={closeLink} fullWidth maxWidth="xs" aria-labelledby="link-verification-title">
                <Box component="form" onSubmit={(event) => {
                    event.preventDefault();
                    if (linkPassword && !oidcStarting) startLink(linkPassword);
                }}>
                    <DialogTitle id="link-verification-title" sx={{ pb: 1 }}>
                        <Stack direction="row" spacing={1.5} alignItems="center">
                            <Box sx={{ width: 40, height: 40, borderRadius: 2, display: 'grid', placeItems: 'center', bgcolor: 'warning.main', color: 'warning.contrastText' }}>
                                <LockOutlinedIcon />
                            </Box>
                            <Typography variant="h6" component="span" fontWeight={700}>
                                {t('api_tokens.verify_title', { defaultValue: 'Verify your identity' })}
                            </Typography>
                        </Stack>
                    </DialogTitle>
                    <DialogContent sx={{ pt: '24px !important' }}>
                        <Alert severity="warning" variant="outlined" sx={{ mb: 2 }}>
                            {t('api_tokens.link_verify_message', { defaultValue: 'Linking adds another way to sign in to your account. Enter your current password to confirm.' })}
                        </Alert>
                        {linkError && <Alert severity="error" sx={{ mb: 2 }}>{linkError}</Alert>}
                        <TextField label={t('api_tokens.password', { defaultValue: 'Current password' })}
                            type="password" autoComplete="current-password" value={linkPassword} autoFocus fullWidth size="small"
                            onChange={(event) => setLinkPassword(event.target.value)} />
                    </DialogContent>
                    <DialogActions sx={{ px: 3, pb: 2 }}>
                        <CapsButton onClick={closeLink} disabled={oidcStarting}>{t('api_tokens.cancel', { defaultValue: 'Cancel' })}</CapsButton>
                        <CapsButton type="submit" variant="contained" disabled={oidcStarting || !linkPassword}>
                            {t('api_tokens.link_provider', { defaultValue: 'Link provider account' })}
                        </CapsButton>
                    </DialogActions>
                </Box>
            </Dialog>

            <Dialog open={verificationOpen} onClose={closeVerification} fullWidth maxWidth="xs" aria-labelledby="token-verification-title">
                <Box component="form" onSubmit={(event) => {
                    event.preventDefault();
                    if (busy) return;
                    if (hasPassword) {
                        if (password) createToken();
                    } else if (reauthConfirmed) {
                        // The fresh provider session stands in for the password.
                        createToken();
                    } else {
                        startReauth();
                    }
                }}>
                    <DialogTitle id="token-verification-title" sx={{ pb: 1 }}>
                        <Stack direction="row" spacing={1.5} alignItems="center">
                            <Box sx={{ width: 40, height: 40, borderRadius: 2, display: 'grid', placeItems: 'center', bgcolor: 'warning.main', color: 'warning.contrastText' }}>
                                <LockOutlinedIcon />
                            </Box>
                            <Typography variant="h6" component="span" fontWeight={700}>
                                {t('api_tokens.verify_title', { defaultValue: 'Verify your identity' })}
                            </Typography>
                        </Stack>
                    </DialogTitle>
                    <DialogContent sx={{ pt: '24px !important' }}>
                        {hasPassword ? (
                            <Alert severity="warning" variant="outlined" sx={{ mb: 2 }}>
                                {t('api_tokens.verify_message', { defaultValue: 'API tokens grant access to your station. Enter your current password to confirm this token.' })}
                            </Alert>
                        ) : (
                            <Alert severity={reauthConfirmed ? 'success' : 'warning'} variant="outlined" sx={{ mb: 2 }}>
                                {reauthConfirmed
                                    ? t('api_tokens.verify_provider_done', { defaultValue: 'Identity confirmed. You can create the token now.' })
                                    : t('api_tokens.verify_provider_message', { defaultValue: 'API tokens grant access to your station. Your account signs in through your provider, so confirm there to create this token.' })}
                            </Alert>
                        )}
                        {verificationError && <Alert severity="error" sx={{ mb: 2 }}>{verificationError}</Alert>}
                        {hasPassword && (
                            <TextField label={t('api_tokens.password', { defaultValue: 'Current password' })}
                                type="password" autoComplete="current-password" value={password} autoFocus fullWidth size="small"
                                onChange={(event) => setPassword(event.target.value)} />
                        )}
                    </DialogContent>
                    <DialogActions sx={{ px: 3, pb: 2 }}>
                        <CapsButton onClick={closeVerification} disabled={busy}>{t('api_tokens.back', { defaultValue: 'Back' })}</CapsButton>
                        {hasPassword ? (
                            <CapsButton type="submit" variant="contained" disabled={busy || !password}>
                                {t('api_tokens.verify_create', { defaultValue: 'Verify and create token' })}
                            </CapsButton>
                        ) : (
                            <CapsButton type="submit" variant="contained" disabled={busy || oidcStarting}>
                                {reauthConfirmed
                                    ? t('api_tokens.create', { defaultValue: 'Create token' })
                                    : t('api_tokens.verify_provider_button', { defaultValue: 'Confirm with SSO' })}
                            </CapsButton>
                        )}
                    </DialogActions>
                </Box>
            </Dialog>

            <Dialog open={Boolean(createdSecret)} onClose={() => setCreatedSecret('')} fullWidth maxWidth="sm">
                <DialogTitle>{t('api_tokens.copy_title', { defaultValue: 'Copy your API token' })}</DialogTitle>
                <DialogContent>
                    {copyError && <Alert severity="error" sx={{ mb: 2 }}>{copyError}</Alert>}
                    <DialogContentText sx={{ mb: 2 }}>
                        {t('api_tokens.copy_once', { defaultValue: 'This is the only time the token will be shown. Store it securely before closing this window.' })}
                    </DialogContentText>
                    <TextField value={createdSecret} fullWidth inputProps={{ readOnly: true, style: { fontFamily: 'monospace' } }} />
                </DialogContent>
                <DialogActions>
                    <CapsButton startIcon={<ContentCopyIcon />} onClick={async () => {
                        try {
                            await navigator.clipboard.writeText(createdSecret);
                            setCopyError('');
                        } catch {
                            setCopyError(t('api_tokens.copy_failed', { defaultValue: 'Could not copy automatically. Select and copy the token manually.' }));
                        }
                    }}>
                        {t('api_tokens.copy', { defaultValue: 'Copy' })}
                    </CapsButton>
                    <CapsButton variant="contained" onClick={() => setCreatedSecret('')}>
                        {t('api_tokens.done', { defaultValue: 'Done' })}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            <Dialog open={Boolean(renameTarget)} onClose={() => setRenameTarget(null)} fullWidth maxWidth="xs">
                <DialogTitle>{t('api_tokens.rename', { defaultValue: 'Rename token' })}</DialogTitle>
                <DialogContent sx={{ pt: '16px !important' }}>
                    {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                    <TextField label={t('api_tokens.name', { defaultValue: 'Name' })} value={renameValue}
                        onChange={(event) => setRenameValue(event.target.value)} inputProps={{ maxLength: 80 }} fullWidth size="small" />
                </DialogContent>
                <DialogActions>
                    <CapsButton onClick={() => setRenameTarget(null)} disabled={busy}>{t('api_tokens.cancel', { defaultValue: 'Cancel' })}</CapsButton>
                    <CapsButton onClick={renameToken} disabled={busy || !renameValue.trim()}>{t('api_tokens.save', { defaultValue: 'Save' })}</CapsButton>
                </DialogActions>
            </Dialog>

            <Dialog open={Boolean(revokeTarget)} onClose={() => setRevokeTarget(null)}>
                <DialogTitle>{t('api_tokens.revoke', { defaultValue: 'Revoke token' })}</DialogTitle>
                <DialogContent sx={{ pt: '16px !important' }}>
                    {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                    <DialogContentText>
                        {t('api_tokens.revoke_confirm', { defaultValue: 'Revoke "{{name}}"? Applications using it will lose access immediately.', name: revokeTarget?.name })}
                    </DialogContentText>
                </DialogContent>
                <DialogActions>
                    <CapsButton onClick={() => setRevokeTarget(null)} disabled={busy}>{t('api_tokens.cancel', { defaultValue: 'Cancel' })}</CapsButton>
                    <CapsButton onClick={revokeToken} color="error" disabled={busy}>{t('api_tokens.revoke', { defaultValue: 'Revoke token' })}</CapsButton>
                </DialogActions>
            </Dialog>
        </SettingsSurface>
    );
}
