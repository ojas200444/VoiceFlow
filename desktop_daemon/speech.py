"""Did anyone actually say something? Decided on this computer, before anything is sent.

Speech models tend to make something up when they're given silence, so silence is never sent.
"""
from __future__ import annotations

import numpy as np

FRAME = 0.02          # seconds
QUIET = 45.0          # below this level (16-bit scale, voice frequencies only) nobody is talking
ABOVE_NOISE = 2.5     # a voice stands out this much from the room's own noise
SHORTEST = 0.10       # a key click is shorter than this, the shortest word is longer


def speech_seconds(samples: np.ndarray, rate: int = 16000) -> float:
    """Seconds of voice in 16-bit mono audio; 0.0 when it's silence, hum, a fan or key clicks."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    n = int(rate * FRAME)
    frames = x.size // n
    if frames < 5:
        return 0.0
    spectrum = np.abs(np.fft.rfft(x[: frames * n].reshape(frames, n), axis=1))
    lo, hi = int(200 * FRAME), int(4000 * FRAME)
    level = np.sqrt(2 * (spectrum[:, lo:hi] ** 2).sum(axis=1)) / n   # loudness in the voice range
    noise = float(np.percentile(level, 20))
    if np.median(level) > 400 and np.percentile(level, 90) > 1.6 * np.percentile(level, 10):
        noise = 0.0     # loud all the way through but going up and down: talking without a pause
    voiced = level > max(QUIET, noise * ABOVE_NOISE)
    # bridge the tiny gaps inside words, then keep only stretches long enough to be a sound of speech
    total, run, gap = 0, 0, 0
    need = round(SHORTEST / FRAME)
    for v in [*voiced.tolist(), False, False, False]:
        if v:
            run, gap = run + 1 + (gap if run else 0), 0
        elif run:
            gap += 1
            if gap > 2:
                total += run if run >= need else 0
                run = gap = 0
    return round(total * FRAME, 2)
