const WINDOW_MS = 5000;

export function createFftRateMeter() {
    const startedAt = performance.now();
    const arrivals = [];
    let bins = 0;

    function discardExpired(now) {
        const cutoff = now - WINDOW_MS;
        while (arrivals.length && arrivals[0].time <= cutoff) {
            bins -= arrivals.shift().size;
        }
    }

    return {
        record(size) {
            const now = performance.now();
            discardExpired(now);
            arrivals.push({ time: now, size });
            bins += size;
        },
        read(now) {
            discardExpired(now);
            const seconds = Math.min(WINDOW_MS, now - startedAt) / 1000;
            return {
                fftUpdatesPerSecond: seconds > 0 ? Number((arrivals.length / seconds).toFixed(1)) : 0,
                binsPerSecond: seconds > 0 ? bins / seconds : 0,
                totalUpdates: arrivals.length,
                timeElapsed: seconds,
            };
        },
    };
}
