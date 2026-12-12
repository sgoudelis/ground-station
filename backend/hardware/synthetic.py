# Copyright (c) 2026 Efstratios Goudelis

"""Deterministic virtual receiver used by the app and streaming tests."""

import math

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

SYNTHETIC_SDR_ID = "synthetic-sdr"
SYNTHETIC_SAMPLE_RATES = [
    48_000,
    96_000,
    192_000,
    500_000,
    1_000_000,
    2_048_000,
    2_400_000,
    5_000_000,
    10_000_000,
]


def synthetic_device() -> dict:
    return {
        "id": SYNTHETIC_SDR_ID,
        "name": "Synthetic SDR",
        "type": "synthetic",
        "driver": "synthetic",
        "serial": None,
        "host": None,
        "port": None,
        "antenna_labels": {},
        # Saved hardware and the tuning UI express these limits in MHz.
        "frequency_min": 0,
        "frequency_max": 6000,
    }


class SyntheticOptions(BaseModel):
    """Optional test controls, supplied under sdr_settings.synthetic.

    Zero disables each periodic fault and the finite-stream limits. Real-time
    pacing is enabled for the app; tests can disable it to exercise backpressure.
    """

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    seed: int = Field(default=0, ge=0, le=2**32 - 1)
    tone_frequency_hz: float = Field(default=100_010_000, ge=0, le=6_000_000_000)
    amplitude: float = Field(default=0.5, ge=0, le=1)
    noise_stddev: float = Field(default=0.01, ge=0, le=1)
    block_size: int = Field(default=0, ge=0, le=1_048_576)
    realtime: bool = True
    gap_every_chunks: int = Field(default=0, ge=0)
    gap_samples: int = Field(default=0, ge=0, le=10_000_000)
    stall_every_chunks: int = Field(default=0, ge=0)
    stall_seconds: float = Field(default=0, ge=0, le=10)
    max_chunks: int = Field(default=0, ge=0)
    error_after_chunks: int = Field(default=0, ge=0)


class SyntheticConfig(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    center_freq: float = Field(default=100_000_000, ge=0, le=6_000_000_000)
    sample_rate: float = Field(default=2_048_000, ge=8000, le=10_000_000)
    gain: float = Field(default=20, ge=0, le=40)
    fft_size: int = Field(default=1024, ge=256, le=65536)
    options: SyntheticOptions = Field(default_factory=SyntheticOptions)


class SyntheticSignal:
    """A fixed RF tone and seeded complex noise, with continuous oscillator phase."""

    def __init__(self, config: dict):
        self.sample_index = 0
        self.phase = 0.0
        self.configure(config)

    def configure(self, config: dict) -> None:
        settings = config.get("sdr_settings") or {}
        if not isinstance(settings, dict):
            raise ValueError("Synthetic SDR settings must be an object")
        candidate = SyntheticConfig.model_validate(
            {
                **config,
                "fft_size": config.get("fft_size") or 1024,
                "options": settings.get("synthetic", {}),
            }
        )
        # Validate the entire update before changing any live signal state.
        previous = getattr(self, "config", None)
        if previous is None or candidate.options.seed != previous.options.seed:
            self.random = np.random.default_rng(candidate.options.seed)
        self.config = candidate

    @property
    def block_size(self) -> int:
        # Round up to a power of two for roughly 15 FFT-friendly chunks per second.
        return int(
            self.config.options.block_size
            or min(
                1_048_576,
                max(self.config.fft_size, 2 ** math.ceil(math.log2(self.config.sample_rate / 15))),
            )
        )

    def read(self, count: int | None = None) -> np.ndarray:
        count = self.block_size if count is None else count
        if not 0 <= count <= 1_048_576:
            raise ValueError("Synthetic read size must be between 0 and 1048576 samples")
        config = self.config
        offset = config.options.tone_frequency_hz - config.center_freq
        step = 2 * math.pi * offset / config.sample_rate
        samples = np.zeros(count, dtype=np.complex64)
        # An emitter outside the tuned passband must not alias into the receiver.
        if abs(offset) < config.sample_rate / 2:
            angles = self.phase + step * np.arange(count, dtype=np.float64)
            samples.real = np.cos(angles) * config.options.amplitude
            samples.imag = np.sin(angles) * config.options.amplitude
        noise = self.random.standard_normal((count, 2), dtype=np.float32)
        samples += noise.view(np.complex64).reshape(-1) * config.options.noise_stddev
        samples *= 10 ** ((config.gain - 20) / 20)
        self.phase = (self.phase + step * count) % (2 * math.pi)
        self.sample_index += count
        return samples

    def skip(self, count: int) -> None:
        # Advance noise as well as phase so injected loss preserves the exact
        # signal a reference receiver would have captured without that loss.
        while count > 0:
            skipped = min(count, 1_048_576)
            self.read(skipped)
            count -= skipped
