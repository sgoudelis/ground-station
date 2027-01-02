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
    mapParametersToBackend,
    setDecoderCatalog,
} from '../decoder-parameters.js';
import { getDecoderConfig } from '../vfo-marker/vfo-config.js';

beforeEach(declareDecoders);
afterEach(async () => { await i18n.changeLanguage('en'); });

it('offers validated manual ADS-B parameters with explicit raw capture opt-in', () => {
    expect(DECODER_SUPPORT.adsb).toBe(true);
    expect(getDecoderDefaultParameters('adsb')).toEqual({adsb_save_interval: 5, adsb_capture_messages: false});
    expect(getDecoderParameters('adsb').adsb_save_interval.label).toBe('Aircraft history interval (seconds)');
});

describe('Radiosonde decoder parameters', () => {
    it('offers Auto and all sonde families', () => {
        expect(DECODER_SUPPORT.radiosonde).toBe(true);
        expect(getDecoderDefaultParameters('radiosonde')).toEqual({ radiosonde_type: 'auto', radiosonde_sample_rate: 48000, radiosonde_save_interval: 5 });
        expect(getDecoderParameters('radiosonde').radiosonde_type.options.map(option => option.value))
            .toEqual(['auto', 'rs41', 'dfm', 'm10m20']);
        expect(getDecoderParameters('radiosonde').radiosonde_sample_rate.options.map(option => option.value))
            .toEqual([48000, 96000]);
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

    it('uses Bell 202 defaults', () => {
        expect(getDecoderDefaultParameters('aprs')).toEqual({
            aprs_baudrate: 1200,
            aprs_af_carrier: 1700,
            aprs_deviation: 500,
        });
    });
});

describe('Geoscan image', () => {
    it('is not offered and has no settings, because the decoder is gone', () => {
        expect(DECODER_SUPPORT).not.toHaveProperty('geoscanimage');
        expect(getDecoderConfig('geoscanimage')).toBe(getDecoderConfig('none'));
        expect(getDecoderParameters('geoscanimage')).toEqual({});
    });
});

describe('SSTV decoder parameters', () => {
    it('offers only implemented modes', () => {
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
    });
});

describe('LoRa decoder parameters', () => {
    it('enables LoRa and offers its PHY controls', () => {
        expect(DECODER_SUPPORT.lora).toBe(true);
        const preamble = getDecoderParameters('lora').lora_preamble_len;
        expect(preamble.type).toBe('number');
        const sync = getDecoderParameters('lora').lora_sync_word.options;
        expect(sync.some(option => JSON.stringify(option.value) === '[52]')).toBe(true);
        expect(sync.some(option => JSON.stringify(option.value) === '[0,0]')).toBe(true);
    });

    it('accepts custom integer preambles and rejects invalid drafts before saving', () => {
        for (const value of [5, 9, 15, 17, 18, 65535]) {
            expect(areDecoderParametersValid('lora', { lora_preamble_len: value })).toBe(true);
        }
        for (const value of ['', 4, 15.5, 65536, NaN, Infinity]) {
            expect(areDecoderParametersValid('lora', { lora_preamble_len: value })).toBe(false);
        }
        expect(areDecoderParametersValid('lora')).toBe(true);
    });
});

describe('AX.25 without a scrambler', () => {
    it.each(['fsk', 'gmsk', 'gfsk', 'bpsk'])('is offered for %s', (decoder) => {
        const key = `${decoder}_framing`;
        const option = getDecoderParameters(decoder)[key].options.find(({ value }) => value === 'ax25_plain');

        expect(option.label).toBe('AX.25 (no scrambler)');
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

describe('settings for the backend', () => {
    const parameters = {
        fsk_baudrate: 1200, fsk_deviation: null, gfsk_baudrate: 9600, fskold_baudrate: 300,
        lora_sync_word: [0], beacon_gain: 0, beacon_invert: false, beacon_new: 'x',
    };

    it('are those of the one decoder, under their saved names and as they are', () => {
        expect(mapParametersToBackend('fsk', parameters)).toEqual({ fsk_baudrate: 1200, fsk_deviation: null });
        expect(mapParametersToBackend('lora', parameters)).toEqual({ lora_sync_word: [0] });
        expect(mapParametersToBackend('sstv', parameters)).toEqual({});
    });

    it('need no declaration', () => {
        setDecoderCatalog([]);

        expect(mapParametersToBackend('beacon', parameters))
            .toEqual({ beacon_gain: 0, beacon_invert: false, beacon_new: 'x' });
    });
});

it('keeps an explicit Auto setting when a running decoder has a non-null default', () => {
    const parameter = loadedCatalog.decoders.at(-1).parameters.find(({ key }) => key === 'beacon_gain');
    setDecoderCatalog([{ name: 'beacon', parameters: [{ ...parameter, default: 3 }] }]);
    const field = getDecoderParameters('beacon').beacon_gain;
    const joined = mapParametersToBackend('beacon', { beacon_gain: null });
    expect(getParameterValue(field, joined.beacon_gain)).toBeNull();
    expect(getParameterValue(field, undefined)).toBe(3);
});
