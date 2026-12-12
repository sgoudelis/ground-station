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

import React from 'react';
import { Alert, AlertTitle, Stack } from '@mui/material';
import { useTranslation } from 'react-i18next';

/**
 * One alert per SDR or recording that has lost samples. A loss that is still growing is shown
 * as new, one that stopped growing as earlier in the stream or recording.
 */
const LossAlerts = ({ alerts, sdrNames = {} }) => {
    const { t } = useTranslation('common');
    if (!alerts.length) {
        return null;
    }

    return (
        <Stack spacing={1} sx={{ p: 1.5, borderBottom: 1, borderColor: 'divider' }} data-testid="loss-alerts">
            {alerts.map((alert) => {
                const sdrName = sdrNames[alert.sdrId] || alert.sdrId;
                const isSdr = alert.kind === 'sdr';
                const title = isSdr
                    ? `${t('performance_metrics_dialog.loss_sdr', { defaultValue: 'SDR' })}: ${sdrName}`
                    : `${t('performance_metrics_dialog.loss_recording', { defaultValue: 'Recording' })}: ${alert.recordingName} (${sdrName})`;
                let status = t('performance_metrics_dialog.loss_earlier_recording', { defaultValue: 'Earlier in this recording' });
                if (alert.isNew) {
                    status = t('performance_metrics_dialog.loss_new', { defaultValue: 'New losses' });
                } else if (isSdr) {
                    status = t('performance_metrics_dialog.loss_earlier_stream', { defaultValue: 'Earlier in this stream' });
                }
                const details = isSdr
                    ? [
                        [t('performance_metrics_dialog.receiver_overflows', { defaultValue: 'Receiver overflows' }), alert.counters.overflows],
                        [t('performance_metrics_dialog.samples_lost_at_receiver', { defaultValue: 'Samples lost at the receiver' }), alert.counters.lostSamples],
                    ]
                    : [
                        [t('performance_metrics_dialog.gaps', { defaultValue: 'Gaps' }), alert.counters.gaps],
                        [t('performance_metrics_dialog.missing_samples', { defaultValue: 'Missing samples' }), alert.counters.missingSamples],
                        [t('performance_metrics_dialog.missing_chunks', { defaultValue: 'Missing chunks' }), alert.counters.missingChunks],
                    ];
                return (
                    <Alert key={alert.key} severity={alert.isNew ? 'error' : 'warning'} variant="outlined">
                        <AlertTitle>{`${title} · ${status}`}</AlertTitle>
                        {details
                            .filter(([, value]) => value !== null)
                            .map(([name, value]) => `${name}: ${value.toLocaleString()}`)
                            .join(' · ')}
                    </Alert>
                );
            })}
        </Stack>
    );
};

export default LossAlerts;
