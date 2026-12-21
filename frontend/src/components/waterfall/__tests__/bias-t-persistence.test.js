import { waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { setSdrBiasT } from '../waterfall-slice.jsx';

// What an earlier version of the page saved in the browser.
function savedBefore(settings) {
    localStorage.setItem('persist:waterfall', JSON.stringify(Object.fromEntries(
        Object.entries({ ...settings, _persist: { version: -1, rehydrated: true } })
            .map(([key, value]) => [key, JSON.stringify(value)]),
    )));
}

async function openPage() {
    vi.resetModules();
    const { store, persistor } = await import('../../common/store.jsx');
    await waitFor(() => expect(persistor.getState().bootstrapped).toBe(true));
    return {
        store,
        biasT: () => Object.fromEntries(Object.entries(store.getState().waterfall.sdrSettingsById)
            .map(([id, { draft }]) => [id, draft.biasT])),
        close: async () => {
            await persistor.flush();
            persistor.pause();
        },
    };
}

it('switches Bias-T off once for receivers whose driver may have reported it as on', async () => {
    savedBefore({ sdrSettingsById: {
        hackrf: { draft: { biasT: true, gains: { LNA: 24, AMP: null } }, applied: {} },
        rtlsdr: { draft: { biasT: true, gains: {} }, applied: {} },
        // The switch was moved before the parameters of this receiver were loaded.
        early: { draft: { biasT: true }, applied: {} },
    } });
    const updated = await openPage();
    expect(updated.biasT()).toEqual({ hackrf: false, rtlsdr: true, early: true });
    expect(updated.store.getState().waterfall.sdrSettingsById.hackrf.draft.gains).toEqual({ LNA: 24, AMP: null });

    updated.store.dispatch(setSdrBiasT({ sdrId: 'hackrf', value: true }));
    await updated.close();
    const reopened = await openPage();
    expect(reopened.biasT()).toEqual({ hackrf: true, rtlsdr: true, early: true });
    await reopened.close();
});

it('restores what was saved before receivers had their own settings', async () => {
    savedBefore({ gain: 33 });
    const page = await openPage();
    expect(page.store.getState().waterfall).toMatchObject({ gain: 33, sdrSettingsById: {} });
    await page.close();
});
