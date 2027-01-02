import { configureStore } from '@reduxjs/toolkit';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import waterfallReducer from '../waterfall-slice.jsx';
import backendSyncMiddleware, { setSocketForMiddleware } from '../vfo-marker/vfo-middleware.jsx';
import vfoReducer, { setVFOProperty, setVfoActive } from '../vfo-marker/vfo-slice.jsx';

let sent;
let store;

beforeEach(() => {
    vi.useFakeTimers();
    sent = [];
    setSocketForMiddleware({ connected: true, emit: (_event, request, callback) => {
        // What the backend receives: JSON leaves out undefined values.
        sent.push(JSON.parse(JSON.stringify(request.data)));
        callback({ success: true, data: {} });
    } });
    store = configureStore({
        reducer: { waterfall: waterfallReducer, vfo: vfoReducer },
        middleware: (getDefaultMiddleware) => getDefaultMiddleware().concat(backendSyncMiddleware),
        preloadedState: { waterfall: {
            ...waterfallReducer(undefined, { type: '@@INIT' }),
            isStreaming: true, centerFrequency: 436_000_000, sampleRate: 2_048_000,
        } },
    });
});

afterEach(() => {
    setSocketForMiddleware(null);
    vi.useRealTimers();
});

const change = async (updates) => {
    store.dispatch(setVFOProperty({ vfoNumber: 1, updates }));
    await vi.runAllTimersAsync();
    return sent.at(-1);
};

it('sends no LoRa overrides until the user turns them on', async () => {
    const picked = await change({ frequency: 436_100_000, decoder: 'lora', mode: 'none' });
    expect(picked.decoder).toBe('lora');
    store.dispatch(setVfoActive(1));
    expect(sent.at(-1).active).toBe(true);

    for (const request of sent) {
        expect(request).not.toHaveProperty('parameters');
        expect(request).not.toHaveProperty('parametersEnabled');
    }
});

it('sends the overrides while they are on', async () => {
    await change({ frequency: 436_100_000, decoder: 'lora', mode: 'none' });
    const { parameters } = store.getState().vfo.vfoMarkers[1];

    const on = await change({
        parametersEnabled: true, parameters: { ...parameters, lora_sf: 10, lora_sync_word: [0x12], fsk_baudrate: 1200 },
    });
    expect(on.parametersEnabled).toBe(true);
    expect(on.parameters).toMatchObject({ lora_sf: 10, lora_sync_word: [0x12] });
    // The settings of another decoder stay here.
    expect(on.parameters).not.toHaveProperty('fsk_baudrate');

    // A later change sends them too.
    expect(await change({ volume: 30 })).toMatchObject({ volume: 30, parameters: { lora_sf: 10 } });

    const off = await change({ parametersEnabled: false });
    expect(off.parametersEnabled).toBe(false);
    expect(off).not.toHaveProperty('parameters');
});
