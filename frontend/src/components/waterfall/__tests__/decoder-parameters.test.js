import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import i18n from '../../../i18n/config.js';
import { declareDecoders, loadedCatalog } from '../../../test/decoder-catalog.js';
import common from '../../../i18n/locales/en/common.json';

import {
    DECODER_SUPPORT,
    areDecoderParametersValid,
    getDecoderDefaultParameters,
    getDecoderParameters,
    getParameterOptions,
    getParameterValue,
    getSatdumpPipelines,
    isDecoderParameterValid,
    mapParametersFromBackend,
    mapParametersToBackend,
    setDecoderCatalog,
} from '../decoder-parameters.js';
import { getDecoderConfig } from '../vfo-marker/vfo-config.js';
import vfoReducer, { restoreReceivingSession } from '../vfo-marker/vfo-slice.jsx';
import { createContinuousObservationFromSession } from '../../scheduler/continuous-observation-utils.js';

beforeEach(declareDecoders);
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

describe('settings the backend declares', () => {
    it('builds a definition for each parameter of a decoder the app does not know', () => {
        const definitions = getDecoderParameters('beacon');

        expect(Object.entries(definitions).map(([key, { type, default: initial }]) => [key, type, initial])).toEqual([
            ['beacon_mode', 'select', 'slow'],
            ['beacon_window', 'number', 4],
            ['beacon_rate', 'select', 1200],
            ['beacon_slots', 'select', null],
            ['beacon_shift', 'number', 0.5],
            ['beacon_gain', 'number', null],
            ['beacon_call', 'text', 'N0CALL'],
            ['beacon_words', 'list', [18]],
            ['beacon_invert', 'switch', false],
            ['beacon_squelch', 'select', null],
            ['beacon_depth', 'number', 3],
        ]);
        const labels = (key) => definitions[key].options.map(({ value, label }) => [value, label]);
        expect(definitions.beacon_mode.options).toEqual([
            { value: 'slow', label: 'slow', tooltip: undefined },
            { value: 'fast', label: 'Fast mode', tooltip: 'Twice the rate' },
        ]);
        expect(labels('beacon_rate')).toEqual([[300, '300'], [1200, '1200']]);
        expect(labels('beacon_slots')).toEqual([[null, 'Auto'], [2, '2'], [3, '3']]);
        // The declared choices already have one for automatic here.
        expect(getDecoderParameters('fsk').fsk_deviation.options.filter(({ value }) => value === null))
            .toMatchObject([{ label: 'Auto (recommended)' }]);
        expect(labels('beacon_squelch')).toEqual([[null, 'Auto'], [true, 'On'], [false, 'Off']]);
        expect([definitions.beacon_window.label, definitions.beacon_window.description]).toEqual(['Window', 'Only in fast mode']);
        // Without a label the name it is saved by is shown.
        expect([definitions.beacon_depth.label, definitions.beacon_depth.description]).toEqual(['beacon_depth', undefined]);
    });

    it('starts with the declared values and leaves out those the user has to fill in', () => {
        expect(getDecoderDefaultParameters('beacon')).toEqual({
            beacon_mode: 'slow', beacon_window: 4, beacon_rate: 1200, beacon_slots: null, beacon_shift: 0.5,
            beacon_gain: null, beacon_call: 'N0CALL', beacon_words: [18], beacon_invert: false,
            beacon_squelch: null, beacon_depth: 3,
        });

        const [first, ...rest] = loadedCatalog.decoders.at(-1).parameters;
        const bare = (name, kind) => ({ ...first, key: name, kind, options: [], value_labels: [], default: null });
        setDecoderCatalog([{ name: 'beacon', parameters: [bare('beacon_call', 'str'), bare('beacon_on', 'bool'), ...rest.slice(0, 1)] }]);
        // A switch shows a missing value as off.
        expect(getDecoderDefaultParameters('beacon')).toEqual({ beacon_on: false, beacon_window: 4 });
        expect(areDecoderParametersValid('beacon', {})).toBe(false);
        expect(areDecoderParametersValid('beacon', { beacon_call: 'N0CALL' })).toBe(true);
        // The parameter that controls this one is not declared, so it is always shown.
        expect(getDecoderParameters('beacon').beacon_window.visibleWhen).toBeUndefined();
    });

    it('checks a value against its declared kind and limits', () => {
        const valid = (key, value) => isDecoderParameterValid(getDecoderParameters('beacon')[`beacon_${key}`], value);

        const accepted = [['window', 1], ['window', 9], ['shift', 0.01], ['shift', 10], ['gain', -3.5], ['gain', null],
            ['call', ''], ['words', []], ['words', [0, 255]], ['squelch', null], ['rate', 777], ['invert', true]];
        for (const [key, value] of accepted) expect([key, value, valid(key, value)]).toEqual([key, value, true]);
        const refused = [['window', 0], ['window', 10], ['window', 1.5], ['window', ''], ['window', null],
            ['shift', 0], ['shift', 10.1], ['shift', Infinity], ['shift', ''], ['gain', ''], ['gain', NaN],
            ['words', [1, 2, 3]], ['words', [256]], ['words', [-1]], ['words', [1.5]], ['words', '1,']];
        for (const [key, value] of refused) expect([key, value, valid(key, value)]).toEqual([key, value, false]);
    });

    it('checks only the settings that apply', () => {
        expect(areDecoderParametersValid('beacon', { beacon_window: 99 })).toBe(true);
        expect(areDecoderParametersValid('beacon', { beacon_window: 99, beacon_mode: 'fast' })).toBe(false);
        // An unset value counts as its default.
        expect(areDecoderParametersValid('beacon', { beacon_window: 9, beacon_mode: null })).toBe(true);
        expect(getDecoderParameters('beacon').beacon_depth.visibleWhen({})).toBe(true);
        expect(getDecoderParameters('beacon').beacon_depth.visibleWhen({ beacon_invert: true })).toBe(false);
        expect(getDecoderParameters('fsk').fsk_geoscan_frame_size.visibleWhen({})).toBe(false);
        expect(getDecoderParameters('fsk').fsk_geoscan_frame_size.visibleWhen({ fsk_framing: 'geoscan' })).toBe(true);
    });

    it('takes a switch that was saved as a number or a text for what it shows', () => {
        const { lora_payload_length: length } = getDecoderParameters('lora');
        const shown = (definition, key, values) => values.filter((value) => definition.visibleWhen({ [key]: value }));
        const saved = [true, 1, 'true', false, 0, null, undefined];

        expect(shown(length, 'lora_implicit_header', saved)).toEqual([true, 1, 'true']);
        expect(shown(getDecoderParameters('beacon').beacon_depth, 'beacon_invert', saved)).toEqual([false, 0, null, undefined]);
        // What it shows is also what is checked.
        expect(areDecoderParametersValid('beacon', { beacon_invert: 0, beacon_depth: 1.5 })).toBe(false);
        expect(areDecoderParametersValid('beacon', { beacon_invert: 1, beacon_depth: 1.5 })).toBe(true);

        // One without a default is off. One that can be left to the decoder is then neither on nor off.
        const [first] = loadedCatalog.decoders.at(-1).parameters;
        const bare = { ...first, options: [], value_labels: [], default: null };
        const depth = { ...bare, key: 'beacon_depth', kind: 'int', shown_when: { key: 'beacon_on', value: false } };
        for (const [optional, expected] of [[false, [false, 0, null, undefined]], [true, [false]]]) {
            setDecoderCatalog([{ name: 'beacon', parameters: [{ ...bare, key: 'beacon_on', kind: 'bool', optional }, depth] }]);
            expect(shown(getDecoderParameters('beacon').beacon_depth, 'beacon_on', saved)).toEqual(expected);
        }
    });

    it('tells a value left to the decoder from one that is not set', () => {
        expect(getParameterValue({ optional: true, default: 5 }, null)).toBe(null);
        expect(getParameterValue({ optional: true, default: 5 }, undefined)).toBe(5);
        expect(getParameterValue({ optional: false, default: 5 }, null)).toBe(5);
        expect(getParameterValue({ optional: false, default: true }, false)).toBe(false);
    });

    it('adds a saved value that is not offered to the choices', () => {
        const { lora_bw: bandwidth, lora_sync_word: word } = getDecoderParameters('lora');

        expect(getParameterOptions(bandwidth, 125000)).toBe(bandwidth.options);
        expect(getParameterOptions(bandwidth, null)).toBe(bandwidth.options);
        expect(getParameterOptions(bandwidth, 203125)).toEqual([...bandwidth.options, { value: 203125, label: '203125' }]);
        expect(getParameterOptions(word, [18])).toBe(word.options);
        expect(getParameterOptions(word, [1, 2]).at(-1)).toEqual({ value: [1, 2], label: '1, 2' });
    });

    it('builds the definitions once for each translator and again when the declarations change', () => {
        const first = getDecoderParameters('fsk');
        declareDecoders();
        expect(getDecoderParameters('fsk')).toBe(first);
        expect(getDecoderParameters('fsk', String).fsk_baudrate.label)
            .toBe('decoder_parameters.baud_rate,common:decoder_parameters.baud_rate');
        setDecoderCatalog([...loadedCatalog.decoders]);
        expect(getDecoderParameters('fsk')).not.toBe(first);
    });

    it('has no settings before they arrive, and refuses nothing', () => {
        setDecoderCatalog([]);

        expect(getDecoderParameters('fsk')).toEqual({});
        expect(getDecoderDefaultParameters('fsk')).toEqual({});
        expect(areDecoderParametersValid('fsk', { fsk_baudrate: 1200 })).toBe(true);
    });
});

describe('translations of the declared texts', () => {
    const pipelineTexts = Object.values(getSatdumpPipelines()).flatMap(({ description, pipelines }) => [
        description, ...pipelines.map(({ label }) => label),
    ]);

    it('find each translated text, so a text that changes in a decoder must change here too', () => {
        const declared = new Set(loadedCatalog.decoders.flatMap(({ parameters }) => parameters.flatMap((parameter) => [
            parameter.label, parameter.help_text,
            ...parameter.value_labels.flatMap((entry) => [entry.label, entry.help_text]),
        ])));

        expect(Object.values(common.decoder_parameters)
            .filter((text) => !declared.has(text) && !pipelineTexts.includes(text))).toEqual([]);
        expect(['save_interval', 'save_interval_help', 'capture_messages', 'capture_messages_help']
            .filter((key) => !declared.has(common.adsb[key]))).toEqual([]);
    });

    it.each(['de', 'el', 'es', 'fr', 'it', 'nl', 'zh'])('are used in %s by a form of any namespace', async (language) => {
        await i18n.changeLanguage(language);
        const text = i18n.getFixedT(language, 'common');
        const english = Object.entries({ ...common.decoder_parameters, ...common.adsb });

        for (const namespace of ['common', 'waterfall']) {
            const t = i18n.getFixedT(language, namespace);
            const translated = {
                ...text('decoder_parameters', { returnObjects: true }), ...text('adsb', { returnObjects: true }),
                ...i18n.getResourceBundle(language, namespace).decoder_parameters,
            };
            for (const { name } of loadedCatalog.decoders) {
                const shown = Object.entries(getDecoderParameters(name, t));
                const source = getDecoderParameters(name);
                for (const [key, definition] of shown) {
                    const pairs = [[source[key].label, definition.label], [source[key].description, definition.description],
                        ...definition.options.flatMap((option, index) => [
                            [source[key].options[index].label, option.label], [source[key].options[index].tooltip, option.tooltip],
                        ])];
                    for (const [from, to] of pairs) {
                        const known = english.find(([, value]) => value === from);
                        if (known) expect([from, to]).toEqual([from, translated[known[0]]]);
                    }
                }
            }
        }
        expect(getDecoderParameters('beacon', text).beacon_slots.options[0].label).toBe(text('decoder_form.auto'));
        expect(getDecoderParameters('beacon', text).beacon_window.label).toBe('Window');
    });

    it('leave each form its own wording where it has one, as in Chinese', async () => {
        await i18n.changeLanguage('zh');
        const label = (key, namespace) => getDecoderParameters(key.split('_')[0], i18n.getFixedT('zh', namespace))[key].label;

        expect([label('aprs_deviation', 'waterfall'), label('aprs_deviation', 'common')]).toEqual(['频偏', '频率偏移']);
        // One that only the shared texts have.
        expect(label('adsb_save_interval', 'waterfall')).toBe(label('adsb_save_interval', 'common'));
        expect(label('adsb_save_interval', 'waterfall')).not.toBe(common.adsb.save_interval);
    });
});

describe('settings of a decoder that already runs', () => {
    // The backend sends all it knows about the running decoder, with nulls for other decoders.
    const running = {
        baudrate: 4800, framing: 'geoscan', framing_params: { frame_size: 74 }, deviation: null,
        config_source: 'manual', sf: null, settings: {},
        satellite: { norad_id: 25544, name: 'ISS' }, transmitter: { id: 'tx-1', baud: 4800 },
    };

    it('get their saved names, and defaults where nothing is set', () => {
        expect(mapParametersFromBackend('fsk', running)).toEqual({
            fsk_baudrate: 4800, fsk_framing: 'geoscan', fsk_deviation: null, fsk_geoscan_frame_size: 74,
        });
        expect(mapParametersFromBackend('adsb', { adsb_save_interval: 0 }))
            .toEqual({ adsb_save_interval: 0, adsb_capture_messages: false });
        expect(mapParametersFromBackend('sstv', { sstv_mode: null })).toEqual({ sstv_mode: 'auto' });
        expect(mapParametersFromBackend('beacon', { rate: 300, unknown: 1 }))
            .toEqual({ ...getDecoderDefaultParameters('beacon'), beacon_rate: 300 });
    });

    it('reads the older LoRa flag', () => {
        const mode = (parameters) => mapParametersFromBackend('lora', parameters).lora_ldro_mode;
        expect([{ fldro: true }, { fldro: false }, { fldro: true, ldro_mode: 0 }, {}].map(mode)).toEqual([1, 2, 0, 2]);

        // Without either the declared default counts, whatever it is.
        const lora = loadedCatalog.decoders.find(({ name }) => name === 'lora');
        setDecoderCatalog([{ ...lora, parameters: lora.parameters.map((parameter) => ({ ...parameter, default: 0 })) }]);
        expect(mode({ fldro: null })).toBe(0);
    });

    it('are the only values kept when the declarations have not arrived, and go back as they came', () => {
        setDecoderCatalog([]);

        const restored = mapParametersFromBackend('fsk', running);
        // An automatic deviation goes back too, or the transmitter's would replace it.
        expect(restored).toEqual({ fsk_baudrate: 4800, fsk_framing: 'geoscan', fsk_deviation: null, fsk_geoscan_frame_size: 74 });
        expect(mapParametersToBackend('fsk', restored)).toEqual({
            baudrate: 4800, framing: 'geoscan', framing_params: { frame_size: 74 }, deviation: null,
        });
        expect(mapParametersFromBackend('lora', { ...running, sf: 9, fldro: true })).toEqual({ lora_sf: 9, lora_ldro_mode: 1 });
        expect(mapParametersFromBackend('gnss', { ...running, gnss_total_channels: 12, gnss_enable_gps: null }))
            .toEqual({ gnss_total_channels: 12 });
        expect(mapParametersFromBackend('beacon', { ...running, beacon_rate: 300 })).toEqual({});
        expect(mapParametersFromBackend('none')).toEqual({});
    });

    const changed = ({ type, default: initial, options }) => {
        if (type === 'select') return options.at(-1).value;
        return type === 'switch' ? !initial : initial + 1;
    };
    const decoders = loadedCatalog.decoders.map(({ name }) => name).filter((name) => name !== 'beacon');
    it.each(decoders)('of %s come out the same when the declarations arrive after them', (decoder) => {
        const definitions = Object.entries(getDecoderParameters(decoder));
        const defaults = getDecoderDefaultParameters(decoder);
        const others = Object.fromEntries(definitions.map(([key, definition]) => [key, changed(definition)]));
        // The frame size counts only with this framing.
        if (`${decoder}_geoscan_frame_size` in others) others[`${decoder}_framing`] = 'geoscan';

        for (const settings of [defaults, others]) {
            declareDecoders();
            const expected = mapParametersFromBackend(decoder, { ...running, ...settings });
            setDecoderCatalog([]);
            const restored = mapParametersFromBackend(decoder, { ...running, ...settings });
            expect(mapParametersToBackend(decoder, restored)).toEqual(mapParametersToBackend(decoder, expected));
            // Those left out are the ones the decoder starts with.
            expect({ ...defaults, ...restored }).toEqual(expected);
        }
    });

    it('are all that a VFO stores when a session is joined before the declarations arrive', () => {
        setDecoderCatalog([]);
        const vfo = vfoReducer(undefined, restoreReceivingSession({ vfos: { 1: {
            active: true, center_freq: 437_000_000, bandwidth: 20_000, decoder: 'fsk', decoder_parameters: running,
        } } }));
        const settings = { fsk_baudrate: 4800, fsk_framing: 'geoscan', fsk_deviation: null, fsk_geoscan_frame_size: 74 };
        expect(vfo.vfoMarkers[1].parameters).toEqual(settings);

        // The backend refuses an observation that has anything else in it.
        declareDecoders();
        const waterfall = { selectedSDRId: 'sdr-1', centerFrequency: 437_000_000, sampleRate: 2_000_000, gain: 0, selectedAntenna: 'RX' };
        const observation = createContinuousObservationFromSession({ waterfall, vfo, sdrs: { sdrs: [] } }, 'From the session');
        expect(observation.vfos[0].decoder_parameters).toEqual(settings);
    });
});

it('keeps an explicit Auto setting when a running decoder has a non-null default', () => {
    const parameter = loadedCatalog.decoders.at(-1).parameters.find(({ key }) => key === 'beacon_gain');
    setDecoderCatalog([{ name: 'beacon', parameters: [{ ...parameter, default: 3 }] }]);
    expect(mapParametersFromBackend('beacon', { gain: null })).toEqual({ beacon_gain: null });
    expect(mapParametersFromBackend('beacon', {})).toEqual({ beacon_gain: 3 });
});
