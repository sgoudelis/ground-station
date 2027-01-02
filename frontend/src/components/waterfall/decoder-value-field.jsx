// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import React from 'react';
import { TextField } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { isDecoderParameterValid } from './decoder-parameters.js';

const limitsText = ({ above, min, max }) => [['>', above], ['≥', min], ['≤', max]]
    .filter(([, limit]) => limit !== undefined)
    .map(([sign, limit]) => `${sign} ${limit}`)
    .join(', ');

const getErrorText = (definition, t) => {
    const { type, integer, min, max, longest } = definition;
    if (type === 'text') return t('decoder_form.enter_value', { defaultValue: 'Enter a value' });
    if (type === 'number' && integer && min !== undefined && max !== undefined) {
        return t('decoder_form.enter_whole_number_between', {
            defaultValue: 'Enter a whole number between {{min}} and {{max}}.', min, max,
        });
    }
    let text = integer
        ? t('decoder_form.enter_whole_number', { defaultValue: 'Enter a whole number' })
        : t('decoder_form.enter_number', { defaultValue: 'Enter a number' });
    if (type === 'list') {
        text = longest === undefined
            ? t('decoder_form.enter_list', { defaultValue: 'Enter whole numbers separated by commas' })
            : t('decoder_form.enter_list_up_to', {
                defaultValue: 'Enter up to {{longest}} whole numbers separated by commas', longest,
            });
    }
    const limits = limitsText(definition);
    return limits ? `${text} (${limits})` : text;
};

// An entry that is not finished, or wrong, is kept as text. It shows as an error and is not saved.
const parseList = (text) => {
    const items = text.split(',').map((item) => item.trim());
    return items.every((item) => /^-?\d+$/.test(item)) ? items.map(Number) : text;
};

const parseEntry = ({ type, optional }, text) => {
    if (text.trim() === '') {
        if (optional) return null;
        // An empty list is a value. A cleared number is not, so it must not turn into zero.
        return type === 'list' ? [] : text;
    }
    if (type === 'number') return Number(text);
    return type === 'list' ? parseList(text) : text;
};

const entryText = (value) => (Array.isArray(value) ? value.join(', ') : value ?? '');

/** A decoder setting that is typed in: a number, a text or a list of whole numbers. */
export const DecoderValueField = ({ definition, value, onChange, disabled = false, optional = false }) => {
    const { t } = useTranslation('common');
    const [typed, setTyped] = React.useState('');
    // Transmitter profiles can leave values unspecified; decoder tasks require them.
    const valid = (optional && value === '') || isDecoderParameterValid(definition, value);
    const isNumber = definition.type === 'number';
    // Keep what was typed, such as a comma at the end, while it still stands for the value.
    const text = JSON.stringify(parseEntry(definition, typed)) === JSON.stringify(value)
        ? typed : entryText(value);
    let placeholder;
    if (optional) placeholder = 'Unspecified';
    else if (definition.optional) placeholder = t('decoder_form.auto', { defaultValue: 'Auto' });

    return (
        <TextField
            fullWidth
            size="small"
            type={isNumber ? 'number' : 'text'}
            label={definition.label}
            value={text}
            placeholder={placeholder}
            disabled={disabled}
            error={!valid}
            helperText={valid ? definition.description : getErrorText(definition, t)}
            slotProps={{
                htmlInput: isNumber
                    ? { min: definition.min, max: definition.max, step: definition.integer ? 1 : 'any' }
                    : undefined,
                // Without this the label hides the placeholder until the field has the focus.
                inputLabel: definition.optional ? { shrink: true } : undefined,
            }}
            onChange={(event) => {
                setTyped(event.target.value);
                onChange(parseEntry(definition, event.target.value));
            }}
        />
    );
};
