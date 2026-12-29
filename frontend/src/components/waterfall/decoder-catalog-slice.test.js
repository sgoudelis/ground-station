// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import { configureStore } from '@reduxjs/toolkit';
import { expect, test, vi } from 'vitest';
import reducer, { fetchDecoderCatalog } from './decoder-catalog-slice.js';

const catalog = {
    decoders: [{ name: 'fsk', parameters: [{ key: 'fsk_baudrate', kind: 'int', default: 9600, options: [], suggestions: [], value_labels: [] }] }],
    unavailable: [{ name: 'lora', reason: 'ImportError: no lora' }],
};

const setup = () => {
    const socket = { emitWithAck: vi.fn() };
    const store = configureStore({ reducer: { decoderCatalog: reducer } });
    const fetch = (reply) => {
        socket.emitWithAck.mockResolvedValueOnce(reply);
        return store.dispatch(fetchDecoderCatalog({ socket }));
    };
    return { socket, fetch, state: () => store.getState().decoderCatalog };
};

test('keeps the list the backend sends', async () => {
    const { socket, fetch, state } = setup();
    expect(state()).toEqual({ decoders: [], unavailable: [], loaded: false });

    await fetch({ success: true, data: catalog });

    expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', { cmd: 'decoders.list', data: null });
    expect(state()).toEqual({ ...catalog, loaded: true });
});

test('replaces the list when the backend sends another one', async () => {
    const { fetch, state } = setup();
    await fetch({ success: true, data: catalog });

    await fetch({ success: true, data: { decoders: [], unavailable: [] } });

    expect(state()).toEqual({ decoders: [], unavailable: [], loaded: true });
});

test.each([
    [{ success: false, error: 'Unknown command: decoders.list' }, 'Unknown command: decoders.list'],
    [undefined, undefined],
])('keeps the last list when the request fails', async (reply, reason) => {
    const { fetch, state } = setup();
    await fetch({ success: true, data: catalog });

    const result = await fetch(reply);

    expect(result.type).toBe('decoderCatalog/fetch/rejected');
    expect(result.payload).toBe(reason);
    expect(state()).toEqual({ ...catalog, loaded: true });
});

test('a delayed reply from an earlier connection cannot replace the new catalog', async () => {
    const { fetch, state } = setup();
    let finish;
    const earlier = fetch(new Promise((resolve) => { finish = resolve; }));
    await fetch({ success: true, data: catalog });
    finish({ success: true, data: { decoders: [], unavailable: [] } });
    await earlier;
    expect(state()).toEqual({ ...catalog, loaded: true });
});

test.each([
    { decoders: null },
    { decoders: [{ name: 'fsk', parameters: [{}] }], unavailable: [] },
    { decoders: [], unavailable: [null] },
])('an incomplete response leaves the last usable catalog intact', async (data) => {
    const { fetch, state } = setup();
    await fetch({ success: true, data: catalog });
    const result = await fetch({ success: true, data });
    expect(result.type).toBe('decoderCatalog/fetch/rejected');
    expect(state()).toEqual({ ...catalog, loaded: true });
});
