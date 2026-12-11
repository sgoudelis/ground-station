// Centralized frontend audio buffering constants (UI playback path)

// Lead applied when a VFO starts (or recovers from an underrun). Incoming
// chunks are scheduled this far ahead of the AudioContext clock, so a main
// thread stall shorter than this stays inaudible. Costs the same amount of
// latency.
export const AUDIO_JITTER_BUFFER_SECONDS = 0.15;

// Allow room for ordinary packet bursts before starting catch-up. Once
// catching up, skip new chunks until scheduled playback approaches the target.
export const AUDIO_MAX_BUFFER_SECONDS = 0.4;
export const AUDIO_CATCHUP_TARGET_SECONDS = 0.2;
