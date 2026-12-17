import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import '../../i18n/config.js';
import SdrParameterFields from './sdr-parameter-fields.jsx';

const locales = import.meta.glob('../../i18n/locales/*/waterfall.json', { eager: true, import: 'default' });

const parameters = {
    gain_values: [0, 1, 8], sample_rate_values: [912000],
    capabilities: { gain_elements: { rx: ['hf_att'] }, gain_ranges: { rx: { hf_att: { min: 0, max: 8, step: 1 } } } },
};

const optionsOf = (label) => {
    fireEvent.mouseDown(screen.getByRole('combobox', { name: label }));
    const options = within(screen.getByRole('listbox')).getAllByRole('option').map((option) => option.textContent);
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' });
    return options;
};

it.each([
    ['without a caller label', {}],
    // The scheduler passes its own label for the overall control.
    ['with a caller label', { gain: 'Gain' }],
])('labels the Airspy HF+ control as attenuation in dB %s', (_case, labels) => {
    render(<SdrParameterFields
        device={{ id: 'hf', type: 'airspyhf' }} parameters={parameters} labels={labels}
        value={{ gain: 8, sample_rate: 912000, sdr_settings: {} }}
    />);

    expect(optionsOf('Attenuation (dB)').slice(1)).toEqual(['0 dB att.', '6 dB att.', '48 dB att.']);
    expect(optionsOf('Attenuation hf_att').slice(1)).toEqual(
        ['0 dB att.', '6 dB att.', '12 dB att.', '18 dB att.', '24 dB att.', '30 dB att.', '36 dB att.',
            '42 dB att.', '48 dB att.'],
    );
    expect(screen.queryByRole('combobox', { name: /^Gain/ })).not.toBeInTheDocument();
});

it('keeps gain labels for other receivers', () => {
    render(<SdrParameterFields
        device={{ id: 'rtl', type: 'rtlsdrusbv3' }} parameters={parameters}
        value={{ gain: 8, sample_rate: 912000, sdr_settings: {} }}
    />);

    expect(optionsOf('Gain (dB)').slice(1)).toEqual(['0 dB', '1 dB', '8 dB']);
    expect(optionsOf('Gain hf_att')).toContain('8 dB');
});

it.each([
    ['en', 'Gain hf_att', 'Attenuation hf_att'],
    ['de', 'Verstärkung hf_att', 'Dämpfung hf_att'],
    ['el', 'Ενίσχυση hf_att', 'Εξασθένιση hf_att'],
    ['es', 'Ganancia hf_att', 'Atenuación hf_att'],
    ['fr', 'Gain hf_att', 'Atténuation hf_att'],
    ['nl', 'Versterking hf_att', 'Demping hf_att'],
    ['it', 'Guadagno hf_att', 'Attenuazione hf_att'],
    ['zh', '增益 hf_att', '衰减 hf_att'],
])('translates gain and attenuation stage labels in %s', async (language, gainLabel, attenuationLabel) => {
    // Keep the global English test instance untouched while exercising real locale resources.
    const translated = createInstance();
    await translated.init({
        lng: language, fallbackLng: false, defaultNS: 'waterfall',
        resources: { [language]: { waterfall: locales[`../../i18n/locales/${language}/waterfall.json`] } },
    });
    render(<I18nextProvider i18n={translated}>
        <SdrParameterFields device={{ type: 'airspyhf' }} parameters={parameters}
            value={{ gain: 8, sample_rate: 912000, sdr_settings: {} }} />
        <SdrParameterFields device={{ type: 'rtlsdrusbv3' }} parameters={parameters}
            value={{ gain: 8, sample_rate: 912000, sdr_settings: {} }} />
    </I18nextProvider>);

    expect(screen.getByRole('combobox', { name: attenuationLabel })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: gainLabel })).toBeInTheDocument();
});
