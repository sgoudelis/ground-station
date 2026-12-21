import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

let socketValue = null;
const navigateMock = vi.fn();
const toastSuccessMock = vi.fn();
const toastErrorMock = vi.fn();

vi.mock('react-router', async () => {
    const actual = await vi.importActual('react-router');
    return {
        ...actual,
        useNavigate: () => navigateMock,
    };
});

vi.mock('../../common/socket.jsx', () => ({
    useSocket: () => ({ socket: socketValue }),
}));

// Runtime-config tests isolate the independently persisted activity choice.
vi.mock('../../../hooks/useUsageSettings.js', () => ({
    useUsageSettings: () => ({
        status: { enabled: false }, enabled: false, loading: false, error: '', dirty: false,
        onChange: vi.fn(), reset: vi.fn(), reload: vi.fn(), save: vi.fn().mockResolvedValue(true),
    }),
}));

vi.mock('../../../utils/toast-with-timestamp.jsx', () => ({
    toast: {
        success: (...args) => toastSuccessMock(...args),
        error: (...args) => toastErrorMock(...args),
    },
}));

// Injected by tests to verify translated values win and missing ones fall back to defaultValue.
let translations = {};

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => translations[key] ?? options?.defaultValue ?? key,
    }),
}));

import AppSettingsForm from '../app-settings-form.jsx';

function buildPayload({
    host = '0.0.0.0',
    port = 5000,
    hostSource = 'file',
    hostLocked = false,
    portLocked = false,
    portApplyMode = 'restart_required',
} = {}) {
    return {
        config_path: '/tmp/app_config.json',
        fields: [
            {
                key: 'host',
                value_type: 'string',
                default: '0.0.0.0',
                description: 'Host interface used by the backend web server.',
                apply_mode: 'restart_required',
                minimum: null,
                maximum: null,
                choices: null,
                sensitive: false,
                cli_flag: '--host',
            },
            {
                key: 'port',
                value_type: 'integer',
                default: 5000,
                description: 'TCP port used by the backend web server.',
                apply_mode: portApplyMode,
                minimum: 1,
                maximum: 65535,
                choices: null,
                sensitive: false,
                cli_flag: '--port',
            },
        ],
        values: {
            host,
            port,
        },
        source: {
            host: hostSource,
            port: portLocked ? 'cli' : 'file',
        },
        locked: {
            host: hostLocked,
            port: portLocked,
        },
        defined_in_file: {
            host: true,
            port: true,
        },
        overridden_by_cli: [hostLocked && 'host', portLocked && 'port'].filter(Boolean),
    };
}

describe('app-settings-form', () => {
    beforeEach(() => {
        socketValue = null;
        translations = {};
        navigateMock.mockReset();
        toastSuccessMock.mockReset();
        toastErrorMock.mockReset();
    });

    it('loads and saves settings, then shows restart-required state', async () => {
        const initialPayload = buildPayload();
        const updatedPayload = {
            ...buildPayload({ host: '127.0.0.1' }),
            changed_keys: ['host'],
            changed_hot_keys: [],
            changed_restart_keys: ['host'],
            restart_required: true,
        };

        socketValue = {
            emit: vi.fn((event, payload, callback) => {
                if (event === 'api.call' && payload?.cmd === 'get-app-config') {
                    callback({ success: true, data: initialPayload });
                    return;
                }
                if (event === 'api.call' && payload?.cmd === 'update-app-config') {
                    callback({ success: true, data: updatedPayload });
                }
            }),
        };

        render(<AppSettingsForm />);

        await screen.findByLabelText('Host');
        expect(screen.getByRole('heading', { name: 'Application Settings' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
        expect(screen.getByText('2 settings')).toBeInTheDocument();

        fireEvent.change(screen.getByLabelText('Host'), {
            target: { value: '127.0.0.1' },
        });
        expect(screen.getAllByText('Unsaved changes').length).toBeGreaterThan(0);
        fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));

        await screen.findByRole('button', { name: 'Open Maintenance' });

        const submissionCall = socketValue.emit.mock.calls.find(
            (call) => call[0] === 'api.call' && call[1]?.cmd === 'update-app-config'
        );
        expect(submissionCall).toBeTruthy();
        expect(submissionCall[1]).toEqual({
            cmd: 'update-app-config',
            data: { values: { host: '127.0.0.1' } },
        });
        expect(toastSuccessMock).toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: 'Open Maintenance' }));
        expect(navigateMock).toHaveBeenCalledWith('/admin/system/maintenance/system');
    });

    it('keeps CLI-controlled backend ports read-only', async () => {
        socketValue = {
            emit: vi.fn((event, payload, callback) => {
                if (event === 'api.call' && payload?.cmd === 'get-app-config') {
                    callback({ success: true, data: buildPayload({ port: 7001, portLocked: true }) });
                }
            }),
        };

        render(<AppSettingsForm />);

        expect(await screen.findByLabelText('Port')).toBeDisabled();
        expect(screen.getByLabelText('Host')).not.toBeDisabled();
        expect(screen.getByText('Set by startup command (read-only)')).toBeInTheDocument();
        expect(socketValue.emit).not.toHaveBeenCalledWith(
            'api.call',
            expect.objectContaining({ cmd: 'update-app-config' }),
            expect.any(Function)
        );
    });

    it('renders backend validation errors when save fails', async () => {
        const initialPayload = buildPayload();

        socketValue = {
            emit: vi.fn((event, payload, callback) => {
                if (event === 'api.call' && payload?.cmd === 'get-app-config') {
                    callback({ success: true, data: initialPayload });
                    return;
                }
                if (event === 'api.call' && payload?.cmd === 'update-app-config') {
                    callback({
                        success: false,
                        error: 'One or more settings are invalid',
                        data: {
                            validation_errors: {
                                port: 'Value must be <= 65535',
                            },
                        },
                    });
                }
            }),
        };

        render(<AppSettingsForm />);

        await screen.findByLabelText('Port');

        fireEvent.change(screen.getByLabelText('Port'), {
            target: { value: '99999' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));

        await waitFor(() => {
            expect(screen.getByText('Value must be <= 65535')).toBeInTheDocument();
        });
        expect(toastErrorMock).toHaveBeenCalledWith('One or more settings are invalid');
    });

    it('groups fields by subsystem in section blocks', async () => {
        const initialPayload = buildPayload({ portApplyMode: 'hot' });

        socketValue = {
            emit: vi.fn((event, payload, callback) => {
                if (event === 'api.call' && payload?.cmd === 'get-app-config') {
                    callback({ success: true, data: initialPayload });
                }
            }),
        };

        render(<AppSettingsForm />);

        await screen.findByLabelText('Host');
        expect(screen.getByRole('heading', { name: 'Network' })).toBeInTheDocument();
        expect(screen.getAllByText('Saved').length).toBeGreaterThan(0);
    });
    it('translates backend-provided field descriptions and falls back to the backend text', async () => {
        // The backend schema only provides an English description, with no i18n field.
        translations = { 'app_settings.field_host': 'Translated host description.' };
        socketValue = {
            emit: vi.fn((event, payload, callback) => {
                if (event === 'api.call' && payload?.cmd === 'get-app-config') {
                    callback({ success: true, data: buildPayload() });
                }
            }),
        };

        render(<AppSettingsForm />);

        // Present in the locale bundle -> renders the translation.
        expect(await screen.findByText('Translated host description.')).toBeInTheDocument();
        // Missing from the locale bundle -> falls back to the backend text, not a raw key.
        expect(screen.getByText('TCP port used by the backend web server.')).toBeInTheDocument();
    });

    describe('provider sign-in settings', () => {
        const SECRET_KEY = 'oidc_client_secret';

        // The backend never sends a stored secret back: its value is empty and `secret_set`
        // says whether one exists.
        function buildOidcPayload({ secretSet = true } = {}) {
            const field = (key, valueType = 'string', extra = {}) => ({
                key, value_type: valueType, default: valueType === 'boolean' ? false : '',
                description: `${key} description`, apply_mode: 'hot', minimum: null, maximum: null,
                choices: null, sensitive: false, cli_flag: null, ...extra,
            });
            const keys = ['oidc_issuer_url', 'oidc_client_id', SECRET_KEY, 'oidc_admin_group'];
            return {
                config_path: '/tmp/app_config.json',
                fields: [
                    field('oidc_enabled', 'boolean'),
                    ...keys.map((key) => field(key, 'string', { sensitive: key === SECRET_KEY })),
                ],
                values: {
                    oidc_enabled: true,
                    oidc_issuer_url: 'https://idp.example/application/o/gs/',
                    oidc_client_id: 'ground-station',
                    [SECRET_KEY]: '',
                    oidc_admin_group: 'gs-admins',
                },
                secret_set: { [SECRET_KEY]: secretSet },
                source: {}, locked: {}, defined_in_file: {}, overridden_by_cli: [],
            };
        }

        function renderWithSocket(payload) {
            socketValue = {
                emit: vi.fn((event, request, callback) => {
                    if (request?.cmd === 'get-app-config') callback({ success: true, data: payload });
                    if (request?.cmd === 'update-app-config') {
                        callback({ success: true, data: { ...payload, changed_keys: [SECRET_KEY] } });
                    }
                }),
            };
            render(<AppSettingsForm />);
        }

        const submitted = () => socketValue.emit.mock.calls
            .find((call) => call[1]?.cmd === 'update-app-config')?.[1];

        it('shows the fields in their own group with readable labels', async () => {
            renderWithSocket(buildOidcPayload());

            expect(await screen.findByLabelText('OIDC Client ID')).toHaveValue('ground-station');
            expect(screen.getByRole('heading', { name: 'Sign-in Provider (OpenID Connect)' })).toBeInTheDocument();
            expect(screen.getByLabelText('OIDC Client Secret')).toHaveValue('');
            expect(screen.getByText(/A secret is stored\./)).toBeInTheDocument();
        });

        it('keeps the stored secret when other settings are saved', async () => {
            renderWithSocket(buildOidcPayload());

            fireEvent.change(await screen.findByLabelText('OIDC Admin Group'), { target: { value: 'ops' } });
            fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));

            await waitFor(() => expect(submitted()).toBeTruthy());
            expect(submitted().data).toEqual({ values: { oidc_admin_group: 'ops' } });
        });

        it('replaces the secret when a new one is typed', async () => {
            renderWithSocket(buildOidcPayload());
            const replacement = ['new', 'value'].join('-');

            fireEvent.change(await screen.findByLabelText('OIDC Client Secret'), { target: { value: replacement } });
            fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));

            await waitFor(() => expect(submitted()).toBeTruthy());
            expect(submitted().data).toEqual({ values: { [SECRET_KEY]: replacement } });
        });

        it('clears the stored secret only through the explicit clear action', async () => {
            renderWithSocket(buildOidcPayload());

            fireEvent.click(await screen.findByRole('button', { name: 'Clear stored secret' }));
            expect(screen.getByText('The stored secret will be removed when you save.')).toBeInTheDocument();
            expect(screen.getByLabelText('OIDC Client Secret')).toBeDisabled();
            fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));

            await waitFor(() => expect(submitted()).toBeTruthy());
            expect(submitted().data).toEqual({ values: {}, clear_secrets: [SECRET_KEY] });
        });

        it('lets the admin take back a clear before saving', async () => {
            renderWithSocket(buildOidcPayload());

            fireEvent.click(await screen.findByRole('button', { name: 'Clear stored secret' }));
            fireEvent.click(screen.getByRole('button', { name: 'Keep stored secret' }));

            expect(screen.getByRole('button', { name: 'Save Settings' })).toBeDisabled();
        });

        it('offers no clear action when no secret is stored', async () => {
            renderWithSocket(buildOidcPayload({ secretSet: false }));

            await screen.findByLabelText('OIDC Client Secret');
            expect(screen.queryByRole('button', { name: 'Clear stored secret' })).toBeNull();
            expect(screen.queryByText(/A secret is stored\./)).toBeNull();
        });
    });
});
