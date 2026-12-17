import { afterEach, describe, expect, it } from 'vitest';

import i18n from '../../../i18n/config.js';

import {
    DECODER_SUPPORT,
    areDecoderParametersValid,
    getDecoderDefaultParameters,
    getDecoderParameters,
    mapParametersToBackend,
} from '../decoder-parameters.js';
import { getDecoderConfig } from '../vfo-marker/vfo-config.js';

afterEach(async () => { await i18n.changeLanguage('en'); });

it('offers validated manual ADS-B parameters with explicit raw capture opt-in', () => {
    expect(DECODER_SUPPORT.adsb).toBe(true);
    expect(getDecoderDefaultParameters('adsb')).toEqual({adsb_save_interval: 5, adsb_capture_messages: false});
    expect(mapParametersToBackend('adsb', {adsb_save_interval: 0, adsb_capture_messages: true}))
        .toEqual({adsb_save_interval: 0, adsb_capture_messages: true});
    expect(getDecoderParameters('adsb').adsb_save_interval.label).toBe('Aircraft history interval (seconds)');
});

describe('Radiosonde decoder parameters', () => {
    it('offers Auto and all sonde families and maps settings to the backend', () => {
        expect(DECODER_SUPPORT.radiosonde).toBe(true);
        expect(getDecoderDefaultParameters('radiosonde')).toEqual({ radiosonde_type: 'auto', radiosonde_sample_rate: 48000, radiosonde_save_interval: 5 });
        expect(getDecoderParameters('radiosonde').radiosonde_type.options.map(option => option.value))
            .toEqual(['auto', 'rs41', 'dfm', 'm10m20']);
        expect(mapParametersToBackend('radiosonde', { radiosonde_type: 'dfm' }))
            .toEqual({ radiosonde_type: 'dfm', radiosonde_sample_rate: 48000, radiosonde_save_interval: 5 });
        expect(getDecoderParameters('radiosonde').radiosonde_sample_rate.options.map(option => option.value))
            .toEqual([48000, 96000]);
        expect(mapParametersToBackend('radiosonde', { radiosonde_sample_rate: 96000 }))
            .toEqual({ radiosonde_type: 'auto', radiosonde_sample_rate: 96000, radiosonde_save_interval: 5 });
        expect(mapParametersToBackend('radiosonde', { radiosonde_save_interval: 0 }).radiosonde_save_interval).toBe(0);
        expect(mapParametersToBackend('radiosonde', { radiosonde_save_interval: 10 }).radiosonde_save_interval).toBe(10);
    });
});

describe('Morse', () => {
    it('is not offered, because the decoder is gone', () => {
        expect(DECODER_SUPPORT).not.toHaveProperty('morse');
        expect(getDecoderConfig('morse')).toBe(getDecoderConfig('none'));
    });
});

describe('APT', () => {
    it('is not offered, because no decoder stands behind it', () => {
        expect(DECODER_SUPPORT).not.toHaveProperty('apt');
        expect(getDecoderConfig('apt')).toBe(getDecoderConfig('none'));
    });
});

describe('APRS decoder parameters', () => {
    it('offers APRS and keeps the legacy AFSK decoder disabled', () => {
        expect(DECODER_SUPPORT.aprs).toBe(true);
        expect(DECODER_SUPPORT.afsk).toBe(false);
        expect(Object.keys(getDecoderParameters('afsk'))).toHaveLength(0);
    });

    it('uses Bell 202 defaults and maps them to the raw-IQ backend decoder', () => {
        const defaults = getDecoderDefaultParameters('aprs');

        expect(defaults).toEqual({
            aprs_baudrate: 1200,
            aprs_af_carrier: 1700,
            aprs_deviation: 500,
        });
        expect(mapParametersToBackend('aprs', defaults)).toEqual({
            baudrate: 1200,
            af_carrier: 1700,
            deviation: 500,
            framing: 'aprs',
        });
    });
});

describe('Geoscan image', () => {
    it('is not offered and has no settings, because the decoder is gone', () => {
        expect(DECODER_SUPPORT).not.toHaveProperty('geoscanimage');
        expect(getDecoderConfig('geoscanimage')).toBe(getDecoderConfig('none'));
        expect(getDecoderParameters('geoscanimage')).toEqual({});
        expect(mapParametersToBackend('geoscanimage', { geoscanimage_baudrate: 9600 })).toEqual({});
    });
});

describe('SSTV decoder parameters', () => {
    it('offers only implemented modes and maps a forced mode to the backend', () => {
        const mode = getDecoderParameters('sstv').sstv_mode;

        expect(mode.options.map((option) => option.value)).toEqual([
            'auto',
            'robot36',
            'martin_m1',
            'martin_m2',
            'scottie_s1',
            'scottie_s2',
            'scottie_dx',
            'wraase_sc2_180',
        ]);
        expect(mapParametersToBackend('sstv', { sstv_mode: 'scottie_s2' })).toEqual({
            sstv_mode: 'scottie_s2',
        });
    });
});

describe('GNSS decoder parameters', () => {
    it('defaults to GPS L1 only and keeps other constellations selectable', () => {
        const defaults = getDecoderDefaultParameters('gnss');

        expect(defaults).toMatchObject({
            gnss_enable_gps: true,
            gnss_enable_galileo: false,
            gnss_enable_glonass: false,
            gnss_enable_beidou: false,
            gnss_enable_qzss: false,
        });
        expect(mapParametersToBackend('gnss', defaults)).toMatchObject(defaults);
    });
});

describe('LoRa decoder parameters', () => {
    it('enables LoRa and maps complete PHY controls, preserving false and zero', () => {
        expect(DECODER_SUPPORT.lora).toBe(true);
        const defaults = getDecoderDefaultParameters('lora');
        expect(mapParametersToBackend('lora', {
            ...defaults, lora_sf: 8, lora_sync_word: [52], lora_ldro_mode: 0,
            lora_implicit_header: true, lora_payload_length: 107, lora_has_crc: false,
        })).toEqual({
            sf: 8, bw: 125000, cr: 1, sync_word: [52], preamble_len: 8,
            ldro_mode: 0, implicit_header: true, payload_length: 107, has_crc: false,
            invert_iq: false,
        });
        expect(mapParametersToBackend('lora', { lora_fldro: true }).ldro_mode).toBe(1);
        expect(mapParametersToBackend('lora', { lora_fldro: false }).ldro_mode).toBe(2);
        const preamble = getDecoderParameters('lora').lora_preamble_len;
        expect(preamble.type).toBe('number');
        expect(mapParametersToBackend('lora', { lora_preamble_len: 9 }).preamble_len).toBe(9);
        const sync = getDecoderParameters('lora').lora_sync_word.options;
        expect(sync.some(option => JSON.stringify(option.value) === '[52]')).toBe(true);
        expect(sync.some(option => JSON.stringify(option.value) === '[0,0]')).toBe(true);
    });

    it('accepts custom integer preambles and rejects invalid drafts before saving', () => {
        for (const value of [5, 9, 15, 17, 18, 65535]) {
            expect(areDecoderParametersValid('lora', { lora_preamble_len: value })).toBe(true);
            expect(mapParametersToBackend('lora', { lora_preamble_len: value }).preamble_len).toBe(value);
        }
        for (const value of ['', 4, 15.5, 65536, NaN, Infinity]) {
            expect(areDecoderParametersValid('lora', { lora_preamble_len: value })).toBe(false);
        }
        expect(areDecoderParametersValid('lora')).toBe(true);
    });
});

describe('AX.25 without a scrambler', () => {
    it.each(['fsk', 'gmsk', 'gfsk', 'bpsk'])('is offered for %s and sent to the backend as ax25_plain', (decoder) => {
        const key = `${decoder}_framing`;
        const option = getDecoderParameters(decoder)[key].options.find(({ value }) => value === 'ax25_plain');

        expect(option.label).toBe('AX.25 (no scrambler)');
        expect(mapParametersToBackend(decoder, { [key]: 'ax25_plain' }).framing).toBe('ax25_plain');
    });

    describe.each(['de', 'el', 'es', 'fr', 'it', 'nl', 'zh'])('%s translations', (language) => {
        it.each(['fsk', 'gmsk', 'gfsk', 'bpsk'])('translates %s labels and tooltips for waterfall consumers', async (decoder) => {
            await i18n.changeLanguage(language);
            const common = i18n.getFixedT(language, 'common');
            const expectedLabel = common('decoder_parameters.ax_25_no_scrambler');
            const expectedTooltip = common('decoder_parameters.amateur_packet_radio_standard_without_a_scramble');
            const t = i18n.getFixedT(language, 'waterfall');
            const option = getDecoderParameters(decoder, t)[`${decoder}_framing`].options.find(
                ({ value }) => value === 'ax25_plain'
            );

            expect(expectedLabel).not.toBe('AX.25 (no scrambler)');
            expect(expectedTooltip).not.toBe('Amateur packet radio standard without a scrambler');
            expect(option.label).toBe(expectedLabel);
            expect(option.tooltip).toBe(expectedTooltip);
        });
    });
});
