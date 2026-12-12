import { waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { joinSdr, leaveSdr } from '../sdr-join.js';
import { selectEffectiveFftTargetRate, setFFTTargetRate, updateSDRConfig } from '../waterfall-slice.jsx';

it('restores the saved FFT rate even after viewing a stream with a different rate', async () => {
    const { store, persistor } = await import('../../common/store.jsx');
    try {
        await waitFor(() => expect(persistor.getState().bootstrapped).toBe(true));
        store.dispatch(setFFTTargetRate(11));
        const socket = {
            id: 'viewer',
            emit: (_event, request, callback) => callback({
                success: true,
                ...(request.cmd === 'sdr.join-sdr' && {
                    data: { config: { sdr_id: 'radio', fft_target_rate: 15 } },
                }),
            }),
        };

        await joinSdr(socket, store.dispatch, 'radio');
        expect(selectEffectiveFftTargetRate(store.getState())).toBe(15);
        store.dispatch(updateSDRConfig({ sdr_id: 'radio', fft_target_rate: 13 }));
        expect(selectEffectiveFftTargetRate(store.getState())).toBe(13);

        await persistor.flush();
        const persisted = JSON.parse(localStorage.getItem('persist:waterfall'));
        expect(JSON.parse(persisted.fftTargetRate)).toBe(11);
        expect(persisted).not.toHaveProperty('liveFftTargetRate');
        await leaveSdr(socket, store.dispatch, 'radio');
        expect(selectEffectiveFftTargetRate(store.getState())).toBe(11);

        store.dispatch(setFFTTargetRate(8));
        store.dispatch({
            type: 'persist/REHYDRATE',
            key: 'waterfall',
            payload: Object.fromEntries(
                Object.entries(persisted).map(([key, value]) => [key, JSON.parse(value)]),
            ),
        });
        expect(selectEffectiveFftTargetRate(store.getState())).toBe(11);
    } finally {
        persistor.pause();
    }
});
