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
    return definitionsCache.get(t)[decoder] ?? {};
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
 * The settings of one decoder, which the backend takes under the names they are saved by.
 * A VFO also keeps the settings of the decoders it used before.
 *
 * @param {string} decoder - Decoder name
 * @param {Object} parameters - Frontend parameters object
 * @returns {Object} The parameters that belong to the decoder
 */
export const mapParametersToBackend = (decoder, parameters) => Object.fromEntries(
    Object.entries(parameters).filter(([key]) => key.startsWith(`${decoder}_`))
);
