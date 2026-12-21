import React, { useState } from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import SdrParameterFields from '../../common/sdr-parameter-fields.jsx';
import SdrSessionFields from '../../scheduler/sdr-session-fields.jsx';
import ReceiverStatus from '../receiver-status.jsx';
import reducer, { updateSDRConfig } from '../waterfall-slice.jsx';

const capabilities = {
    gain_elements: { rx: ['PGA'] }, gain_ranges: { rx: { PGA: { min: 0, max: 76, step: 1 } } },
    bandwidths: { rx: [200000, 56000000] },
    bandwidth_ranges: { rx: [{ min: 200000, max: 56000000, step: 0 }] },
    clock_sources: ['internal', 'external'], clock_source: 'internal',
    time_sources: ['internal', 'external'], time_source: 'internal',
};
const parameters = { capabilities, gain_values: [0, 15, 45], sample_rate_values: [4000000], antennas: { rx: ['TX/RX'] } };

it.each(['uhd', 'soapysdrlocal'])('offers one effective B210 gain control for %s and passes the exact value', (type) => {
    const changed = vi.fn();
    render(<SdrParameterFields device={{ type, driver: 'uhd' }} parameters={parameters}
        value={{ gain: 15, sample_rate: 4000000, antenna_port: 'TX/RX', sdr_settings: {} }} onChange={changed} />);
    expect(screen.queryByRole('combobox', { name: 'Gain PGA' })).not.toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Gain (dB)' }));
    fireEvent.click(screen.getByRole('option', { name: '45 dB' }));
    expect(changed).toHaveBeenCalledWith('gain', 45);
});

it('shows actual native sources instead of ignored legacy selections and offers the sampled filter width', () => {
    const changed = vi.fn();
    render(<SdrParameterFields device={{ type: 'uhd' }} parameters={parameters}
        value={{ gain: 15, sample_rate: 4000000, antenna_port: 'TX/RX',
            sdr_settings: { clockSource: 'external', timeSource: 'external', bandwidth: 200000 } }}
        onSettingChange={changed} />);
    expect(screen.getByRole('combobox', { name: 'Clock Source' })).toHaveTextContent('internal');
    expect(screen.getByRole('combobox', { name: 'Time Source' })).toHaveTextContent('internal');
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'IF filter bandwidth' }));
    fireEvent.click(screen.getByRole('option', { name: '4 MHz' }));
    expect(changed).toHaveBeenCalledWith('bandwidth', 4000000);
});

it('preserves the effective saved SoapyUHD stage gain when editing a scheduled session', async () => {
    function Session() {
        const [sdr, setSdr] = useState({ id: 'radio', gain: 15, sample_rate: 4000000,
            antenna_port: 'TX/RX', sdr_settings: { gains: { PGA: 45 } } });
        return <SdrSessionFields sdr={sdr} sdrs={[{ id: 'radio', type: 'soapysdrlocal', driver: 'uhd' }]}
            parameters={parameters} isSdrUsedByAnotherSession={() => false}
            onChange={(updates) => setSdr((previous) => ({ ...previous, ...updates }))} />;
    }
    render(<Session />);
    await waitFor(() => expect(screen.getByRole('combobox', { name: /Gain/ })).toHaveTextContent('45 dB'));
    expect(screen.queryByRole('combobox', { name: 'Gain PGA' })).not.toBeInTheDocument();
});

it('shows actual gain mismatches and unavailable AGC without replacing requested state', () => {
    const status = { gain_db: 42, antenna: 'TX/RX', sample_rate: 4000000, bandwidth_hz: 200000,
        agc: null, clock_source: 'internal', time_source: 'internal' };
    render(<ReceiverStatus status={status} device={{ type: 'uhd' }}
        gain={15} sampleRate={4000000} antenna="TX/RX" settings={{}} />);
    const panel = screen.getByLabelText('Hardware readback');
    expect(within(panel).getByText('42 dB (requested: 15)')).toBeInTheDocument();
    expect(within(panel).getByText('200 kHz')).toBeInTheDocument();
    expect(within(panel).getByText('Unavailable')).toBeInTheDocument();
    const initial = reducer(undefined, { type: '@@INIT' });
    const measured = reducer({ ...initial, gain: 15 }, updateSDRConfig({ sdr_id: 'radio', receiver_status: status }));
    expect(measured.gain).toBe(15);
    expect(measured.sdrReceiverById.radio).toEqual(status);
    expect(reducer(measured, updateSDRConfig({ sdr_id: 'radio', receiver_status: null })).sdrReceiverById.radio).toBeNull();
});

describe('sample rate in the hardware readback', () => {
    const lime = { type: 'soapysdrlocal', driver: 'lime' };
    const row = (reported, requested) => {
        render(<ReceiverStatus status={{ sample_rate: reported }} device={lime} sampleRate={requested} settings={{}} />);
        return within(screen.getByLabelText('Hardware readback')).getByText('Sample Rate').nextSibling.textContent;
    };

    it('does not warn about a rate a fraction of a hertz off the request', () => {
        // What a LimeSDR Mini reports for a request of 2000000.
        expect(row(1999999.9925494194, 2000000)).toBe('1.999999993 MHz');
    });

    it('still warns about a rate the receiver could not make', () => {
        expect(row(7692307.692307692, 8000000)).toBe('7.692307692 MHz (requested: 8000000)');
    });
});

describe('gain stages in the hardware readback', () => {
    const rsp = { type: 'soapysdrlocal', driver: 'sdrplay' };
    const measured = { gain_db: 25, gains: { IFGR: 40, RFGR: 5 }, agc: false };
    const show = (status, device, gain, gains) => {
        render(<ReceiverStatus status={{ ...measured, ...status }} device={device} gain={gain} settings={{ gains }} />);
        const panel = screen.getByLabelText('Hardware readback');
        return (label) => within(panel).queryByText(label)?.nextSibling?.textContent;
    };

    it('compares each chosen stage and not the sum of them', () => {
        const row = show({}, rsp, 30, { IFGR: 30, RFGR: 4 });
        expect(row('Overall gain reduction (dB)')).toBe('25 dB');
        expect(row('IF gain reduction (IFGR)')).toBe('40 dB (requested: 30)');
        expect(row('LNA attenuation state (RFGR)')).toBe('5 (requested: 4)');
    });

    it('compares the overall gain while no stage is chosen', () => {
        const row = show({}, rsp, 30, { IFGR: null, RFGR: null });
        expect(row('Overall gain reduction (dB)')).toBe('25 dB (requested: 30)');
        expect(row('IF gain reduction (IFGR)')).toBe('40 dB');
    });

    it('does not report the gain the AGC picked as a mismatch', () => {
        expect(show({ agc: true }, rsp, 30, {})('Overall gain reduction (dB)')).toBe('25 dB');
        cleanup();
        const row = show({ agc: true }, rsp, 30, { IFGR: 20 });
        expect(row('IF gain reduction (IFGR)')).toBe('40 dB');
    });

    it.each(['soapysdrlocal', 'soapysdrremote'])(
        'compares the manual LNA state while IF AGC is on for %s', (type) => {
            const row = show({ agc: true, gains: { IFGR: 40, RFGR: 8 } },
                { type, driver: 'SDRplay' }, 30, { IFGR: 20, RFGR: 9 });
            expect(row('Overall gain reduction (dB)')).toBe('25 dB');
            expect(row('IF gain reduction (IFGR)')).toBe('40 dB');
            expect(row('LNA attenuation state (RFGR)')).toBe('8 (requested: 9)');
        },
    );

    it('compares a zero LNA state while IF AGC is on', () => {
        const row = show({ agc: true, gains: { IFGR: 40, RFGR: 0 } }, rsp, 30, { RFGR: 1 });
        expect(row('LNA attenuation state (RFGR)')).toBe('0 (requested: 1)');
    });

    it('does not warn when the manual LNA state matches while IF AGC is on', () => {
        const row = show({ agc: true }, rsp, 30, { RFGR: 5 });
        expect(row('LNA attenuation state (RFGR)')).toBe('5');
    });

    it('keeps AGC comparisons unchanged for other drivers', () => {
        const row = show({ agc: true }, { driver: 'other' }, 30, { IFGR: 20, RFGR: 9 });
        expect(row('Gain IFGR')).toBe('40 dB');
        expect(row('Gain RFGR')).toBe('5 dB');
    });

    it('shows a single stage once, and other receivers keep their own names', () => {
        expect(show({ gains: { TUNER: 25 } }, { driver: 'rtlsdr' }, 25, {})('Gain TUNER')).toBeUndefined();
        cleanup();
        const row = show({ gains: { LNA: 10, VGA: 15 } }, { driver: 'hackrf' }, 25, {});
        expect(row('Gain (dB)')).toBe('25 dB');
        expect(row('Gain VGA')).toBe('15 dB');
    });
});
