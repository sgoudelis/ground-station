import React from 'react';
import {configureStore} from '@reduxjs/toolkit';
import {act, cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {Provider} from 'react-redux';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import {declareDecoders, sendDeclarations} from '../../test/decoder-catalog.js';
import decoderCatalogReducer from '../waterfall/decoder-catalog-slice.js';
import {setDecoderCatalog} from '../waterfall/decoder-parameters.js';
import i18n from '../../i18n/config.js';
import satellitesReducer from './satellite-slice.jsx';
import TransmitterModal from './transmitter-modal.jsx';

const socket = vi.hoisted(() => ({emit: vi.fn()}));
vi.mock('../common/socket.jsx', () => ({useSocket: () => ({socket})}));

beforeEach(() => {
    declareDecoders();
    socket.emit.mockReset();
    socket.emit.mockImplementation((_event, request, reply) => {
        reply({success: true, data: [request.data]});
    });
});

afterEach(async () => {
    cleanup();
    await act(async () => { await i18n.changeLanguage('en'); });
});

function renderTransmitter(profile = {sf: 10, bw: 203125, cr: 1, sync_word: [18]}) {
    const store = configureStore({reducer: {satellites: satellitesReducer, decoderCatalog: decoderCatalogReducer}});
    const transmitter = {
        id: 'profile-1', description: 'Test Satellite LoRa', source: 'tinygs',
        type: 'Transmitter', status: 'active', alive: true,
        downlinkLow: 436701300, mode: 'LoRa',
        _original: {lora_config: profile},
    };
    render(
        <Provider store={store}>
            <TransmitterModal open onClose={vi.fn()} transmitter={transmitter} satelliteId={44001}/>
        </Provider>
    );
    return store;
}

it('sends the selected TinyGS LoRa profile when editing a transmitter', async () => {
    renderTransmitter();
    expect(screen.getByText('203125 (current)')).toBeInTheDocument();
    expect(screen.getByRole('spinbutton', {name: 'Preamble Length'})).toHaveValue(null);
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));

    await waitFor(() => expect(socket.emit).toHaveBeenCalled());
    const request = socket.emit.mock.calls[0][1];
    expect(request.cmd).toBe('edit-transmitter');
    expect(request.data.lora_config).toEqual({sf: 10, bw: 203125, cr: 1, sync_word: [18]});
    expect(request.data.loraConfig).toBeUndefined();
});

it('validates numeric preambles and saves a custom integer', async () => {
    renderTransmitter({preamble_len: 15});
    const preamble = screen.getByRole('spinbutton', {name: 'Preamble Length'});
    const save = screen.getByRole('button', {name: 'Save Changes'});
    expect(preamble).toHaveValue(15);

    for (const value of ['4', '17.5', '65536']) {
        fireEvent.change(preamble, {target: {value}});
        expect(preamble).toHaveAttribute('aria-invalid', 'true');
        expect(save).toBeDisabled();
    }
    expect(socket.emit).not.toHaveBeenCalled();
    fireEvent.change(preamble, {target: {value: '17'}});
    expect(preamble).not.toHaveAttribute('aria-invalid', 'true');
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(socket.emit).toHaveBeenCalled());
    expect(socket.emit.mock.calls[0][1].data.lora_config).toEqual({preamble_len: 17});
});

it('allows clearing a profile preamble without storing zero or a decoder default', async () => {
    renderTransmitter({sf: 10, preamble_len: 17});
    const preamble = screen.getByRole('spinbutton', {name: 'Preamble Length'});
    fireEvent.change(preamble, {target: {value: ''}});
    expect(preamble).not.toHaveAttribute('aria-invalid', 'true');
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(socket.emit).toHaveBeenCalled());
    expect(socket.emit.mock.calls[0][1].data.lora_config).toEqual({sf: 10});
});

it('keeps the LoRa profile while the declarations have not arrived', async () => {
    setDecoderCatalog([]);
    renderTransmitter({sf: 10, preamble_len: 17});
    expect(screen.getByText(/The decoder settings have not arrived from the server yet/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(socket.emit).toHaveBeenCalled());
    expect(socket.emit.mock.calls[0][1].data.lora_config).toEqual({sf: 10, preamble_len: 17});
});

it('shows the settings of the LoRa profile when the declarations arrive', async () => {
    setDecoderCatalog([]);
    const store = renderTransmitter({preamble_len: 17});
    expect(screen.queryByRole('spinbutton', {name: 'Preamble Length'})).not.toBeInTheDocument();

    await act(async () => sendDeclarations(store));
    expect(screen.getByRole('spinbutton', {name: 'Preamble Length'})).toHaveValue(17);
    expect(screen.queryByText(/The decoder settings have not arrived/)).not.toBeInTheDocument();
});

it('saves an FSK transmitter with AX.25 framing without a scrambler', async () => {
    const store = configureStore({reducer: {satellites: satellitesReducer}});
    const transmitter = {
        id: 'fsk-1', description: '9k6 FSK downlink', source: 'manual',
        type: 'Transmitter', status: 'active', alive: true,
        downlinkLow: 436050000, mode: 'FSK', baud: 9600,
    };
    render(
        <Provider store={store}>
            <TransmitterModal open onClose={vi.fn()} transmitter={transmitter} satelliteId={56315}/>
        </Provider>
    );

    // The framing label is not tied to its select, so find the select through its form control.
    const framing = screen.getAllByText('FSK framing')[0].closest('.MuiFormControl-root');
    fireEvent.mouseDown(within(framing).getByRole('combobox'));
    fireEvent.click(screen.getByRole('option', {name: 'AX.25 (no scrambler)'}));
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));

    await waitFor(() => expect(socket.emit).toHaveBeenCalled());
    expect(socket.emit.mock.calls[0][1].data.framing).toBe('ax25_plain');
});

it('translates the plain AX.25 transmitter option in Greek', async () => {
    await i18n.changeLanguage('el');
    const store = configureStore({reducer: {satellites: satellitesReducer}});
    render(
        <Provider store={store}>
            <TransmitterModal open onClose={vi.fn()} satelliteId={56315} transmitter={{
                id: 'plain-greek', description: 'FSK', source: 'manual', type: 'Transmitter',
                status: 'active', alive: true, downlinkLow: 436050000, mode: 'FSK', baud: 9600,
            }}/>
        </Provider>
    );

    const label = i18n.getFixedT('el', 'satellites')('transmitter_modal.framing');
    const framing = screen.getAllByText(label)[0].closest('.MuiFormControl-root');
    fireEvent.mouseDown(within(framing).getByRole('combobox'));

    expect(screen.getByRole('option', {name: 'AX.25 (χωρίς scrambler)'})).toHaveAttribute(
        'data-value', 'ax25_plain'
    );
});
