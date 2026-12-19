import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import en from '../../../i18n/locales/en/settings.json';
import OidcSetupHelp, { redirectAddress } from '../oidc-setup-help.jsx';

const strings = en.app_settings;
const ISSUER = 'https://idp.example/application/o/gs/';

const socketReplying = (reply) => {
    const socket = { timeout: vi.fn(), emitWithAck: vi.fn() };
    socket.timeout.mockReturnValue(socket);
    if (reply instanceof Error) socket.emitWithAck.mockRejectedValue(reply);
    else socket.emitWithAck.mockResolvedValue(reply);
    return socket;
};

const runTest = async (socket, issuerUrl = ISSUER) => {
    render(<OidcSetupHelp socket={socket} issuerUrl={issuerUrl} redirectBaseUrl="" />);
    fireEvent.click(screen.getByRole('button', { name: strings.oidc_test_button }));
    return screen.findByTestId('oidc-test-result');
};

describe('redirect address', () => {
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('uses the address the browser reached the app at', () => {
        expect(redirectAddress('', 'http://station.local:7000'))
            .toBe('http://station.local:7000/api/auth/oidc/callback');
    });

    it('uses the configured public address when one is set', () => {
        expect(redirectAddress(' https://gs.example.org/ ', 'http://station.local:7000'))
            .toBe('https://gs.example.org/api/auth/oidc/callback');
    });

    it('shows the address and copies it', async () => {
        const writeText = vi.fn().mockResolvedValue();
        vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
        render(<OidcSetupHelp socket={null} issuerUrl="" redirectBaseUrl="https://gs.example.org" />);

        const field = screen.getByRole('textbox', { name: strings.oidc_redirect_title });
        expect(field).toHaveValue('https://gs.example.org/api/auth/oidc/callback');
        expect(field).toHaveAttribute('readonly');

        fireEvent.click(screen.getByRole('button', { name: strings.oidc_redirect_copy }));
        await vi.waitFor(() => expect(writeText)
            .toHaveBeenCalledWith('https://gs.example.org/api/auth/oidc/callback'));
    });
});

describe('provider connection test', () => {
    it('sends the issuer URL as typed and reports a provider that was found', async () => {
        const socket = socketReplying({ success: true, data: { issuer: ISSUER, algorithms: ['RS256'] } });

        const result = await runTest(socket, `  ${ISSUER} `);

        expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
            cmd: 'test-oidc-connection',
            data: { issuer_url: ISSUER },
        });
        expect(result).toHaveTextContent('Provider found. It signs tokens with RS256.');
    });

    it('reports a provider that lists no algorithms without naming any', async () => {
        const result = await runTest(socketReplying({ success: true, data: { issuer: ISSUER, algorithms: [] } }));

        expect(result).toHaveTextContent(strings.oidc_test_ok);
    });

    it.each([
        ['missing_issuer', strings.oidc_test_missing_issuer],
        ['insecure_issuer', strings.oidc_test_insecure],
        ['insecure_token_endpoint', strings.oidc_test_insecure],
        ['unreachable:ConnectError', strings.oidc_test_unreachable],
        ['http_404', 'The provider answered with HTTP 404. Check the issuer URL.'],
        ['invalid_json', strings.oidc_test_not_a_provider],
        ['discovery_issuer_mismatch', strings.oidc_test_issuer_mismatch],
        ['no_supported_algorithm', strings.oidc_test_hs_only],
        ['invalid_jwks', strings.oidc_test_no_keys],
        ['check_running', strings.oidc_test_busy],
        ['something_new', strings.oidc_test_failed],
    ])('explains the failure %s', async (reason, message) => {
        const result = await runTest(socketReplying({ success: false, error: reason }));

        expect(result).toHaveTextContent(message);
    });

    it('reports a test that got no answer', async () => {
        const result = await runTest(socketReplying(new Error('operation has timed out')));

        expect(result).toHaveTextContent(strings.oidc_test_failed);
    });

    it('cannot be started without a connection', () => {
        render(<OidcSetupHelp socket={null} issuerUrl={ISSUER} redirectBaseUrl="" />);

        expect(screen.getByRole('button', { name: strings.oidc_test_button })).toBeDisabled();
    });
});
