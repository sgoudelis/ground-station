import { describe, expect, it } from 'vitest';
import {
    carriedSdrGain, formatSdrGain, getSdrBandwidthOptions, getSdrCaptureBandwidth, getSdrSetting,
    isSameSdrRate, isSdrBandwidthUnavailable, normalizeSdrGain, setSdrSetting,
} from './sdr-parameters.js';

const capabilities = {
    gain_elements: { rx: ['PGA'] }, gain_ranges: { rx: { PGA: { min: 0, max: 76, step: 1 } } },
    bandwidths: { rx: [200000, 56000000] },
    bandwidth_ranges: { rx: [{ min: 200000, max: 56000000, step: 0 }] },
};
const soapy = { type: 'soapysdrlocal', driver: 'uhd' };
const native = { type: 'uhd' };

describe('UHD receiver configuration', () => {
    it('offers useful widths within UHD ranges and validates saved intermediate widths', () => {
        expect(getSdrBandwidthOptions(soapy, capabilities, 4000000)).toContain(4000000);
        const sdr = { sample_rate: 4000000, sdr_settings: { bandwidth: 3750000 } };
        expect(isSdrBandwidthUnavailable(sdr, soapy, { capabilities })).toBe(false);
        expect(getSdrCaptureBandwidth({ ...sdr, sdr_settings: { bandwidth: 'auto' } }, soapy, { capabilities }))
            .toBe(4000000);
        expect(isSdrBandwidthUnavailable({ ...sdr, sdr_settings: { bandwidth: 100000 } }, soapy, { capabilities }))
            .toBe(true);
    });

    it('keeps formerly ignored native settings inactive until explicitly selected', () => {
        const settings = { clockSource: 'external', timeSource: 'external', bandwidth: 200000 };
        expect(getSdrSetting(native, settings, 'clockSource')).toBeUndefined();
        expect(getSdrCaptureBandwidth({ sample_rate: 4000000, sdr_settings: settings }, native, { capabilities }))
            .toBe(4000000);
        const edited = setSdrSetting(native, settings, 'clockSource', 'external');
        expect(edited.uhd).toEqual({ clockSource: 'external' });
        expect(getSdrSetting(native, edited, 'timeSource')).toBeUndefined();
        expect(getSdrSetting(soapy, settings, 'clockSource')).toBe('external');
    });

    it('preserves the effective old SoapyUHD PGA gain while consolidating the control', () => {
        const saved = { gain: 15, sdr_settings: { gains: { PGA: 45 }, clockSource: 'internal' } };
        const normalized = normalizeSdrGain(soapy, capabilities, saved);
        expect(normalized).toEqual({ gain: 45, sdr_settings: { gains: {}, clockSource: 'internal' } });
        expect(saved.sdr_settings.gains.PGA).toBe(45);
        expect(normalizeSdrGain(soapy, capabilities, normalized)).toBe(normalized);
        expect(normalizeSdrGain(soapy, capabilities, saved, false).gain).toBe(15);
        expect(normalizeSdrGain(native, capabilities, saved).gain).toBe(15);
    });

    it('preserves zero gain and leaves multi-stage SDRs unchanged', () => {
        const saved = { gain: 15, sdr_settings: { gains: { PGA: 0 } } };
        expect(normalizeSdrGain(soapy, capabilities, saved).gain).toBe(0);
        expect(normalizeSdrGain({ type: 'soapysdrlocal', driver: 'sdrplay' }, capabilities, saved)).toBe(saved);
    });
});

describe('carriedSdrGain', () => {
    it.each([
        ['a value the receiver does not offer', 40, [0, 1, 2, 8], 'none'],
        ['a value between the steps of another receiver', 7.7, [0, 7, 8], 'none'],
        ['a value the receiver offers', 8, [0, 1, 2, 8], 8],
        ['zero', 0, [0, 20], 0],
        ['no choice', 'none', [0, 20], 'none'],
        ['a receiver that lists no gains', 40, [], 40],
        ['a receiver whose list is missing', 40, undefined, 40],
    ])('%s', (_name, gain, offered, kept) => {
        expect(carriedSdrGain(gain, offered)).toBe(kept);
    });
});

describe('formatSdrGain', () => {
    const hf = { type: 'airspyhf' };

    it.each([
        [hf, 0, ' ', '0 dB att.'],
        [hf, 8, ' ', '48 dB att.'],
        [hf, 8, '', '48dB att.'],
        [hf, '?', '', '?dB'],
        [{ type: 'rtlsdrusbv3' }, 8, ' ', '8 dB'],
        [undefined, 8, '', '8dB'],
    ])('formats %j gain %j', (device, gain, space, text) => {
        expect(formatSdrGain(device, gain, space)).toBe(text);
    });
});

describe('isSameSdrRate', () => {
    // The first five were read back from a LimeSDR Mini after requesting the second value.
    it.each([
        [99999.99874516537, 100000],
        [499999.9858831104, 500000],
        [1999999.9925494194, 2000000],
        [16999999.68210856, 17000000],
        [30719999.73720974, 30720000],
        [2500000, 2500000],
        [2000000.5, '2000000'],
    ])('takes %j as the requested %j', (reported, requested) => {
        expect(isSameSdrRate(reported, requested)).toBe(true);
    });

    it.each([
        [4000000, 2000000],
        [2000000, 4000000],
        [2000003, 2000000],
        [1999997, 2000000],
        [null, 2000000],
        [undefined, 2000000],
        [2000000, 'none'],
        [2000000, undefined],
    ])('tells %j from the requested %j', (reported, requested) => {
        expect(isSameSdrRate(reported, requested)).toBe(false);
    });
});
