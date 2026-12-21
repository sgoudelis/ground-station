import { configureStore } from '@reduxjs/toolkit';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import waterfallReducer from '../waterfall-slice.jsx';
import backendSyncMiddleware, { setSocketForMiddleware } from '../vfo-marker/vfo-middleware.jsx';
import vfoReducer, { setVFOProperty, setVfoActive } from '../vfo-marker/vfo-slice.jsx';

const LORA_SETTINGS = ['sf', 'bw', 'cr', 'sync_word', 'preamble_len', 'ldro_mode',
    'implicit_header', 'payload_length', 'has_crc', 'invert_iq'];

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
        expect(LORA_SETTINGS.filter((key) => key in request)).toEqual([]);
        expect(request).not.toHaveProperty('parametersEnabled');
    }
});

it('sends the overrides while they are on', async () => {
    await change({ frequency: 436_100_000, decoder: 'lora', mode: 'none' });
    const { parameters } = store.getState().vfo.vfoMarkers[1];

    const on = await change({ parametersEnabled: true, parameters: { ...parameters, lora_sf: 10 } });
    expect(on).toMatchObject({ parametersEnabled: true, sf: 10, bw: 125000, sync_word: [0x12] });

    // A later change sends them too.
    expect(await change({ volume: 30 })).toMatchObject({ volume: 30, sf: 10 });

    const off = await change({ parametersEnabled: false });
    expect(off.parametersEnabled).toBe(false);
    expect(LORA_SETTINGS.filter((key) => key in off)).toEqual([]);
});

it('keeps the bandwidth that comes with a decoder, in the store and in later updates', async () => {
    // A locked 19200 baud transmitter needs three times its rate.
    const picked = await change({ frequency: 436_100_000, decoder: 'gmsk', mode: 'none', bandwidth: 57_600 });
    expect(picked).toMatchObject({ decoder: 'gmsk', bandwidth: 57_600 });
    expect(store.getState().vfo.vfoMarkers[1].bandwidth).toBe(57_600);

    // Doppler tracking moves the frequency and sends the whole VFO with it.
    expect(await change({ frequency: 436_099_000 })).toMatchObject({ frequency: 436_099_000, bandwidth: 57_600 });
});

it('starts with the default bandwidth when none comes with the decoder or the mode', async () => {
    await change({ frequency: 436_100_000, decoder: 'gmsk', mode: 'none', bandwidth: 57_600 });

    await change({ decoder: 'sstv' });
    expect(store.getState().vfo.vfoMarkers[1].bandwidth).toBe(12_500);

    await change({ mode: 'USB', decoder: 'none' });
    expect(store.getState().vfo.vfoMarkers[1].bandwidth).toBe(3000);
});
