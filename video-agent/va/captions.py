"""Word-timed burned-in captions: faster-whisper word timestamps -> ASS subtitle file."""
from __future__ import annotations

import re
from pathlib import Path

from . import config


def _ts(seconds: float) -> str:
    cs = int(round(seconds * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


SUB_FONTS = ["Arial Black", "Impact", "Segoe UI Black", "Verdana"]
SUB_MODES = ["karaoke (word highlight)", "classic"]
# Positions keep text inside TikTok's safe zone (bottom ~400px UI, right ~120px action rail).
SUB_POSITIONS = {"lower third": (2, 560), "middle": (5, 0), "upper": (8, 260)}


def _header(font: str, position: str) -> str:
    alignment, margin_v = SUB_POSITIONS.get(position, SUB_POSITIONS["lower third"])
    # Karaoke: SecondaryColour (white) is the not-yet-spoken colour, PrimaryColour (yellow) fills as each word is said.
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.WIDTH}
PlayResY: {config.HEIGHT}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},92,&H0000E6FF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,3,{alignment},80,140,{margin_v},1
Style: Plain,{font},92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,3,{alignment},80,140,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def word_timings(audio: Path, language: str) -> list[tuple[float, float, str]]:
    from faster_whisper import WhisperModel

    _, _, whisper_lang = config.LANGUAGES[language]
    # CPU int8 keeps the 4 GB GPU free for image generation and is fast enough for 1-2 min clips.
    model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8",
                         download_root=str(config.MODELS_DIR / "whisper"))
    # Feed a 16 kHz float array: faster-whisper's own decoder breaks with PyAV >= 19 (metadata_errors kwarg).
    import numpy as np
    import soundfile as sf

    wav, rate = sf.read(str(audio), dtype="float32", always_2d=True)
    mono = wav.mean(axis=1)
    if rate != 16000:
        n = int(round(len(mono) * 16000 / rate))
        mono = np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono).astype(np.float32)
    segments, _ = model.transcribe(mono, language=whisper_lang, word_timestamps=True, vad_filter=False)
    return [(w.start, w.end, w.word.strip()) for seg in segments for w in (seg.words or []) if w.word.strip()]


def align_to_script(script_text: str, heard: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Script words with Whisper's timing: subtitles show the exact script, never Whisper's mishearings."""
    import difflib

    words = script_text.split()
    if not heard or not words:
        return []
    norm = lambda w: re.sub(r"\W+", "", w.lower())  # noqa: E731
    sm = difflib.SequenceMatcher(a=[norm(w) for w in words], b=[norm(h[2]) for h in heard], autojunk=False)
    times: list[tuple[float, float] | None] = [None] * len(words)
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            times[a + k] = (float(heard[b + k][0]), float(heard[b + k][1]))
    # Unmatched runs: spread evenly between the surrounding matched anchors.
    end_all = float(heard[-1][1])
    i = 0
    while i < len(words):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(words) and times[j] is None:
            j += 1
        left = times[i - 1][1] if i > 0 else float(heard[0][0])
        right = times[j][0] if j < len(words) else end_all
        step = max(0.05, (right - left) / (j - i))
        for k in range(i, j):
            times[k] = (left + (k - i) * step, left + (k - i + 1) * step)
        i = j
    return [(s, e, w) for (s, e), w in zip(times, words)]


def fallback_timings(texts: list[str], durations: list[float]) -> list[tuple[float, float, str]]:
    """Spread each scene's words over its duration, weighted by length (used if Whisper fails)."""
    words_out, t = [], 0.0
    for text, dur in zip(texts, durations):
        words = text.split()
        total = sum(len(w) + 1 for w in words) or 1
        cursor = t
        for w in words:
            span = dur * 0.95 * (len(w) + 1) / total
            words_out.append((cursor, cursor + span, w))
            cursor += span
        t += dur
    return words_out


def _groups(words: list[tuple[float, float, str]], n: int) -> list[list[tuple[float, float, str]]]:
    """Chunks of up to n words that never straddle a sentence end, so no word shows before its sentence starts."""
    groups, current = [], []
    for w in words:
        current.append(w)
        if len(current) == n or w[2].rstrip("\"')»”").endswith((".", "!", "?", "…")):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def write_ass(words: list[tuple[float, float, str]], path: Path, mode: str = SUB_MODES[0],
              font: str = "Arial Black", position: str = "lower third") -> Path:
    lines = [_header(font, position)]
    karaoke = mode.startswith("karaoke")
    groups = _groups(words, config.WORDS_PER_CAPTION)
    for gi, group in enumerate(groups):
        start, end = group[0][0], group[-1][1]
        if gi + 1 < len(groups):
            end = max(end, min(groups[gi + 1][0][0], end + 0.3))
        if karaoke:
            parts, cursor = [], start
            for w_start, w_end, w in group:
                lead = max(0, int(round((w_start - cursor) * 100)))
                dur = max(1, int(round((w_end - max(w_start, cursor)) * 100)))
                if lead:
                    parts.append(f"{{\\k{lead}}}")
                parts.append(f"{{\\kf{dur}}}{_escape(w).upper()} ")
                cursor = max(cursor, w_end)
            text = "".join(parts).rstrip()
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{text}\n")
        else:
            text = " ".join(_escape(w) for _, _, w in group).upper()
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Plain,,0,0,0,,{{\\fad(60,40)}}{text}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path
