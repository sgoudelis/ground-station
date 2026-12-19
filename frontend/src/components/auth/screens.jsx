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
import CloudOffIcon from '@mui/icons-material/CloudOff';
import HttpsOutlinedIcon from '@mui/icons-material/HttpsOutlined';
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined';
import LockOpenOutlinedIcon from '@mui/icons-material/LockOpenOutlined';
import SyncProblemIcon from '@mui/icons-material/SyncProblem';
import TuneRoundedIcon from '@mui/icons-material/TuneRounded';
import { keyframes } from '@emotion/react';
import {
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Checkbox,
    CircularProgress,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Divider,
    FormControlLabel,
    IconButton,
    Stack,
    TextField,
    Tooltip,
    Typography,
} from '@mui/material';
import { alpha } from '@mui/material/styles';
import { useDispatch, useSelector } from 'react-redux';
import { useTranslation } from 'react-i18next';
import CapsButton from '../common/capsbutton.jsx';

import { GroundStationLogoMeridian } from '../common/logo-dataurl.js';
import { APP_NAME } from '../../config/branding.jsx';
import { useSocket } from '../common/socket.jsx';
import { fetchLocationForUserId } from '../settings/location-slice.jsx';
import DeferredIslandPlaceholder from '../common/deferredplaceholder.jsx';
import {
    clearOidcResult,
    loadAuthStatus,
    refreshOidcEnabled,
    loginUser,
    setupAdmin,
    startOidcSignIn,
} from './auth-slice.jsx';
import { useOidcErrorMessage } from './oidc-messages.jsx';

// The location wizard pulls in maplibre and timezone data; only the first-run
// setup screen needs it, so fetch it on demand instead of with the shell.
const LocationPage = React.lazy(() => import('../settings/location-form.jsx'));

const shellSx = {
    minHeight: '100vh',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    p: 2.5,
    bgcolor: 'background.default',
};

const cardSx = {
    width: '100%',
    maxWidth: 500,
    border: (theme) => `1px solid ${theme.palette.border?.main || theme.palette.divider}`,
    boxShadow: (theme) =>
        theme.palette.mode === 'dark'
            ? '0 20px 46px rgba(0, 0, 0, 0.42)'
            : '0 20px 46px rgba(15, 23, 42, 0.16)',
};

const loginCardSx = {
    ...cardSx,
    maxWidth: 350,
    position: 'relative',
};

const stationPanelSx = {
    p: 1.25,
    borderRadius: 1,
    border: (theme) => `1px solid ${theme.palette.divider}`,
    backgroundColor: (theme) =>
        alpha(theme.palette.primary.main, theme.palette.mode === 'dark' ? 0.14 : 0.08),
};

const fadeIn = keyframes`
    from {
        opacity: 0;
        transform: translateY(10px);
    }
    to {
        opacity: 1;
        transform: translateY(0);
    }
`;

const progressSweep = keyframes`
    0% { transform: translateX(-100%); }
    100% { transform: translateX(333%); }
`;
const SETUP_MODE_ADMIN_RECOVERY = 'admin_recovery';

function normalizeStationIdentity(station) {
    if (!station || typeof station !== 'object') {
        return { name: null, callsign: null };
    }
    const name = String(station.name || '').trim() || null;
    const callsign = String(station.callsign || '').trim().toUpperCase() || null;
    return { name, callsign };
}

function StationIdentityPanel({ station, showCallsign = true }) {
    const { name, callsign } = normalizeStationIdentity(station);
    const stationName = name || 'Ground Station';
    const renderedCallsign = showCallsign ? callsign : null;

    return (
        <Box sx={stationPanelSx}>
            <Typography variant="body2" align="center" fontWeight={700}>
                {stationName}
            </Typography>
            {renderedCallsign && (
                <Typography
                    variant="caption"
                    color="text.secondary"
                    sx={{ display: 'block', textAlign: 'center', mt: 0.25 }}
                >
                    {renderedCallsign}
                </Typography>
            )}
        </Box>
    );
}

function AuthCardHeader({ title, description }) {
    const { t } = useTranslation('dashboard');
    return (
        <Stack direction="row" spacing={1.5} alignItems="center">
            <Box
                component="img"
                src={GroundStationLogoMeridian}
                alt={APP_NAME}
                sx={{ width: 44, height: 44, objectFit: 'contain' }}
            />
            <Box>
                <Typography variant="h5" fontWeight={650}>
                    {title}
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ mt: 0.35 }}>
                    {description}
                </Typography>
            </Box>
        </Stack>
    );
}

function isHttpsPage() {
    if (typeof window === 'undefined') {
        return false;
    }
    return String(window.location?.protocol || '').trim().toLowerCase() === 'https:';
}

function LoginTransportSecurityIndicator({ isHttps, onOpenGuidance }) {
    const { t } = useTranslation('dashboard');
    const StatusIcon = isHttps ? HttpsOutlinedIcon : LockOpenOutlinedIcon;
    const indicatorColor = isHttps ? 'success.main' : 'warning.main';

    return (
        <Stack direction="row" spacing={0.5} alignItems="center">
            <StatusIcon sx={{ fontSize: 16, color: indicatorColor }} />
            <Typography
                variant="caption"
                component="span"
                sx={{
                    color: indicatorColor,
                    fontWeight: 600,
                    lineHeight: 1,
                    display: 'inline-flex',
                    alignItems: 'center',
                    transform: 'translateY(1px)',
                }}
            >
                {isHttps ? 'HTTPS' : 'HTTP'}
            </Typography>
            {!isHttps && (
                <Tooltip title={t('screens.transport_security_guidance', { defaultValue: 'Transport security guidance' })}>
                    <IconButton
                        size="small"
                        sx={{ p: 0.35 }}
                        aria-label={t('screens.open_transport_security_guidance', { defaultValue: 'Open transport security guidance' })}
                        onClick={onOpenGuidance}
                    >
                        <InfoOutlinedIcon sx={{ fontSize: 16 }} />
                    </IconButton>
                </Tooltip>
            )}
        </Stack>
    );
}

export function AdminRegistrationForm({
    title,
    description,
    station,
    showCallsign = true,
    cardMaxWidth = 500,
}) {
    const { t } = useTranslation('dashboard');
    const dispatch = useDispatch();
    const { loadingAction, error } = useSelector((state) => state.auth);

    const [username, setUsername] = React.useState('');
    const [password, setPassword] = React.useState('');
    const [confirmPassword, setConfirmPassword] = React.useState('');
    const [localError, setLocalError] = React.useState('');

    const handleSubmit = async (event) => {
        event.preventDefault();
        setLocalError('');

        if (!username.trim()) {
            setLocalError('Username is required.');
            return;
        }
        if (password.length < 8) {
            setLocalError('Password must be at least 8 characters long.');
            return;
        }
        if (password !== confirmPassword) {
            setLocalError('Passwords do not match.');
            return;
        }

        await dispatch(
            setupAdmin({
                username: username.trim(),
                password,
            })
        );
    };

    return (
        <Card sx={{ ...cardSx, maxWidth: cardMaxWidth }}>
            <CardContent sx={{ p: 3 }}>
                <Stack spacing={2}>
                    <AuthCardHeader title={title} description={description} />
                    <StationIdentityPanel station={station} showCallsign={showCallsign} />

                    {(localError || error) && (
                        <Alert severity="error">{localError || error}</Alert>
                    )}

                    <Box component="form" onSubmit={handleSubmit}>
                        <Stack spacing={2}>
                            <TextField
                                label={t('screens.username', { defaultValue: 'Username' })}
                                value={username}
                                onChange={(event) => setUsername(event.target.value)}
                                required
                                autoComplete="username"
                            />
                            <TextField
                                label={t('screens.password', { defaultValue: 'Password' })}
                                type="password"
                                value={password}
                                onChange={(event) => setPassword(event.target.value)}
                                required
                                autoComplete="new-password"
                            />
                            <TextField
                                label={t('screens.confirm_password', { defaultValue: 'Confirm password' })}
                                type="password"
                                value={confirmPassword}
                                onChange={(event) => setConfirmPassword(event.target.value)}
                                required
                                autoComplete="new-password"
                            />
                            <Button type="submit" variant="contained" disabled={loadingAction}>
                                {loadingAction ? 'Creating account...' : 'Create Admin Account'}
                            </Button>
                        </Stack>
                    </Box>
                </Stack>
            </CardContent>
        </Card>
    );
}

export function LoginScreen() {
    const { t } = useTranslation('dashboard');
    const dispatch = useDispatch();
    const {
        loadingAction,
        error,
        station,
        setupRequired,
        oidcEnabled,
        oidcStarting,
        oidcStartError,
        oidcResult,
    } = useSelector((state) => state.auth);
    const oidcErrorMessage = useOidcErrorMessage();
    // The backend reports the provider as enabled even before setup is done, but refuses to
    // start a flow until then, so the button waits for setup too.
    const showProviderButton = oidcEnabled && !setupRequired;
    // A failed start, or a failed round trip read from the callback redirect.
    const providerErrorCode = oidcStartError || oidcResult?.errorCode || null;

    React.useEffect(() => {
        dispatch(refreshOidcEnabled());
    }, [dispatch]);

    // Keep UI protocol state aligned with backend Secure-cookie behavior.
    const isHttps = React.useMemo(() => isHttpsPage(), []);
    const [username, setUsername] = React.useState('');
    const [password, setPassword] = React.useState('');
    const [keepSessionActive, setKeepSessionActive] = React.useState(false);
    const [localError, setLocalError] = React.useState('');
    const [showTlsGuidance, setShowTlsGuidance] = React.useState(false);

    const handleSubmit = async (event) => {
        event.preventDefault();
        setLocalError('');
        if (providerErrorCode) {
            dispatch(clearOidcResult());
        }

        if (!username.trim() || !password) {
            setLocalError('Username and password are required.');
            return;
        }

        await dispatch(
            loginUser({
                username: username.trim(),
                password,
                keepSessionActive,
            })
        );
    };

    return (
        <Box sx={shellSx}>
            <Card sx={loginCardSx}>
                <Box
                    sx={{
                        position: 'absolute',
                        top: 10,
                        right: 10,
                        zIndex: 2,
                    }}
                >
                    <LoginTransportSecurityIndicator
                        isHttps={isHttps}
                        onOpenGuidance={() => setShowTlsGuidance(true)}
                    />
                </Box>
                <CardContent sx={{ p: 3 }}>
                    <Stack spacing={2}>
                        <AuthCardHeader
                            title={t('screens.sign_in', { defaultValue: 'Sign In' })}
                            description={t('screens.authentication_is_required_to_use_this_ground_station_in', { defaultValue: 'Authentication is required to use this Ground Station instance.' })}
                        />
                        <StationIdentityPanel station={station} showCallsign={false} />
                        {(localError || error) && (
                            <Alert severity="error">{localError || error}</Alert>
                        )}
                        {providerErrorCode && (
                            <Alert severity="error" data-testid="oidc-error">
                                {oidcErrorMessage(providerErrorCode)}
                            </Alert>
                        )}
                        <Box component="form" onSubmit={handleSubmit}>
                            <Stack spacing={2}>
                                <TextField
                                    label={t('screens.username', { defaultValue: 'Username' })}
                                    value={username}
                                    onChange={(event) => setUsername(event.target.value)}
                                    autoComplete="username"
                                    size="small"
                                    required
                                />
                                <TextField
                                    label={t('screens.password', { defaultValue: 'Password' })}
                                    type="password"
                                    value={password}
                                    onChange={(event) => setPassword(event.target.value)}
                                    autoComplete="current-password"
                                    size="small"
                                    required
                                />
                                <FormControlLabel
                                    control={(
                                        <Checkbox
                                            size="small"
                                            checked={keepSessionActive}
                                            onChange={(event) => setKeepSessionActive(event.target.checked)}
                                        />
                                    )}
                                    label={t('screens.keep_session_alive', { defaultValue: 'Keep session alive' })}
                                />
                                <Typography variant="caption" color="text.secondary" sx={{ mt: -1 }}>
                                    {t('screens.unchecked_sessions_expire_after_15_days', { defaultValue: 'Unchecked sessions expire after 15 days.' })}
                                </Typography>
                                <Button type="submit" variant="contained" disabled={loadingAction}>
                                    {loadingAction ? 'Signing in...' : 'Sign In'}
                                </Button>
                            </Stack>
                        </Box>
                        {showProviderButton && (
                            <>
                                <Divider>
                                    <Typography variant="caption" color="text.secondary">
                                        {t('oidc.or', { defaultValue: 'or' })}
                                    </Typography>
                                </Divider>
                                {/* Password sign-in above stays available as the fallback. */}
                                <CapsButton
                                    variant="outlined"
                                    disabled={oidcStarting || loadingAction}
                                    onClick={() => dispatch(startOidcSignIn({ intent: 'signin' }))}
                                >
                                    {t('oidc.sign_in_with_provider', { defaultValue: 'Sign in with SSO' })}
                                </CapsButton>
                            </>
                        )}
                    </Stack>
                </CardContent>
            </Card>
            <Dialog
                open={showTlsGuidance}
                onClose={() => setShowTlsGuidance(false)}
                aria-labelledby="login-transport-security-dialog-title"
                maxWidth="xs"
                fullWidth
            >
                <DialogTitle id="login-transport-security-dialog-title">
                    {t('screens.http_connection_detected', { defaultValue: 'HTTP connection detected' })}
                </DialogTitle>
                <DialogContent
                    sx={{
                        // MUI zeroes top padding for DialogContent after DialogTitle.
                        pt: '12px !important',
                    }}
                >
                    <Stack spacing={1.25}>
                        <Typography variant="body2">
                            {t('screens.this_sign_in_page_is_currently_served_over_http', { defaultValue: 'This sign-in page is currently served over HTTP.' })}
                        </Typography>
                        <Typography variant="body2">
                            {t('screens.for_stronger_transport_security_put_ground_station_behin', { defaultValue: 'For stronger transport security, put Ground Station behind a TLS\n                            reverse proxy (for example Nginx, Caddy, or Traefik) and access it via' })}{' '}
                            <Box component="span" sx={{ fontFamily: 'monospace' }}>
                                {t('screens.https', { defaultValue: 'https://' })}
                            </Box>
                            .
                        </Typography>
                        <Typography variant="body2" color="text.secondary">
                            {t('screens.https_also_allows_the_backend_to_issue_auth_session_cook', { defaultValue: 'HTTPS also allows the backend to issue auth session cookies with the\n                            Secure flag.' })}
                        </Typography>
                    </Stack>
                </DialogContent>
                <DialogActions sx={{ px: 3, pb: 2 }}>
                    <CapsButton onClick={() => setShowTlsGuidance(false)} autoFocus>
                        {t('screens.close', { defaultValue: 'Close' })}
                    </CapsButton>
                </DialogActions>
            </Dialog>
        </Box>
    );
}

function SetupAdminRecoveryScreen({ station }) {
    const { t } = useTranslation('dashboard');
    return (
        <Box sx={shellSx}>
            <AdminRegistrationForm
                title={t('screens.create_administrator_account', { defaultValue: 'Create Administrator Account' })}
                description={t('screens.user_accounts_are_missing_create_a_new_admin_account_to_', { defaultValue: 'User accounts are missing. Create a new admin account to restore access.' })}
                station={station}
                showCallsign={false}
                cardMaxWidth={350}
            />
        </Box>
    );
}

function SetupWizardScreen() {
    const dispatch = useDispatch();
    const { socket } = useSocket();
    const { t } = useTranslation('dashboard');

    const [locationChecked, setLocationChecked] = React.useState(false);
    const [setupConnectionState, setSetupConnectionState] = React.useState(
        socket?.connected ? 'connected' : 'connecting'
    );
    const [reconnectAttempt, setReconnectAttempt] = React.useState(0);
    // Once setup has completed the backend closes the wizard's socket on purpose:
    // the remaining step, signing in, goes over HTTP.
    const [setupCompleted, setSetupCompleted] = React.useState(false);

    React.useEffect(() => {
        if (!socket) return undefined;

        let mounted = true;
        const handleSetupStatus = (statusPayload) => {
            if (!mounted) return;
            if (String(statusPayload?.state || '').toLowerCase() === 'completed') {
                setSetupCompleted(true);
            }
        };
        const refreshSetupStateAndLocation = async () => {
            if (mounted) {
                setSetupConnectionState('connected');
                setReconnectAttempt(0);
            }

            try {
                const authStatus = await dispatch(loadAuthStatus()).unwrap();
                // If setup no longer required, App will switch away from setup flow.
                if (authStatus && !authStatus.setup_required) {
                    if (mounted) {
                        setLocationChecked(true);
                    }
                    return;
                }
            } catch {
                // If auth status refresh fails, continue with setup location fetch.
            }

            try {
                await dispatch(
                    fetchLocationForUserId({ socket, suppressNotFoundWarning: true })
                ).unwrap();
            } catch {
                // Location fetch failures are surfaced in the location slice/toasts.
            } finally {
                if (mounted) {
                    setLocationChecked(true);
                }
            }
        };

        const handleDisconnect = () => {
            if (!mounted) return;
            setSetupConnectionState('disconnected');
        };

        const handleReconnectAttempt = (attempt) => {
            if (!mounted) return;
            setSetupConnectionState('reconnecting');
            setReconnectAttempt(Number(attempt) || 0);
        };

        const handleConnectError = () => {
            if (!mounted) return;
            setSetupConnectionState('disconnected');
        };

        if (socket.connected) {
            void refreshSetupStateAndLocation();
        } else if (mounted) {
            setSetupConnectionState('connecting');
        }

        socket.on('setup:status', handleSetupStatus);
        socket.on('connect', refreshSetupStateAndLocation);
        socket.on('disconnect', handleDisconnect);
        socket.on('reconnect_attempt', handleReconnectAttempt);
        socket.on('connect_error', handleConnectError);
        socket.on('reconnect_error', handleConnectError);
        return () => {
            mounted = false;
            socket.off('setup:status', handleSetupStatus);
            socket.off('connect', refreshSetupStateAndLocation);
            socket.off('disconnect', handleDisconnect);
            socket.off('reconnect_attempt', handleReconnectAttempt);
            socket.off('connect_error', handleConnectError);
            socket.off('reconnect_error', handleConnectError);
        };
    }, [dispatch, socket]);

    // The disconnect that follows a completed setup is expected, so it neither
    // shows the overlay nor disables the wizard's last button.
    const wizardBackendReady = setupConnectionState === 'connected' || setupCompleted;
    const showConnectionOverlay = !wizardBackendReady;
    const connectionOverlayState = (() => {
        if (setupConnectionState === 'reconnecting' && reconnectAttempt > 0) {
            return {
                icon: SyncProblemIcon,
                title: t('connection.backend_disconnected'),
                message: t('connection.reconnecting_attempt', { count: reconnectAttempt }),
                tone: 'warning',
            };
        }
        if (setupConnectionState === 'disconnected') {
            return {
                icon: CloudOffIcon,
                title: t('connection.backend_disconnected'),
                message: t('connection.reconnecting_message'),
                tone: 'info',
            };
        }
        return {
            icon: CloudOffIcon,
            title: t('connection.connecting_to_backend'),
            message: t('connection.establishing_backend_connection'),
            tone: 'info',
        };
    })();
    const ConnectionStatusIcon = connectionOverlayState.icon;

    if (!locationChecked) {
        return (
            <Box sx={shellSx}>
                <Stack direction="row" spacing={1.5} alignItems="center">
                    <CircularProgress size={22} />
                    <Typography variant="body1">{t('connection.loading_setup_state')}</Typography>
                </Stack>
            </Box>
        );
    }

    return (
        <Dialog
            open
            onClose={() => {}}
            disableEscapeKeyDown
            aria-labelledby="setup-flow-dialog-title"
            maxWidth="lg"
            fullWidth
            PaperProps={{
                sx: {
                    borderRadius: { xs: 2, sm: 3 },
                    border: '1px solid',
                    borderColor: 'divider',
                    boxShadow: 24,
                    display: 'flex',
                    flexDirection: 'column',
                    m: { xs: 1, sm: 3 },
                    width: { xs: 'calc(100% - 16px)', sm: 'calc(100% - 48px)' },
                    height: { xs: 'calc(100dvh - 16px)', sm: 'min(820px, calc(100dvh - 48px))' },
                    maxHeight: 'calc(100dvh - 16px)',
                },
            }}
        >
            <DialogTitle
                id="setup-flow-dialog-title"
                sx={{
                    py: 2,
                    px: { xs: 2, sm: 3 },
                    display: 'flex',
                    alignItems: 'center',
                    lineHeight: 1.2,
                    gap: 1.5,
                    fontSize: { xs: '1.1rem', sm: '1.25rem' },
                    fontWeight: 650,
                    color: 'text.primary',
                }}
            >
                <Box sx={{ display: 'flex', p: 1, borderRadius: 1.5, bgcolor: (theme) => alpha(theme.palette.primary.main, 0.1), color: 'primary.main' }}>
                    <TuneRoundedIcon fontSize="small" />
                </Box>
                {t('screens.ground_station_setup', { defaultValue: 'Ground Station Setup' })}
            </DialogTitle>
            <DialogContent
                dividers
                sx={{
                    px: { xs: 1.5, sm: 3 },
                    pt: '0 !important',
                    pb: { xs: 1.5, sm: 2.5 },
                    display: 'flex',
                    flexDirection: 'column',
                    flex: 1,
                    minHeight: 0,
                    overflow: 'hidden',
                    position: 'relative',
                }}
            >
                <Box sx={{ flex: 1, minHeight: 0, display: 'flex' }}>
                    <React.Suspense fallback={<DeferredIslandPlaceholder />}>
                        <LocationPage
                            wizardMode
                            wizardRequireAdminSetup
                            wizardBackendReady={wizardBackendReady}
                        />
                    </React.Suspense>
                </Box>
                {showConnectionOverlay && (
                    <Box
                        sx={{
                            position: 'absolute',
                            inset: 0,
                            zIndex: 8,
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            px: 2,
                            py: 3,
                            backgroundColor: (theme) => theme.palette.surface.scrim,
                            backdropFilter: 'blur(4px)',
                        }}
                    >
                        <Box
                            sx={{
                                animation: `${fadeIn} 0.2s ease-out`,
                                backgroundColor: (theme) =>
                                    theme.palette.statusSurface?.[connectionOverlayState.tone]
                                    || theme.palette.surface.raised,
                                border: '1px solid',
                                borderColor: (theme) =>
                                    alpha(
                                        theme.palette[connectionOverlayState.tone]?.main
                                            || theme.palette.text.secondary,
                                        theme.palette.mode === 'dark' ? 0.6 : 0.45
                                    ),
                                borderRadius: 1,
                                p: 3,
                                minWidth: 280,
                                maxWidth: 320,
                                boxShadow: (theme) =>
                                    theme.palette.mode === 'dark'
                                        ? '0 8px 24px rgba(0, 0, 0, 0.45)'
                                        : '0 8px 24px rgba(15, 23, 42, 0.16)',
                            }}
                        >
                            <Box
                                sx={{
                                    display: 'flex',
                                    alignItems: 'center',
                                    gap: 2,
                                    mb: 2,
                                }}
                            >
                                <ConnectionStatusIcon
                                    sx={{
                                        fontSize: 24,
                                        color: (theme) =>
                                            theme.palette[connectionOverlayState.tone]?.main
                                            || theme.palette.text.secondary,
                                    }}
                                />
                                <Box sx={{ minWidth: 0 }}>
                                    <Typography
                                        variant="subtitle1"
                                        sx={{
                                            color: 'text.primary',
                                            fontWeight: 500,
                                            mb: 0.5,
                                            fontSize: '1rem',
                                        }}
                                    >
                                        {connectionOverlayState.title}
                                    </Typography>
                                    <Typography
                                        variant="body2"
                                        sx={{
                                            color: 'text.secondary',
                                            fontSize: '0.875rem',
                                        }}
                                    >
                                        {connectionOverlayState.message}
                                    </Typography>
                                </Box>
                            </Box>

                            <Box
                                sx={{
                                    width: '100%',
                                    height: 2,
                                    backgroundColor: (theme) => theme.palette.state.disabledBg,
                                    borderRadius: 1,
                                    overflow: 'hidden',
                                    position: 'relative',
                                }}
                            >
                                <Box
                                    sx={{
                                        height: '100%',
                                        width: '30%',
                                        backgroundColor: (theme) =>
                                            theme.palette[connectionOverlayState.tone]?.main
                                            || theme.palette.text.secondary,
                                        borderRadius: 1,
                                        animation: `${progressSweep} 2s infinite ease-in-out`,
                                    }}
                                />
                            </Box>
                        </Box>
                    </Box>
                )}
            </DialogContent>
        </Dialog>
    );
}

export function SetupScreen() {
    const station = useSelector((state) => state.auth.station);
    const setupMode = useSelector((state) => String(state.auth.setupMode || '').trim().toLowerCase());
    if (setupMode === SETUP_MODE_ADMIN_RECOVERY) {
        return <SetupAdminRecoveryScreen station={station} />;
    }
    return <SetupWizardScreen />;
}
