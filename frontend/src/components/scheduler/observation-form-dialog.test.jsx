import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { declareDecoders, loadedCatalog, missingCatalog, sendDeclarations } from '../../test/decoder-catalog.js';
import '../../i18n/config.js';
import schedulerReducer, { setDialogOpen } from './scheduler-slice.jsx';
import ObservationFormDialog from './observation-form-dialog.jsx';
import decoderCatalogReducer from '../waterfall/decoder-catalog-slice.js';
import { getDecoderDefaultParameters, setDecoderCatalog } from '../waterfall/decoder-parameters.js';

const socket = vi.hoisted(() => ({ emit: vi.fn() }));
vi.mock('../common/socket.jsx', () => ({ useSocket: () => ({ socket }) }));

const pass = {
    id: 'pass-1', event_start: '2026-11-06T12:00:00Z',
    event_end: '2026-11-06T12:10:00Z', peak_altitude: 45,
};
const satellite = { norad_id: 25544, name: 'ISS' };
const sdr = {
    id: 'sdr-1', name: 'Receiver', gain: 0, antenna_port: 'RX', sample_rate: 2000000,
    center_frequency: 145000000, auto_center_frequency: false,
};

function renderForm({ editing = false, passSelected = true, availablePasses = [pass], overrides = {}, catalog = loadedCatalog, answers = {} } = {}) {
    const observation = {
        ...(editing ? { id: 'obs-1' } : {}), name: 'My observation', enabled: true,
        status: 'scheduled', satellite, pass: passSelected ? pass : null,
        sessions: [{ sdr, tasks: [] }], rotator: { id: null }, rig: { id: null },
        ...overrides,
    };
    const pendingSaves = [];
    socket.emit.mockImplementation((_event, request, acknowledge) => {
        if (['create-scheduled-observation', 'update-scheduled-observation'].includes(request.cmd)) {
            pendingSaves.push({ request, acknowledge });
            return;
        }
        const responses = {
            'get-sdr-parameters': { gain_values: [0], antennas: { rx: ['RX'] } },
            'get-libretranslate-capabilities': { configured: false, languages: [] },
            'get-satellites': [satellite], 'get-transmitters': [],
            'fetch-next-passes': availablePasses, ...answers,
        };
        acknowledge({ success: true, data: responses[request.cmd] ?? [] });
    });
    const hardwareState = { sdrs: [sdr], rotators: [], rigs: [], instances: [] };
    const store = configureStore({
        reducer: {
            scheduler: schedulerReducer, sdrs: () => hardwareState,
            rotators: () => hardwareState, rigs: () => hardwareState,
            trackerInstances: () => hardwareState,
            decoderCatalog: decoderCatalogReducer,
        },
        preloadedState: { decoderCatalog: catalog, scheduler: {
            ...schedulerReducer(undefined, { type: '@@INIT' }), dialogOpen: true,
            selectedObservation: observation, observations: editing ? [observation] : [],
        } },
    });
    render(<Provider store={store}><ObservationFormDialog /></Provider>);
    return { store, pendingSaves, save: screen.getByRole('button', { name: editing ? 'Update' : 'Create' }) };
}

describe('observation form validation and save errors', () => {
    beforeEach(() => {
        declareDecoders();
        socket.emit.mockReset();
        vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-11-06T11:00:00Z'));
    });
    afterEach(() => vi.restoreAllMocks());

    it('blocks saving without a pass, explains why, and allows saving after selecting one', async () => {
        const { save, pendingSaves } = renderForm({ passSelected: false });
        const label = await screen.findByText('Select Pass', { selector: 'label' });
        expect(save).toBeDisabled();
        expect(within(label.parentElement).getByRole('combobox')).toHaveAttribute('aria-invalid', 'true');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        fireEvent.click(save);
        expect(pendingSaves).toHaveLength(0);

        fireEvent.mouseDown(within(label.parentElement).getByRole('combobox'));
        fireEvent.click(screen.getByRole('option'));
        await waitFor(() => expect(save).toBeEnabled());
        expect(within(label.parentElement).getByRole('combobox')).not.toHaveAttribute('aria-invalid', 'true');
        await act(async () => fireEvent.click(save));
        expect(pendingSaves).toHaveLength(1);
        expect(pendingSaves[0].request.data.pass).toMatchObject({
            event_start: pass.event_start, event_end: pass.event_end,
        });
    });

    const decoderTask = (decoder_type, parameters) => ({ sessions: [{ sdr, tasks: [{
        id: 'decoder-task', type: 'decoder', config: { decoder_type, transmitter_id: '', parameters },
    }] }] });
    const saveTask = async ({ save, pendingSaves }) => {
        await waitFor(() => expect(save).toBeEnabled());
        fireEvent.click(save);
        await waitFor(() => expect(pendingSaves).toHaveLength(1));
        return pendingSaves[0].request.data.sessions[0].tasks[0].config.parameters;
    };
    const choose = (label, option) => {
        const control = screen.getByText(label, { selector: 'label' }).parentElement;
        fireEvent.mouseDown(within(control).getByRole('combobox'));
        fireEvent.click(screen.getByRole('option', { name: option }));
    };

    it('gives a decoder the app does not know a form with each kind of parameter', async () => {
        const form = renderForm({ editing: true, overrides: decoderTask('beacon', { beacon_rate: 777, beacon_slots: 3 }) });
        fireEvent.click(await screen.findByRole('button', { name: /BEACON/ }));

        fireEvent.change(await screen.findByRole('textbox', { name: 'Words' }), { target: { value: '1, 2' } });
        expect(screen.queryByRole('spinbutton', { name: 'Window' })).not.toBeInTheDocument();
        choose('Mode', 'Fast mode');
        fireEvent.change(screen.getByRole('spinbutton', { name: 'Window' }), { target: { value: '7' } });
        fireEvent.click(screen.getByRole('checkbox', { name: /^Invert/ }));
        choose('Slots', 'Auto');
        // A saved value that is not offered is shown and kept.
        expect(screen.getByText('777')).toBeVisible();

        expect(await saveTask(form)).toEqual({
            beacon_rate: 777, beacon_slots: null, beacon_words: [1, 2], beacon_mode: 'fast', beacon_window: 7, beacon_invert: true,
        });
    });

    it('takes over a suggested configuration for a decoder the app does not know', async () => {
        const overrides = decoderTask('beacon', { beacon_rate: 1200, beacon_call: 'W1AW' });
        overrides.sessions[0].tasks[0].config.transmitter_id = 'tx-1';
        const form = renderForm({ editing: true, overrides, answers: {
            'get-transmitters': [{ id: 'tx-1', description: 'Telemetry', downlink_low: 145000000, alive: true }],
            'get-decoder-config': { rate: 300, parameters: { beacon_rate: 300, beacon_invert: true } },
        } });
        fireEvent.click(await screen.findByRole('button', { name: /BEACON/ }));

        fireEvent.click(await screen.findByRole('button', { name: 'Apply' }));

        expect(await saveTask(form)).toEqual({ beacon_rate: 300, beacon_call: 'W1AW', beacon_invert: true });
    });

    it('keeps the saved settings while the declarations have not arrived', async () => {
        setDecoderCatalog([]);
        const form = renderForm({
            editing: true, overrides: decoderTask('lora', { lora_sf: 9 }), catalog: missingCatalog,
        });
        fireEvent.click(await screen.findByRole('button', { name: /LoRa/ }));

        expect(await screen.findByText(/The decoder settings have not arrived from the server yet/)).toBeVisible();
        expect(await saveTask(form)).toEqual({ lora_sf: 9 });
    });

    it('shows the settings when the declarations arrive in an open form', async () => {
        setDecoderCatalog([]);
        const { store } = renderForm({ editing: true, overrides: decoderTask('beacon', { beacon_words: [1, 2] }), catalog: missingCatalog });
        fireEvent.click(await screen.findByRole('button', { name: /BEACON/ }));
        await screen.findByText(/The decoder settings have not arrived/);

        await act(async () => sendDeclarations(store));
        expect(screen.getByRole('textbox', { name: 'Words' })).toHaveValue('1, 2');
        expect(screen.queryByText(/The decoder settings have not arrived/)).not.toBeInTheDocument();
    });

    it('shows no settings for a task saved with the removed Geoscan image decoder and can change it', async () => {
        const task = {
            id: 'geoscan-task', type: 'decoder',
            config: {
                decoder_type: 'geoscanimage', transmitter_id: '', bandwidth: 20000,
                parameters: { geoscanimage_baudrate: 9600, geoscanimage_deviation: 5000 },
            },
        };
        const { save, pendingSaves } = renderForm({ editing: true, overrides: { sessions: [{ sdr, tasks: [task] }] } });
        const summary = await screen.findByRole('button', { name: /GEOSCANIMAGE/ });
        expect(summary).toHaveTextContent('No transmitter');
        expect(summary).not.toHaveTextContent('baud');

        fireEvent.click(summary);
        const label = await screen.findByText('Decoder Type', { selector: 'label' });
        expect(screen.queryByText('Sync Word Errors')).not.toBeInTheDocument();
        fireEvent.mouseDown(within(label.parentElement).getByRole('combobox'));
        fireEvent.click(screen.getByRole('option', { name: 'FSK' }));
        await waitFor(() => expect(save).toBeEnabled());
        fireEvent.click(save);
        await waitFor(() => expect(pendingSaves).toHaveLength(1));

        const { config } = pendingSaves[0].request.data.sessions[0].tasks[0];
        expect(config.decoder_type).toBe('fsk');
        expect(config.bandwidth).toBeUndefined();
        expect(config.parameters).toEqual(getDecoderDefaultParameters('fsk'));
    });

    it('reports an empty pass list and keeps saving blocked', async () => {
        const { save, pendingSaves } = renderForm({ passSelected: false, availablePasses: [] });
        await screen.findByText('No passes found in the next 24 hours');
        expect(save).toBeDisabled();
        expect(screen.queryByText('Fetching satellite passes...')).not.toBeInTheDocument();
        expect(pendingSaves).toHaveLength(0);
    });

    it('highlights missing required inputs without a validation summary', async () => {
        const { save } = renderForm({
            overrides: { name: '  ', sessions: [{ sdr: { ...sdr, gain: null, antenna_port: '', sample_rate: 0 }, tasks: [] }] },
        });
        await waitFor(() => expect(screen.getByRole('textbox', { name: /Observation Name/ })).toHaveAttribute('aria-invalid', 'true'));
        for (const name of ['Sample Rate', 'Gain', 'Antenna Port']) {
            const label = screen.getByText(name, { selector: 'label' });
            expect(within(label.parentElement).getByRole('combobox')).toHaveAttribute('aria-invalid', 'true');
        }
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(save).toBeDisabled();
    });

    it.each([false, true])('shows server failures, preserves inputs, and supports retry (editing=%s)', async (editing) => {
        const { store, save, pendingSaves } = renderForm({ editing });
        await waitFor(() => expect(save).toBeEnabled());
        await act(async () => fireEvent.click(save));
        expect(store.getState().scheduler.isSavingObservation).toBe(true);
        await act(async () => pendingSaves[0].acknowledge({ success: false, error: 'Receiver unavailable' }));

        expect(screen.getByRole('alert')).toHaveTextContent('Unable to save observation');
        expect(screen.getByRole('alert')).toHaveTextContent('Receiver unavailable');
        expect(store.getState().scheduler.dialogOpen).toBe(true);
        expect(screen.getByDisplayValue('My observation')).toBeInTheDocument();
        expect(save).toBeEnabled();

        await act(async () => fireEvent.click(save));
        expect(screen.queryByText('Receiver unavailable')).not.toBeInTheDocument();
        await act(async () => pendingSaves[1].acknowledge({
            success: true, data: { ...pendingSaves[1].request.data, id: 'obs-1' },
        }));
        expect(store.getState().scheduler.dialogOpen).toBe(false);
        expect(store.getState().scheduler.observationError).toBeNull();
    });

    it('clears previous save errors when the form is reopened', async () => {
        const { store, save, pendingSaves } = renderForm();
        await waitFor(() => expect(save).toBeEnabled());
        await act(async () => fireEvent.click(save));
        await act(async () => pendingSaves[0].acknowledge({ success: false, error: 'Save failed' }));
        expect(screen.getByRole('alert')).toHaveTextContent('Save failed');

        await act(async () => store.dispatch(setDialogOpen(false)));
        await act(async () => store.dispatch(setDialogOpen(true)));
        expect(store.getState().scheduler.observationError).toBeNull();
        expect(screen.queryByText('Save failed')).not.toBeInTheDocument();
    });
});
