// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import React from 'react';
import { Alert } from '@mui/material';
import { useSelector } from 'react-redux';
import { useTranslation } from 'react-i18next';

/** Says why a decoder's settings cannot be shown. It shows nothing when there is no reason. */
const DecoderSettingsNotice = ({ decoder }) => {
    const { t } = useTranslation('common');
    const { loaded, unavailable } = useSelector((state) => state.decoderCatalog);
    if (decoder === 'none') return null;
    if (!loaded) {
        return <Alert severity="info">{t('decoder_form.not_loaded', {
            defaultValue: 'The decoder settings have not arrived from the server yet. Saved settings are kept.',
        })}</Alert>;
    }
    const entry = unavailable.find(({ name }) => name === decoder);
    if (!entry) return null;
    return <Alert severity="warning">{t('decoder_form.unavailable', {
        defaultValue: 'This decoder is not available on the server, so its settings cannot be changed. Saved settings are kept. Reason: {{reason}}',
        reason: entry.reason,
    })}</Alert>;
};

export default DecoderSettingsNotice;
