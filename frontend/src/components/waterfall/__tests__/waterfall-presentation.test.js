import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

const makeContext = () => ({
    drawImage: vi.fn(),
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    putImageData: vi.fn(),
    setLineDash: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    fillText: vi.fn(),
    createImageData: (width, height) => ({
        width,
        height,
        data: new Uint8ClampedArray(width * height * 4),
    }),
});

class FakeOffscreenCanvas {
    constructor(width, height) {
        this.width = width;
        this.height = height;
        this.ctx = makeContext();
    }
    getContext() { return this.ctx; }
}

const makeCanvas = (ctx = makeContext()) => ({
    width: 4,
    height: 4,
    getContext: () => ctx,
    convertToBlob: () => Promise.resolve(new Blob()),
});

describe('waterfall presentation and retained FFT display', () => {
    it('clips ring composition and restores history on reattach and capture', async () => {
        const displayCtx = {
            drawImage: vi.fn(),
            fillRect: vi.fn(),
        };
        const workerScope = { postMessage: vi.fn() };
        vi.stubGlobal('self', workerScope);
        vi.stubGlobal('OffscreenCanvas', FakeOffscreenCanvas);
        vi.resetModules();
        await import('../waterfall-worker.js');

        const waterfallCanvas = makeCanvas(displayCtx);
        const initialBandscopeCtx = makeContext();
        const initialDbAxisCtx = makeContext();
        const send = (data) => workerScope.onmessage({ data });
        const dateNow = vi.spyOn(Date, 'now').mockReturnValue(1000);
        try {
            send({
                cmd: 'initCanvas',
                waterfallCanvas,
                bandscopeCanvas: makeCanvas(initialBandscopeCtx),
                dBAxisCanvas: makeCanvas(initialDbAxisCtx),
                waterfallLeftMarginCanvas: makeCanvas(),
                config: { width: 4, height: 4, showRotatorDottedLines: false },
            });
            send({ cmd: 'updateFFTData', fft: new Float32Array([1, 2, 3, 4]), immediate: true });
            expect(initialBandscopeCtx.fill).toHaveBeenCalled();
            expect(initialDbAxisCtx.fillText).toHaveBeenCalled();
            send({ cmd: 'stop' });
            displayCtx.drawImage.mockClear();

            send({ cmd: 'setVisibleWaterfallHeight', height: 2 });
            expect(displayCtx.drawImage.mock.calls.map((call) => call.slice(1))).toEqual([
                [0, 3, 4, 1, 0, 0, 4, 1],
                [0, 0, 4, 1, 0, 1, 4, 1],
            ]);

            displayCtx.drawImage.mockClear();
            send({ cmd: 'captureWaterfallCanvas' });
            expect(displayCtx.drawImage.mock.calls.map((call) => call.slice(1))).toEqual([
                [0, 3, 4, 1, 0, 0, 4, 1],
                [0, 0, 4, 3, 0, 1, 4, 3],
            ]);

            // A new page mounts a fresh display canvas. The worker should
            // present retained ring rows and redraw the bandscope/axis before
            // another FFT frame arrives.
            const reattachedCtx = { drawImage: vi.fn(), fillRect: vi.fn() };
            const bandscopeCtx = makeContext();
            const dBAxisCtx = makeContext();
            send({
                cmd: 'initCanvas',
                waterfallCanvas: makeCanvas(reattachedCtx),
                bandscopeCanvas: makeCanvas(bandscopeCtx),
                dBAxisCanvas: makeCanvas(dBAxisCtx),
                waterfallLeftMarginCanvas: makeCanvas(),
                config: { width: 4, height: 4, showRotatorDottedLines: false, bandscopeRateLimitEnabled: true },
            });
            expect(reattachedCtx.drawImage.mock.calls.map((call) => call.slice(1))).toEqual([
                [0, 3, 4, 1, 0, 0, 4, 1],
                [0, 0, 4, 1, 0, 1, 4, 1],
            ]);
            expect(bandscopeCtx.stroke).toHaveBeenCalled();
            expect(bandscopeCtx.fill).toHaveBeenCalled();
            expect(dBAxisCtx.fillText).toHaveBeenCalledWith(expect.stringContaining('dB'), expect.any(Number), expect.any(Number));

            // A quick remount must repaint even within the bandscope rate limit.
            const nextBandscopeCtx = makeContext();
            const nextDbAxisCtx = makeContext();
            send({
                cmd: 'initCanvas',
                waterfallCanvas: makeCanvas(),
                bandscopeCanvas: makeCanvas(nextBandscopeCtx),
                dBAxisCanvas: makeCanvas(nextDbAxisCtx),
                waterfallLeftMarginCanvas: makeCanvas(),
                config: { width: 4, height: 4, showRotatorDottedLines: false, bandscopeRateLimitEnabled: true },
            });
            expect(nextBandscopeCtx.fill).toHaveBeenCalled();
            expect(nextDbAxisCtx.fillText).toHaveBeenCalled();
        } finally {
            send({ cmd: 'stopMonitoring' });
            send({ cmd: 'detachCanvases' });
            dateNow.mockRestore();
        }
    });

    it('keeps the target cadence when canvas drawing takes part of the interval', async () => {
        // Model synchronous canvas work without advancing other callbacks
        // reentrantly: the browser cannot execute a timer until drawing returns.
        let now = 0;
        let nextTimerId = 0;
        let drawCost = 70;
        const timers = new Map();
        vi.stubGlobal('setTimeout', (callback, delay) => {
            const id = ++nextTimerId;
            timers.set(id, { callback, due: now + delay });
            return id;
        });
        vi.stubGlobal('clearTimeout', (id) => timers.delete(id));
        vi.stubGlobal('setInterval', vi.fn());
        vi.stubGlobal('clearInterval', vi.fn());

        const drawTimes = [];
        const displayCtx = makeContext();
        displayCtx.drawImage.mockImplementation(() => {
            drawTimes.push(now);
            now += drawCost;
        });
        const workerScope = { postMessage: vi.fn() };
        vi.stubGlobal('self', workerScope);
        vi.stubGlobal('OffscreenCanvas', FakeOffscreenCanvas);
        vi.resetModules();
        await import('../waterfall-worker.js');
        const send = (data) => workerScope.onmessage({ data });
        const nextTick = () => {
            expect(timers.size).toBe(1);
            const [id, timer] = timers.entries().next().value;
            timers.delete(id);
            now = Math.max(now, timer.due);
            timer.callback();
        };
        const receiveFrame = () => send({
            cmd: 'updateFFTData', fft: new Float32Array([1, 2, 3, 4]), immediate: true,
        });

        try {
            send({
                cmd: 'initCanvas',
                waterfallCanvas: makeCanvas(displayCtx),
                bandscopeCanvas: makeCanvas(),
                dBAxisCanvas: makeCanvas(),
                waterfallLeftMarginCanvas: makeCanvas(),
                config: { width: 4, height: 4, showRotatorDottedLines: false },
            });
            // A one-row viewport makes each presentation a single canvas copy.
            send({ cmd: 'setVisibleWaterfallHeight', height: 1 });
            drawTimes.length = 0;
            now = 0;
            send({ cmd: 'start', fps: 10 });
            for (let frame = 0; frame < 3; frame++) {
                receiveFrame();
                nextTick();
            }
            expect(drawTimes).toEqual([100, 200, 300]);

            // A slow frame must leave only one cancellable future callback.
            drawCost = 250;
            receiveFrame();
            nextTick();
            expect(timers.size).toBe(1);
            const completedAt = now;
            nextTick();
            expect(now).toBeGreaterThanOrEqual(completedAt);
            expect(drawTimes).toHaveLength(4); // No dirty row: no redundant redraw.
            expect(timers.size).toBe(1);

            send({ cmd: 'stop' });
            expect(timers.size).toBe(0);
            send({ cmd: 'start', fps: 10 });
            send({ cmd: 'updateFPS', fps: 20 });
            expect(timers.size).toBe(1);
            expect([...timers.values()][0].due).toBe(now + 50);
        } finally {
            send({ cmd: 'stop' });
            send({ cmd: 'stopMonitoring' });
            send({ cmd: 'detachCanvases' });
        }
    });

});
