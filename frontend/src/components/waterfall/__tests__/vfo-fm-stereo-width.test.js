import { configureStore } from '@reduxjs/toolkit';
import { expect, it } from 'vitest';

import '../../../i18n/config.js';
import vfoReducer, { setVFOProperty } from '../vfo-marker/vfo-slice.jsx';

// The real VFO slice, as the page has it.
function widthAfterChoosing(mode) {
    const store = configureStore({ reducer: { vfo: vfoReducer } });
    store.dispatch(setVFOProperty({ vfoNumber: 1, updates: { mode } }));
    return store.getState().vfo.vfoMarkers[1].bandwidth;
}

// A broadcast station fills its 200 kHz channel. A filter 150 kHz wide cuts into it, and that
// is heard as hiss under the programme.
it('gives FM stereo the whole 200 kHz of a broadcast channel', () => {
    expect(widthAfterChoosing('FM_STEREO')).toBe(200000);
});

it('leaves the width that FM starts with as it was', () => {
    expect(widthAfterChoosing('FM')).toBe(10000);
});
