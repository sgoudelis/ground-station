/**
 * @license
 * Copyright (c) 2025 Efstratios Goudelis
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program. If not, see <https://www.gnu.org/licenses/>.
 *
 */

import common from '../../i18n/locales/en/common.json';

/**
 * Decoder settings
 *
 * The backend declares the settings of each decoder and sends them when the app connects
 * (decoder-catalog-slice.js). The settings forms are built from those declarations, so a
 * new decoder needs nothing here.
 *
 * A definition is what the forms show for one setting, under the name it is saved by
 * ({decoder}_{parameter}, as in lora_sf):
 * - label, description: the text of the field
 * - type: 'select', 'switch', 'number', 'text' or 'list' (whole numbers)
 * - default: the value a new setting starts with
 * - options: [{ value, label, tooltip? }] for a select
 * - min, max, above, integer, longest: what a typed value must fit
 * - optional: null is allowed, and leaves the choice to the decoder
 * - visibleWhen: (parameters) => whether the setting applies to the others
 */

/** Translator for callers without one, such as helper modules. It returns the English text. */
const englishFallback = (_key, options) => options?.defaultValue ?? _key;

// The declarations hold English text. The translations have the same text under a key in the
// English file, so the text finds its key. A text without one, as from a plugin, stays English.
const TEXT_KEYS = new Map(['adsb', 'decoder_parameters'].flatMap((section) => (
    Object.entries(common[section]).map(([key, text]) => [text, `${section}.${key}`])
)));

// A form's own namespace may have its own wording for a text, as the Chinese waterfall texts
// do. Where it has none, the text shared by all forms is used.
const translate = (t, text) => {
    const key = TEXT_KEYS.get(text);
    return key ? t([key, `common:${key}`], { defaultValue: text }) : text;
};

const NOT_DECLARED = Object.freeze({});

// The declared decoders. The store keeps this up to date, because the helpers below also
// serve code that is not a React component.
let declaredDecoders = [];
// Definitions by translator, so that they follow the language and are built once for it.
let definitionsCache = new WeakMap();

export function setDecoderCatalog(decoders) {
    if (decoders === declaredDecoders) return;
    declaredDecoders = decoders;
    definitionsCache = new WeakMap();
}

// Some values are lists, such as the LoRa sync words.
const sameValue = (left, right) => JSON.stringify(left) === JSON.stringify(right);

const valueText = (value) => (Array.isArray(value) ? value.join(', ') : String(value));

const TYPES = { bool: 'switch', int: 'number', float: 'number', str: 'text', list: 'list' };

/** The value in use: the saved one, or the default when there is none. */
export const getParameterValue = ({ optional, default: initial }, value) => (
    value === undefined || (value === null && !optional) ? initial : value
);

// What a choice without a label of its own is called.
const choiceText = (value, t) => {
    if (value === null) return t('common:decoder_form.auto', { defaultValue: 'Auto' });
    if (value === true) return t('common:decoder_form.on', { defaultValue: 'On' });
    if (value === false) return t('common:decoder_form.off', { defaultValue: 'Off' });
    return valueText(value);
};

function describeParameter(parameter, parameters, t) {
    const { kind, optional, shown_when: shownWhen } = parameter;
    let offered = parameter.options.length ? parameter.options : parameter.suggestions;
    // A switch has no position for a value that is left to the decoder.
    if (kind === 'bool' && optional && !offered.length) offered = [true, false];
    if (optional && offered.length && !offered.includes(null)) offered = [null, ...offered];

    const labels = new Map(parameter.value_labels.map((entry) => [JSON.stringify(entry.value), entry]));
    const options = offered.map((value) => {
        const entry = labels.get(JSON.stringify(value));
        return {
            value,
            label: entry ? translate(t, entry.label) : choiceText(value, t),
            tooltip: entry?.help_text ? translate(t, entry.help_text) : undefined,
        };
    });
    const type = options.length ? 'select' : TYPES[kind];
    const controller = parameters.find(({ key }) => key === shownWhen?.key);
    // A switch is on or off. One saved as 1 or 0, which the backend accepts, is read as it shows.
    const isSwitch = controller?.kind === 'bool' && !controller.optional;

    return {
        label: translate(t, parameter.label || parameter.key),
        description: parameter.help_text ? translate(t, parameter.help_text) : undefined,
        type,
        // A switch shows a missing default as off, so it is off.
        default: parameter.default ?? (type === 'switch' ? false : null),
        options,
        min: parameter.minimum ?? undefined,
        max: parameter.maximum ?? undefined,
        above: parameter.above ?? undefined,
        integer: kind !== 'float',
        longest: parameter.longest ?? undefined,
        optional,
        visibleWhen: controller && ((values) => {
            const value = getParameterValue(controller, values[controller.key]);
            return sameValue(isSwitch ? Boolean(value) : value, shownWhen.value);
        }),
    };
}

/** The definitions of every declared decoder, by its name. */
export const getDecoderParameterDefinitions = (t = englishFallback) => Object.fromEntries(
    declaredDecoders.map(({ name, parameters }) => [name, Object.fromEntries(
        parameters.map((parameter) => [parameter.key, describeParameter(parameter, parameters, t)])
    )])
);

/**
 * Get parameter definitions for a specific decoder
 * @param {string} decoder - Decoder name (e.g., 'lora', 'fsk')
 * @param {Function} [t] - Translator from useTranslation(), falls back to the English text
 * @returns {Object} The definitions by parameter, empty until the backend has declared the decoder
 */
export function getDecoderParameters(decoder, t = englishFallback) {
    if (!definitionsCache.has(t)) definitionsCache.set(t, getDecoderParameterDefinitions(t));
    return definitionsCache.get(t)[decoder] ?? NOT_DECLARED;
}

/** Whether a select offers the value. */
export const isParameterOption = ({ options }, value) => (
    options.some((option) => sameValue(option.value, value))
);

/** The choices of a select, with the current value when it is not one of them. */
export const getParameterOptions = (definition, value) => (
    value === null || isParameterOption(definition, value)
        ? definition.options : [...definition.options, { value, label: valueText(value) }]
);

const fitsLimits = ({ min = -Infinity, max = Infinity, above = -Infinity }, value) => (
    value >= min && value <= max && value > above
);

/** Whether a value can be saved. An unfinished entry is kept as it was typed and cannot. */
export function isDecoderParameterValid(definition, value) {
    if (value == null) return definition.optional;
    if (definition.type === 'number') {
        return (definition.integer ? Number.isInteger(value) : Number.isFinite(value))
            && fitsLimits(definition, value);
    }
    if (definition.type === 'list') {
        return Array.isArray(value) && value.length <= (definition.longest ?? Infinity)
            && value.every((item) => Number.isInteger(item) && fitsLimits(definition, item));
    }
    return true;
}

// A hidden field is not validated on Apply, but its value still travels to the
// decoder. Drop only unfinished edits when their controlling setting hides them.
export function updateDecoderParameter(decoder, parameters, key, value) {
    const next = { ...parameters, [key]: value };
    for (const [name, field] of Object.entries(getDecoderParameters(decoder))) {
        if (field.visibleWhen && !field.visibleWhen(next) && name in next
            && !isDecoderParameterValid(field, next[name])) {
            delete next[name];
        }
    }
    return next;
}

export function areDecoderParametersValid(decoder, parameters = {}) {
    return Object.entries(getDecoderParameters(decoder)).every(([key, definition]) => (
        (definition.visibleWhen && !definition.visibleWhen(parameters)) ||
        isDecoderParameterValid(definition, getParameterValue(definition, parameters[key]))
    ));
}

/**
 * Get default parameters for a specific decoder
 * @param {string} decoder - Decoder name
 * @returns {Object} Default parameter values, without those the user has to fill in
 */
export function getDecoderDefaultParameters(decoder) {
    return Object.fromEntries(Object.entries(getDecoderParameters(decoder))
        .filter(([, definition]) => definition.default !== null || definition.optional)
        .map(([key, definition]) => [key, definition.default]));
}

/** Decoder availability in the VFO controls. */
export const DECODER_SUPPORT = {
    adsb: true,
    sstv: true,
    fsk: true,
    gmsk: true,
    gfsk: true,
    bpsk: true,
    lora: true,
    afsk: false,
    aprs: true,
    gnss: true,
    radiosonde: true
};

/**
 * SatDump Pipeline Definitions
 * Defines supported SatDump pipelines by satellite family.
 */
export const getSatdumpPipelines = (t = englishFallback) => ({
    meteor: {
        label: 'METEOR',
        description: t('decoder_parameters.satdump_pipelines_for_meteor_satellites', { defaultValue: 'SatDump pipelines for METEOR satellites' }),
        pipelines: [
            { value: 'meteor_m2-x_lrpt', label: t('decoder_parameters.meteor_m2_lrpt', { defaultValue: 'METEOR-M2 LRPT' }) },
            { value: 'meteor_m2-x_lrpt_80k', label: t('decoder_parameters.meteor_m2_lrpt_80k', { defaultValue: 'METEOR-M2 LRPT (80k)' }) },
            { value: 'meteor_hrpt', label: t('decoder_parameters.meteor_hrpt', { defaultValue: 'METEOR HRPT' }) }
        ]
    },
    elektro: {
        label: 'ELEKTRO',
        description: t('decoder_parameters.satdump_pipelines_for_elektro_l', { defaultValue: 'SatDump pipelines for ELEKTRO-L' }),
        pipelines: [
            { value: 'elektro_lrit', label: t('decoder_parameters.elektro_l_lrit', { defaultValue: 'ELEKTRO-L LRIT' }) },
            { value: 'elektro_hrit', label: t('decoder_parameters.elektro_l_hrit', { defaultValue: 'ELEKTRO-L HRIT' }) }
        ]
    }
});

/**
 * The settings of a decoder that already runs, under the names they are saved by.
 * Before the backend has declared the decoder, only the values that go back to it are kept.
 *
 * @param {string} decoder - Decoder name
 * @param {Object} parameters - The decoder's configuration in the backend
 * @returns {Object} Frontend parameters object
 */
export function mapParametersFromBackend(decoder, parameters = {}) {
    const prefix = `${decoder}_`;
    const definitions = getDecoderParameters(decoder);
    const { framing_params: framingParams, fldro, ...given } = parameters;
    const values = { geoscan_frame_size: framingParams?.frame_size, ...given };
    if (values.ldro_mode == null && fldro != null) values.ldro_mode = fldro ? 1 : 2;

    const restored = getDecoderDefaultParameters(decoder);
    for (const [name, value] of Object.entries(values)) {
        const key = name.startsWith(prefix) ? name : `${prefix}${name}`;
        // Explicit null means Auto even when the declared starting value is a number.
        const field = definitions[key];
        const useAuto = value === null && field?.optional;
        if (definitions === NOT_DECLARED || (field && (value != null || useAuto))) restored[key] = value;
    }
    if (definitions !== NOT_DECLARED) return restored;

    // Which values are settings is not known yet. Those that change what goes back are needed to
    // keep the decoder running as it is. The others, such as its satellite, must not be stored.
    const sent = (saved) => JSON.stringify(mapParametersToBackend(decoder, saved));
    return Object.fromEntries(Object.entries(restored).filter(([key]) => (
        sent({ ...restored, [key]: undefined }) !== sent(restored)
    )));
}

/**
 * Map frontend parameter names to backend names
 * Frontend uses prefixed flat keys (lora_sf), backend uses unprefixed names (sf)
 *
 * @param {string} decoder - Decoder name (e.g., 'lora', 'fsk', 'gmsk', 'gfsk', 'bpsk')
 * @param {Object} parameters - Frontend parameters object
 * @returns {Object} Backend-compatible parameters (for DecoderConfigService overrides)
 */
export function mapParametersToBackend(decoder, parameters) {
    if (decoder === 'lora') {
        return {
            sf: parameters.lora_sf,
            bw: parameters.lora_bw,
            cr: parameters.lora_cr,
            sync_word: parameters.lora_sync_word,
            preamble_len: parameters.lora_preamble_len,
            ldro_mode: parameters.lora_ldro_mode ?? (parameters.lora_fldro ? 1 : 2),
            implicit_header: parameters.lora_implicit_header,
            payload_length: parameters.lora_payload_length,
            has_crc: parameters.lora_has_crc,
            invert_iq: parameters.lora_invert_iq
        };
    }

    // FSK-family decoders (FSK, GMSK, GFSK) share the same parameter structure
    if (decoder === 'fsk' || decoder === 'gmsk' || decoder === 'gfsk') {
        const prefix = `${decoder}_`;
        const backendParams = {
            baudrate: parameters[`${prefix}baudrate`],
            framing: parameters[`${prefix}framing`],
            deviation: parameters[`${prefix}deviation`]
        };

        // Add framing-specific parameters
        const framing = parameters[`${prefix}framing`];
        if (framing === 'geoscan') {
            backendParams.framing_params = {
                frame_size: parameters[`${prefix}geoscan_frame_size`] || 66
            };
        }

        return backendParams;
    }

    if (decoder === 'bpsk') {
        return {
            baudrate: parameters.bpsk_baudrate,
            framing: parameters.bpsk_framing,
            differential: parameters.bpsk_differential
        };
    }

    if (decoder === 'aprs') {
        return {
            baudrate: parameters.aprs_baudrate,
            af_carrier: parameters.aprs_af_carrier,
            deviation: parameters.aprs_deviation,
            framing: 'aprs'
        };
    }

    if (decoder === 'sstv') {
        return {
            sstv_mode: parameters.sstv_mode ?? 'auto'
        };
    }

    if (decoder === 'adsb') {
        return {
            adsb_save_interval: parameters.adsb_save_interval ?? 5,
            adsb_capture_messages: parameters.adsb_capture_messages ?? false,
        };
    }
    if (decoder === 'radiosonde') {
        return {
            radiosonde_type: parameters.radiosonde_type ?? 'auto',
            radiosonde_sample_rate: parameters.radiosonde_sample_rate ?? 48000,
            radiosonde_save_interval: parameters.radiosonde_save_interval ?? 5
        };
    }

    if (decoder === 'gnss') {
        return {
            gnss_sample_rate: parameters.gnss_sample_rate ?? 4000000,
            gnss_total_channels: parameters.gnss_total_channels ?? 24,
            gnss_output_rate_ms: parameters.gnss_output_rate_ms ?? 500,
            gnss_doppler_max: parameters.gnss_doppler_max ?? 6000,
            gnss_enable_gps: parameters.gnss_enable_gps ?? true,
            gnss_enable_galileo: parameters.gnss_enable_galileo ?? false,
            gnss_enable_glonass: parameters.gnss_enable_glonass ?? false,
            gnss_enable_beidou: parameters.gnss_enable_beidou ?? false,
            gnss_enable_qzss: parameters.gnss_enable_qzss ?? false
        };
    }

    // Other decoders have no parameters
    return {};
}
