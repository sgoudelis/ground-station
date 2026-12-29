import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { selectRunningRigTransmitters, selectRunningRigTransmitterOptions } from '../../target/transmitter-selectors.js';
import { TransmitterLockSelect } from '../vfo-settings/vfo-transmitter-lock.jsx';
import reducer, { setVFOProperty } from '../vfo-marker/vfo-slice.jsx';

const transmitter = (frequency) => ({
    id: 'shared-transmitter',
    description: 'Beacon',
    downlink_low: frequency,
    downlink_observed_freq: frequency,
    mode: 'FM',
    source: 'SatNOGS',
    alive: true,
});

const targets = [
    { trackerId: 'target-1', type: 'satellite', name: 'ISS', identifier: { norad_id: '25544' }, frequency: 145000000 },
    { trackerId: 'target-2', type: 'mission', name: 'Voyager 1', identifier: { command: 'voyager1' }, frequency: 146000000 },
    { trackerId: 'target-3', type: 'body', name: 'Moon', identifier: { body_id: 'moon' }, frequency: 147000000 },
];

const state = {
    trackerInstances: {
        instances: targets.map(({ trackerId }) => ({ tracker_id: trackerId, is_alive: true })),
    },
    targetSatTrack: {
        trackerId: 'target-1',
        trackerViews: Object.fromEntries(targets.map(({ trackerId, type, name, identifier, frequency }) => [
            trackerId,
            {
                trackingState: { target_type: type, target_name: name, ...identifier },
                satelliteData: { details: { name: type === 'satellite' ? name : '' } },
                rigData: { transmitters: [transmitter(frequency)] },
            },
        ])),
    },
};

describe('VFO transmitter lock target labels', () => {
    it('shows a target badge and name for satellite, mission, and body options', () => {
        const options = selectRunningRigTransmitterOptions(state);
        expect(selectRunningRigTransmitters(state).map(({ trackerTargetName }) => trackerTargetName)).toEqual([
            'ISS', 'Voyager 1', 'Moon',
        ]);

        const store = configureStore({ reducer: () => state });
        render(
            <Provider store={store}>
                <TransmitterLockSelect
                    vfoIndex={1}
                    vfoActive
                    lockedTransmitterId="none"
                    transmitters={options}
                    onVFOPropertyChange={vi.fn()}
                    centerFrequency={146000000}
                    sampleRate={10000000}
                />
            </Provider>,
        );

        fireEvent.mouseDown(screen.getByRole('combobox', { name: /Lock to Transmitter/i }));
        for (const [slot, name] of [[1, 'ISS'], [2, 'Voyager 1'], [3, 'Moon']]) {
            expect(screen.getByRole('option', { name: new RegExp(`T${slot}.*${name}`) })).toBeInTheDocument();
        }
    });

    it('selects the requested target slot when transmitter IDs repeat', () => {
        const store = configureStore({ reducer: () => state });
        const onVFOPropertyChange = vi.fn();
        const options = selectRunningRigTransmitterOptions(state);
        const props = {
            vfoIndex: 1,
            vfoActive: true,
            lockedTransmitterId: 'none',
            transmitters: options,
            onVFOPropertyChange,
            centerFrequency: 146000000,
            sampleRate: 10000000,
        };
        const { rerender } = render(
            <Provider store={store}>
                <TransmitterLockSelect {...props} />
            </Provider>,
        );

        fireEvent.mouseDown(screen.getByRole('combobox', { name: /Lock to Transmitter/i }));
        fireEvent.click(screen.getByRole('option', { name: /T2.*Voyager 1/ }));
        expect(onVFOPropertyChange).toHaveBeenCalledExactlyOnceWith(1, {
            lockedTransmitterId: 'shared-transmitter',
            lockedTransmitterTrackerId: 'target-2',
            frequency: 146000000,
            frequencyOffset: 0,
        });

        rerender(
            <Provider store={store}>
                <TransmitterLockSelect
                    {...props}
                    lockedTransmitterId="shared-transmitter"
                    lockedTransmitterTrackerId="target-2"
                />
            </Provider>,
        );
        expect(screen.getByRole('combobox', { name: /Lock to Transmitter/i })).toHaveTextContent('T2Voyager 1');
    });
});

describe('locking a VFO already decoding FSK', () => {
    it.each([
        [38400, null, 115200, false],
        [9600, -20000, 49600, true],
        [null, null, 25000, false],
    ])('sets the width for %s baud and deviation %s', async (baud, deviation, bandwidth, retune) => {
        const live = structuredClone(state);
        Object.assign(live.targetSatTrack.trackerViews['target-2'].rigData.transmitters[0], { baud, deviation });
        const store = configureStore({ reducer: () => live });
        const update = vi.fn();
        render(
            <Provider store={store}>
                <TransmitterLockSelect
                    decoder="fsk"
                    vfoIndex={1}
                    vfoActive
                    lockedTransmitterId="none"
                    transmitters={selectRunningRigTransmitterOptions(live)}
                    onVFOPropertyChange={update}
                    centerFrequency={retune ? 140000000 : 146000000}
                    sampleRate={1000000}
                    onCenterFrequencyChange={vi.fn().mockResolvedValue({ success: true })}
                />
            </Provider>,
        );
        fireEvent.mouseDown(screen.getByRole('combobox', { name: /Lock to Transmitter/i }));
        fireEvent.click(screen.getByRole('option', { name: /T2.*Voyager 1/ }));
        if (retune) {
            expect(update).not.toHaveBeenCalled();
            expect(screen.getByRole('dialog')).toHaveTextContent('146.000000 MHz');
            fireEvent.click(screen.getByRole('button', { name: /Retune SDR/i }));
        }
        await waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith(1, expect.objectContaining({
            lockedTransmitterTrackerId: 'target-2', bandwidth,
        })));
    });
});

describe('releasing a transmitter lock', () => {
    const lock = (decoder = 'fsk', id = 'tx') => reducer(undefined, setVFOProperty({
        vfoNumber: 1,
        updates: { decoder, bandwidth: 115200, lockedTransmitterId: id },
    }));

    it('restores the FSK default when tracking clears the lock without changing unrelated widths', () => {
        const action = setVFOProperty({ vfoNumber: 1, updates: { lockedTransmitterId: 'none' } });
        expect(reducer(lock(), action).vfoMarkers[1].bandwidth).toBe(25000);
        expect(reducer(lock('gfsk'), action).vfoMarkers[1].bandwidth).toBe(115200);
        expect(reducer(lock('fsk', 'none'), action).vfoMarkers[1].bandwidth).toBe(115200);
    });

    it('preserves the width supplied with an unlock', () => {
        const action = setVFOProperty({ vfoNumber: 1, updates: { lockedTransmitterId: 'none', bandwidth: 48000 } });
        expect(reducer(lock(), action).vfoMarkers[1].bandwidth).toBe(48000);
    });
});
