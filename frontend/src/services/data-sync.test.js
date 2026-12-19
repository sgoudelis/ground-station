// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import { expect, test, vi } from 'vitest';
import { store } from '../components/common/store.jsx';
import { initializeAppData } from './data-sync.js';

test('gets the decoder list with the other data on each connect', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(console, 'log').mockImplementation(() => {});
    let decoders = [{ name: 'fsk', parameters: [] }];
    // A backend that answers the decoder list and refuses every other request.
    const reply = ({ cmd }) => (cmd === 'decoders.list'
        ? { success: true, data: { decoders, unavailable: [] } }
        : { success: false, error: 'refused' });
    const socket = {
        connected: true,
        on: vi.fn(),
        off: vi.fn(),
        emit: vi.fn((_event, request, done) => done(reply(request))),
        emitWithAck: vi.fn(async (_event, request) => reply(request)),
    };
    socket.timeout = () => socket;

    await initializeAppData(socket);
    expect(store.getState().decoderCatalog).toEqual({ decoders, unavailable: [], loaded: true });
    expect(store.getState().dashboard.initialDataLoading).toBe(false);

    decoders = [...decoders, { name: 'lora', parameters: [] }];
    await initializeAppData(socket);
    expect(store.getState().decoderCatalog.decoders).toEqual(decoders);
});
