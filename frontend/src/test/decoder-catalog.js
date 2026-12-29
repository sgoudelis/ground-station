// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import decoders from '../../../backend/tests/fixtures/decodercatalog.json';
import { fetchDecoderCatalog } from '../components/waterfall/decoder-catalog-slice.js';
import { setDecoderCatalog } from '../components/waterfall/decoder-parameters.js';

const parameter = (key, kind, details) => ({
    key: `beacon_${key}`, kind, default: null, options: [], suggestions: [], above: null,
    minimum: null, maximum: null, optional: false, longest: null, shown_when: null,
    label: '', help_text: '', value_labels: [], ...details,
});

/** A decoder the app knows nothing about, with each kind of parameter. */
export const beacon = {
    name: 'beacon', label: 'Beacon', description: 'A made-up decoder',
    default_bandwidth: 12500, needs_raw_iq: true,
    parameters: [
        parameter('mode', 'str', {
            label: 'Mode', options: ['slow', 'fast'], default: 'slow',
            value_labels: [{ value: 'fast', label: 'Fast mode', help_text: 'Twice the rate' }],
        }),
        parameter('window', 'int', {
            label: 'Window', help_text: 'Only in fast mode', default: 4, minimum: 1, maximum: 9,
            shown_when: { key: 'beacon_mode', value: 'fast' },
        }),
        parameter('rate', 'int', { label: 'Rate', suggestions: [300, 1200], default: 1200, above: 0 }),
        parameter('slots', 'int', { label: 'Slots', suggestions: [2, 3], optional: true }),
        parameter('shift', 'float', { label: 'Shift', default: 0.5, above: 0, maximum: 10 }),
        parameter('gain', 'float', { label: 'Gain', optional: true }),
        parameter('call', 'str', { label: 'Call Sign', default: 'N0CALL' }),
        parameter('words', 'list', { label: 'Words', default: [18], minimum: 0, maximum: 255, longest: 2 }),
        parameter('invert', 'bool', { label: 'Invert', help_text: 'Swap the tones', default: false }),
        parameter('squelch', 'bool', { label: 'Squelch', optional: true }),
        parameter('depth', 'int', { default: 3, shown_when: { key: 'beacon_invert', value: false } }),
    ],
};

/** The store's `decoderCatalog` before the backend has answered. */
export const missingCatalog = { decoders: [], unavailable: [], loaded: false };

/** The store's `decoderCatalog` after the backend has sent what its decoders declare. */
export const loadedCatalog = { decoders: [...decoders, beacon], unavailable: [], loaded: true };

/** Give the settings forms those declarations, as the app's store does when they arrive. */
export const declareDecoders = () => setDecoderCatalog(loadedCatalog.decoders);

/** Let the declarations arrive while a form is open. */
export const sendDeclarations = (store) => {
    declareDecoders();
    store.dispatch(fetchDecoderCatalog.pending('test', {}));
    store.dispatch(fetchDecoderCatalog.fulfilled(loadedCatalog, 'test', {}));
};
