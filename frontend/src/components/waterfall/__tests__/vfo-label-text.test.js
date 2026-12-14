import { describe, expect, it } from 'vitest';
import { canvasDrawingUtils } from '../vfo-marker/vfo-utils.js';

// Draws a label on a canvas context that records the text and the arcs it is given.
function draw(decoderInfo, ...rest) {
    const drawn = { texts: [], arcs: 0 };
    const ctx = new Proxy({}, {
        get(target, key) {
            if (key === 'measureText') return () => ({ width: 10 });
            if (key === 'fillText') return (text) => { drawn.texts.push(text); };
            if (key === 'arc') return () => { drawn.arcs += 1; };
            return key in target ? target[key] : () => {};
        },
        set(target, key, value) {
            target[key] = value;
            return true;
        },
    });
    canvasDrawingUtils.drawVFOLabel(ctx, 100, 'VFO1', '#ff0000', 'ff', false, false, decoderInfo, ...rest);
    return drawn;
}

describe('VFO label', () => {
    it('shows the LoRa settings of a LoRa decoder', () => {
        const info = { spreading_factor: 7, bandwidth_khz: 125, coding_rate: 5 };

        expect(draw({ decoder_type: 'lora', status: 'listening', info }).texts)
            .toContain('LISTENING | SF7 BW125 CR5');
    });

    it('shows type, status, mode and progress for a decoder without its own format', () => {
        const decoder = { decoder_type: 'sstv', status: 'decoding', progress: 41.6, info: { mode: 'Robot 36' } };

        expect(draw(decoder).texts).toContain('SSTV | decoding | Robot 36 | 42%');
    });

    it('shows the language and the translation of a transcription', () => {
        const info = { language: 'en', translate_to: 'de', provider: 'Example' };

        expect(draw({ decoder_type: 'transcription', status: 'transcribing', info }).texts)
            .toContain('TRANSCRIBING | EN → DE');
    });

    it('shows the GNSS summary with the verified satellite count', () => {
        const decoder = { decoder_type: 'gnss', status: 'tracking', info: {} };

        expect(draw(decoder, false, null, 7).texts).toContain('TRACKING | SAT 7');
    });

    it('takes the streaming flag right after the decoder', () => {
        expect(draw(null, true).arcs).toBe(2);
        expect(draw(null, false).arcs).toBe(0);
    });
});
