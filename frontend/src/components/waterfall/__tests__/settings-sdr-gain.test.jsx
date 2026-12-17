import React from 'react';
import {ThemeProvider} from '@mui/material/styles';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import {setupTheme} from '../../../theme.js';
import '../../../i18n/config.js';
import SdrAccordion from '../settings-sdr.jsx';

vi.mock('../background-stream-control.jsx', () => ({ default: () => null }));

function renderGains(gainRanges, onGainElementChange = vi.fn(), settings = {gains: {}}, gain = 30) {
    render(<ThemeProvider theme={setupTheme()}>
        <SdrAccordion expanded gettingSDRParameters={false} isStreaming={false}
            selectedSDRId="radio" sdrs={[{id: 'radio', name: 'RSPduo', type: 'soapysdrremote', driver: 'sdrplay'}]}
            gainValues={[30]} localGain={gain} sampleRateValues={[4000000]} localSampleRate={4000000}
            antennasList={{rx: ['Tuner 2 50 ohm']}} selectedAntenna="Tuner 2 50 ohm"
            sdrCapabilities={{radio: {gain_elements: {rx: Object.keys(gainRanges)}, gain_ranges: {rx: gainRanges}}}}
            sdrSettings={settings} onGainElementChange={onGainElementChange} />
    </ThemeProvider>);
}

it.each([0, null, undefined])('allows selecting the native RFGR state when the driver gain step is %s', (step) => {
    const changed = vi.fn();
    renderGains({IFGR: {min: 20, max: 59, step}, RFGR: {min: 0, max: 9, step}}, changed);
    fireEvent.mouseDown(screen.getByRole('combobox', {name: 'LNA attenuation state (RFGR)'}));
    fireEvent.click(screen.getByRole('option', {name: '4'}));
    expect(changed).toHaveBeenCalledWith('RFGR', 4);
    expect(screen.getByRole('combobox', {name: 'IF gain reduction (IFGR)'})).toBeInTheDocument();
});

it('preserves fractional increments supplied by the driver', () => {
    const changed = vi.fn();
    renderGains({LNA: {min: 0, max: 1, step: 0.5}}, changed);
    fireEvent.mouseDown(screen.getByRole('combobox', {name: 'Gain LNA'}));
    fireEvent.click(screen.getByRole('option', {name: '0.5 dB'}));
    expect(changed).toHaveBeenCalledWith('LNA', 0.5);
});

it('keeps an existing fractional stage gain visible when it falls between the advertised steps', () => {
    const changed = vi.fn();
    renderGains({LNA: {min: 0, max: 40, step: 1}}, changed, {gains: {LNA: 25.4}});
    const gain = screen.getByRole('combobox', {name: 'Gain LNA'});
    expect(gain).toHaveTextContent('25.4 dB');
    fireEvent.mouseDown(gain);
    expect(screen.getByRole('option', {name: '25.4 dB'})).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByRole('option', {name: '26 dB'}));
    expect(changed).toHaveBeenCalledWith('LNA', 26);
});

it('offers only the values a stage lists and keeps a saved value between them', () => {
    const changed = vi.fn();
    const values = Object.freeze([0, 9, 12]);
    renderGains({TIA: {min: 0, max: 12, step: null, values}}, changed, {gains: {TIA: 3}});
    const tia = screen.getByRole('combobox', {name: 'Gain TIA'});
    expect(tia).toHaveTextContent('3 dB');
    fireEvent.mouseDown(tia);
    const offered = screen.getAllByRole('option').map((option) => option.textContent);
    expect(offered.filter((label) => label.endsWith(' dB'))).toEqual(['0 dB', '9 dB', '12 dB', '3 dB']);
    fireEvent.click(screen.getByRole('option', {name: '9 dB'}));
    expect(changed).toHaveBeenCalledWith('TIA', 9);
});

it('names the overall SDRplay value a reduction and disables it once every stage is chosen', () => {
    const ranges = {IFGR: {min: 20, max: 59, step: 0}, RFGR: {min: 0, max: 9, step: 0}};
    const overall = () => screen.getByRole('combobox', {name: 'Overall gain reduction (dB)'});
    renderGains(ranges, vi.fn(), {gains: {IFGR: 40, RFGR: 0}});
    expect(overall()).toHaveAttribute('aria-disabled', 'true');
    expect(screen.queryByRole('combobox', {name: 'Gain (dB)'})).not.toBeInTheDocument();
    cleanup();
    renderGains(ranges, vi.fn(), {gains: {IFGR: 40, RFGR: null}});
    expect(overall()).not.toHaveAttribute('aria-disabled');
    cleanup();
    // A start without any overall gain is refused, so it has to stay selectable.
    renderGains(ranges, vi.fn(), {gains: {IFGR: 40, RFGR: 0}}, 'none');
    expect(overall()).not.toHaveAttribute('aria-disabled');
});
