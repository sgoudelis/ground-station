import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { selectRunningRigTransmitterOptions } from '../../target/transmitter-selectors.js';
import { DataDecoderSelector } from './vfo-mode-selectors.jsx';

const choose = (decoder, transmitter) => {
    const onVFOPropertyChange = vi.fn();
    render(
        <DataDecoderSelector
            vfoIndex={1}
            vfoActive
            vfoMarkers={{ 1: { lockedTransmitterId: transmitter ? transmitter.id : null } }}
            decoder="none"
            transmitters={transmitter ? [transmitter] : []}
            onVFOPropertyChange={onVFOPropertyChange}
        />,
    );
    fireEvent.click(screen.getByRole('button', { name: decoder }));
    expect(onVFOPropertyChange).toHaveBeenCalledTimes(1);
    expect(onVFOPropertyChange.mock.calls[0][0]).toBe(1);
    return onVFOPropertyChange.mock.calls[0][1];
};

describe('the bandwidth a packet decoder is selected with', () => {
    it.each([
        [38400, null, 115200],
        [9600, null, 28800],
        [9600, 20000, 49600],
        [9600, -20000, 49600],
        [1200, null, 25000],
        [1200, 3000, 25000],
    ])('FSK covers a locked transmitter at %s baud with deviation %s', (baud, deviation, bandwidth) => {
        expect(choose('FSK', { id: 'tx-1', baud, deviation })).toEqual({ decoder: 'fsk', mode: 'none', bandwidth });
    });

    it.each([undefined, { id: 'tx-1', baud: null, deviation: 5000 }])(
        'FSK keeps its default without a baud rate',
        (transmitter) => {
            expect(choose('FSK', transmitter)).toEqual({ decoder: 'fsk', mode: 'none' });
        },
    );

    it.each(['GMSK', 'GFSK', 'BPSK'])('%s gets three times the baud rate of a locked transmitter', (decoder) => {
        expect(choose(decoder, { id: 'tx-1', baud: 38400, deviation: 30000 })).toEqual({
            decoder: decoder.toLowerCase(),
            mode: 'none',
            bandwidth: 115200,
            transmitterBaud: 38400,
        });
    });

    it.each(['GMSK', 'GFSK', 'BPSK'])('%s gets 30 kHz without a baud rate', (decoder) => {
        expect(choose(decoder)).toEqual({ decoder: decoder.toLowerCase(), mode: 'none', bandwidth: 30000 });
    });
});

// The settings panel does not get the tracker's transmitters as they are. It gets a list with
// a fixed set of fields, so these go through that list.
const trackerState = (deviation) => ({
    trackerInstances: { instances: [{ tracker_id: 'target-1', is_alive: true }] },
    targetSatTrack: {
        trackerId: 'target-1',
        trackerViews: {
            'target-1': {
                trackingState: { target_type: 'satellite', target_name: 'TEST-1', norad_id: '99001' },
                satelliteData: { details: { name: 'TEST-1' } },
                rigData: {
                    transmitters: [{
                        id: 'tx-1',
                        description: 'Telemetry',
                        downlink_low: 437100000,
                        downlink_observed_freq: 437101200,
                        mode: 'FSK',
                        baud: 9600,
                        deviation,
                        alive: true,
                    }],
                },
            },
        },
    },
});

describe('the transmitter list of the settings panel', () => {
    it('carries the deviation to the FSK width', () => {
        const options = selectRunningRigTransmitterOptions(trackerState(20000));
        expect(options).toHaveLength(1);
        expect(options[0]).toMatchObject({ id: 'tx-1', trackerId: 'target-1', baud: 9600, deviation: 20000 });

        const onVFOPropertyChange = vi.fn();
        render(
            <DataDecoderSelector
                vfoIndex={1}
                vfoActive
                vfoMarkers={{ 1: { lockedTransmitterId: 'tx-1', lockedTransmitterTrackerId: 'target-1' } }}
                decoder="none"
                transmitters={options}
                onVFOPropertyChange={onVFOPropertyChange}
            />,
        );
        fireEvent.click(screen.getByRole('button', { name: 'FSK' }));
        expect(onVFOPropertyChange).toHaveBeenCalledWith(1, { decoder: 'fsk', mode: 'none', bandwidth: 49600 });
    });

    it('is made again when only the deviation changes', () => {
        const before = selectRunningRigTransmitterOptions(trackerState(3000));
        const after = selectRunningRigTransmitterOptions(trackerState(12000));
        expect(before[0].deviation).toBe(3000);
        expect(after[0].deviation).toBe(12000);
        expect(selectRunningRigTransmitterOptions(trackerState(12000))).toBe(after);
    });
});
