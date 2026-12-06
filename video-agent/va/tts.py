"""Voice-over with Kokoro v1.0 (Apache-2.0) through kokoro-onnx; espeak-ng data ships inside the wheel."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from . import config

_kokoro = None
SAMPLE_GAP_S = 0.12      # breath between scenes
DEFAULT_SPEED = 1.2      # Kokoro at 1.0-1.05 measured ~2.2 words/s on news text: too slow for short-form video
MAX_PAUSE_S = 0.3        # longer silences inside a line are cut down to this
SILENCE_DB = -40.0


def _load():
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        missing = [p.name for p in (config.KOKORO_MODEL, config.KOKORO_VOICES) if not p.exists()]
        if missing:
            raise RuntimeError(f"Kokoro files missing {missing}: run download_models.py")
        _kokoro = Kokoro(str(config.KOKORO_MODEL), str(config.KOKORO_VOICES))
    return _kokoro


def tighten(samples: np.ndarray, rate: int, max_pause_s: float = MAX_PAUSE_S, frame_s: float = 0.02) -> np.ndarray:
    """Trim leading/trailing silence and shorten internal pauses; speech itself is untouched."""
    frame = max(1, int(rate * frame_s))
    n = len(samples) // frame
    if n == 0:
        return samples
    rms = np.sqrt(np.mean(samples[: n * frame].reshape(n, frame).astype(np.float64) ** 2, axis=1))
    loud = 20 * np.log10(np.maximum(rms, 1e-9)) > SILENCE_DB
    if not loud.any():
        return samples
    first, last = int(np.argmax(loud)), int(n - 1 - np.argmax(loud[::-1]))
    keep_quiet = max(1, int(max_pause_s / frame_s))
    pieces, quiet_run = [], 0
    for i in range(first, last + 1):
        quiet_run = 0 if loud[i] else quiet_run + 1
        if quiet_run <= keep_quiet:
            pieces.append(samples[i * frame:(i + 1) * frame])
    tail = samples[(last + 1) * frame:(last + 1) * frame + frame * 2]  # small release so the last word isn't clipped
    return np.concatenate([*pieces, tail])


def synthesize(texts: list[str], language: str, voice: str | None, out_dir: Path, speed: float = DEFAULT_SPEED
               ) -> tuple[Path, list[float]]:
    """Render each scene's narration; returns the joined WAV and per-scene durations (seconds, incl. gap)."""
    kokoro = _load()
    lang, default_voice, _ = config.LANGUAGES[language]
    voice = voice or default_voice
    if voice.startswith("b") and lang == "en-us":
        lang = "en-gb"  # British voices (bf_/bm_) need British phonemes
    chunks, durations, rate = [], [], 24000
    for text in texts:
        samples, rate = kokoro.create(text, voice=voice, speed=speed, lang=lang)
        samples = tighten(samples, rate)
        gap = np.zeros(int(rate * SAMPLE_GAP_S), dtype=samples.dtype)
        chunks.extend([samples, gap])
        durations.append((len(samples) + len(gap)) / rate)
    path = out_dir / "voice.wav"
    sf.write(path, np.concatenate(chunks), rate)
    return path, durations
