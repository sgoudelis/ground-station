import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { act, renderHook } from '@testing-library/react';
import { Provider } from 'react-redux';
import { afterEach, expect, it, vi } from 'vitest';
import { AudioProvider, useAudio } from './audio-provider.jsx';
import {
    AUDIO_CATCHUP_TARGET_SECONDS,
    AUDIO_MAX_BUFFER_SECONDS,
} from './audio-buffer-config.js';

afterEach(() => vi.unstubAllGlobals());

it('lets a burst drain to the catch-up target before scheduling more audio', async () => {
    const context = {
        state: 'running',
        currentTime: 1,
        createGain: () => ({ gain: { value: 0 }, connect() {} }),
        createBuffer: (_channels, frames, rate) => ({
            duration: frames / rate,
            copyToChannel() {},
        }),
        createBufferSource: () => ({ connect() {}, disconnect() {}, start() {}, stop() {} }),
        close() {},
    };
    vi.stubGlobal('AudioContext', function FakeAudioContext() { return context; });
    const vfo = { vfoMuted: {} };
    const store = configureStore({ reducer: { vfo: () => vfo } });
    const wrapper = ({ children }) => (
        <Provider store={store}><AudioProvider>{children}</AudioProvider></Provider>
    );
    const { result } = renderHook(useAudio, { wrapper });
    await act(async () => result.current.initializeAudio());

    const samples = new Float32Array(1024);
    const rate = 44100;
    const chunk = { samples, sample_rate: rate, vfo: { vfo_number: 1 } };
    const sendChunks = (count) => {
        for (let i = 0; i < count; i++) {
            result.current.playAudioSamples(chunk);
        }
    };
    const queued = () => result.current.getAudioBufferLength(1);
    const stats = () => result.current.getAudioState().vfoStats[1];

    sendChunks(6);
    expect(stats().skipped).toBe(0);
    sendChunks(14);
    expect(stats().skipped).toBeGreaterThan(0);
    expect(queued()).toBeLessThanOrEqual(AUDIO_MAX_BUFFER_SECONDS);

    context.currentTime += queued() - AUDIO_CATCHUP_TARGET_SECONDS - 0.01;
    const skipped = stats().skipped;
    sendChunks(1);
    expect(stats().skipped).toBe(skipped + 1);

    context.currentTime += 0.02;
    sendChunks(1);
    expect(stats().skipped).toBe(skipped + 1);
    expect(stats().underruns).toBe(0);
    expect(queued()).toBeCloseTo(AUDIO_CATCHUP_TARGET_SECONDS - 0.01 + samples.length / rate);
});
