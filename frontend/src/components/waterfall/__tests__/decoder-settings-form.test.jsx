import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '../../../i18n/config.js';
import { store as appStore } from '../../common/store.jsx';
import { declareDecoders, loadedCatalog, missingCatalog } from '../../../test/decoder-catalog.js';
import { fetchDecoderCatalog } from '../decoder-catalog-slice.js';
import DecoderParamsDialog from '../decoder-params-dialog.jsx';
import { setDecoderCatalog } from '../decoder-parameters.js';
import DecoderSettingsNotice from '../decoder-settings-notice.jsx';

vi.mock('../../common/socket.jsx', () => ({ useSocket: () => ({ socket: null }) }));

const NOT_LOADED = 'The decoder settings have not arrived from the server yet. Saved settings are kept.';

beforeEach(declareDecoders);
afterEach(async () => {
    cleanup();
    await act(async () => { await i18n.changeLanguage('en'); });
});

function renderDialog(vfo, { catalog = loadedCatalog, store } = {}) {
    const onVFOPropertyChange = vi.fn();
    const state = { targetSatTrack: { satelliteData: { details: null }, trackerViews: {} }, decoderCatalog: catalog };
    render(
        <Provider store={store ?? configureStore({ reducer: () => state })}>
            <DecoderParamsDialog open onClose={vi.fn()} vfoIndex={1} vfoActive={{ 1: true }}
                vfoMarkers={{ 1: { parametersEnabled: true, parameters: {}, ...vfo } }}
                onVFOPropertyChange={onVFOPropertyChange} />
        </Provider>
    );
    return {
        apply: () => {
            fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
            return onVFOPropertyChange.mock.lastCall[1].parameters;
        },
    };
}
const select = (name) => screen.getByRole('combobox', { name });
const choose = (name, option) => {
    fireEvent.mouseDown(select(name));
    fireEvent.click(screen.getByRole('option', { name: option }));
};
const enter = (role, name, value) => fireEvent.change(screen.getByRole(role, { name }), { target: { value } });

describe('a form built from the declarations', () => {
    it('works for a decoder the app does not know, with each kind of parameter', () => {
        const { apply } = renderDialog({ decoder: 'beacon' });

        expect(select('Mode')).toHaveTextContent('slow');
        expect(select('Rate')).toHaveTextContent('1200');
        expect(select('Slots')).toHaveTextContent('Auto');
        expect(select('Squelch')).toHaveTextContent('Auto');
        expect(screen.getByRole('spinbutton', { name: 'beacon_depth' })).toHaveValue(3);
        expect(screen.getByText('Swap the tones')).toBeVisible();
        expect(screen.queryByRole('spinbutton', { name: 'Window' })).not.toBeInTheDocument();

        choose('Mode', 'Fast mode');
        enter('spinbutton', 'Window', '7');
        choose('Rate', '300');
        choose('Slots', '3');
        enter('spinbutton', 'Shift', '2.5');
        enter('spinbutton', 'Gain', '-1.5');
        enter('textbox', 'Call Sign', 'W1AW');
        enter('textbox', 'Words', '1, 2');
        fireEvent.click(screen.getByRole('switch', { name: 'Invert' }));
        choose('Squelch', 'Off');

        expect(apply()).toEqual({
            beacon_mode: 'fast', beacon_window: 7, beacon_rate: 300, beacon_slots: 3, beacon_shift: 2.5,
            beacon_gain: -1.5, beacon_call: 'W1AW', beacon_words: [1, 2], beacon_invert: true, beacon_squelch: false,
        });
    });

    it('lets an optional value go back to the decoder', () => {
        const { apply } = renderDialog({ decoder: 'beacon', parameters: { beacon_slots: 3, beacon_squelch: true, beacon_gain: 2 } });

        expect(select('Squelch')).toHaveTextContent('On');
        choose('Slots', 'Auto');
        choose('Squelch', 'Auto');
        enter('spinbutton', 'Gain', '');
        expect(apply()).toEqual({ beacon_slots: null, beacon_squelch: null, beacon_gain: null });
    });

    it('does not apply a value outside the declared limits', () => {
        renderDialog({ decoder: 'beacon' });
        enter('textbox', 'Words', '1, 2, 3');
        expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
    });

    it('shows a saved value that is not offered and keeps it', () => {
        const { apply } = renderDialog({ decoder: 'fsk', parameters: { fsk_baudrate: 1234, fsk_deviation: 563.5, fsk_framing: 'ax25' } });

        expect(select('Baud Rate')).toHaveTextContent('1234');
        expect(select('Frequency Deviation')).toHaveTextContent('563.5');
        choose('Framing Protocol', 'GEOSCAN');
        expect(apply()).toEqual({ fsk_baudrate: 1234, fsk_deviation: 563.5, fsk_framing: 'geoscan' });
    });

    it('shows the translation of a text, and the English text when there is none', async () => {
        await act(async () => { await i18n.changeLanguage('de'); });
        renderDialog({ decoder: 'beacon' });
        expect(select('Slots')).toHaveTextContent('Automatisch');
        cleanup();
        renderDialog({ decoder: 'fsk' });
        expect(select(i18n.getFixedT('de', 'common')('decoder_parameters.baud_rate'))).toHaveTextContent('9600 baud');
    });
});

describe('a form without declarations', () => {
    it.each(['lora', 'beacon'])('says that the settings of %s have not arrived and changes none', (decoder) => {
        setDecoderCatalog([]);
        const parameters = { [`${decoder}_sf`]: 9 };
        renderDialog({ decoder, parameters }, { catalog: missingCatalog });

        expect(screen.getByRole('alert')).toHaveTextContent(NOT_LOADED);
        // A profile would be filled up with defaults that are not known yet.
        expect(screen.queryAllByRole('combobox')).toHaveLength(0);
        expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
    });

    it('says nothing where no decoder is chosen', () => {
        const state = { decoderCatalog: missingCatalog };
        render(<Provider store={configureStore({ reducer: () => state })}><DecoderSettingsNotice decoder="none" /></Provider>);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('says why a decoder is not available', () => {
        const unavailable = [{ name: 'wspr', reason: 'ImportError: no wspr' }];
        renderDialog({ decoder: 'wspr' }, { catalog: { ...loadedCatalog, unavailable } });
        expect(screen.getByRole('alert')).toHaveTextContent(/not available on the server.*Reason: ImportError: no wspr$/);
    });

    it('says nothing about a decoder that has no settings', () => {
        renderDialog({ decoder: 'geoscanimage' });
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('appears in an open dialog when the declarations arrive', async () => {
        setDecoderCatalog([]);
        const { apply } = renderDialog({ decoder: 'beacon', parameters: { beacon_rate: 300 } }, { store: appStore });
        expect(screen.getByRole('alert')).toHaveTextContent(NOT_LOADED);

        const { decoders, unavailable } = loadedCatalog;
        const socket = { emitWithAck: async () => ({ success: true, data: { decoders, unavailable } }) };
        await act(async () => { await appStore.dispatch(fetchDecoderCatalog({ socket })); });

        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(select('Rate')).toHaveTextContent('300');
        choose('Mode', 'Fast mode');
        expect(apply()).toEqual({ beacon_rate: 300, beacon_mode: 'fast' });

        // A later request that fails leaves the form as it is.
        await act(async () => { await appStore.dispatch(fetchDecoderCatalog({ socket: { emitWithAck: async () => ({ success: false }) } })); });
        expect(select('Rate')).toHaveTextContent('300');
    });
});

it('does not apply a broken entry after its controller hides the field', () => {
    const { apply } = renderDialog({ decoder: 'beacon', parameters: { beacon_window: 7 } });
    choose('Mode', 'Fast mode');
    enter('spinbutton', 'Window', '99');
    expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
    choose('Mode', 'slow');
    expect(apply()).toEqual({ beacon_window: 7, beacon_mode: 'slow' });
});
