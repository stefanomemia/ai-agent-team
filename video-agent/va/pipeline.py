"""Idea/script -> images -> voice -> captions -> MP4 -> cover variants, with per-stage timings in meta.json."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from . import assemble, captions, config, images, thumbnail, tts
from .script_writer import Script, write_script

Progress = Callable[[str], None]


def _full_speed() -> None:
    """Opt this process out of Windows EcoQoS throttling.

    Renders launched from a background/minimised parent (Task Scheduler, a hidden console) were measured 2-5x slower on
    the CPU stages (voice 167 s vs 35 s) because Windows ran them as efficiency-mode work.
    """
    import ctypes
    import sys
    if sys.platform != "win32":
        return

    class _State(ctypes.Structure):
        _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]

    state = _State(1, 0x1, 0x0)  # PROCESS_POWER_THROTTLING_EXECUTION_SPEED controlled, and switched off
    k32 = ctypes.windll.kernel32
    k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state))
    k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00000020)  # NORMAL_PRIORITY_CLASS


def backgrounds() -> list[Path]:
    return sorted(p for p in config.BACKGROUNDS_DIR.iterdir() if p.suffix.lower() in config.BACKGROUND_EXTS)


def new_job_dir() -> Path:
    job = config.OUTPUT_DIR / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    job.mkdir(parents=True)
    return job


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def render(script: Script, voice: str | None = None, seed: int = 0, music: Path | None = None,
           progress: Progress = print, idea: str = "", variant_of: str | None = None,
           sub_mode: str = captions.SUB_MODES[0], sub_font: str = "Arial Black", sub_position: str = "lower third",
           topic: dict | None = None, background: Path | None = None, speed: float = tts.DEFAULT_SPEED) -> Path:
    _full_speed()
    unsupported = script.unsupported_claims()
    if unsupported:
        raise ValueError("News safety: these claims lack 2 supporting sources, edit or remove them first:\n- "
                         + "\n- ".join(unsupported))
    job = new_job_dir()
    timings: dict[str, float] = {}
    (job / "script.json").write_text(script.to_json(), encoding="utf-8")

    def stage(name: str, fn):
        progress(f"{name}...")
        t0 = time.perf_counter()
        result = fn()
        timings[name] = round(time.perf_counter() - t0, 1)
        progress(f"{name} done in {timings[name]}s")
        return result

    texts = [s.narration for s in script.scenes]
    imgs: list[Path] = []
    if background is None:
        imgs = stage("images", lambda: images.generate([s.image_prompt for s in script.scenes], job, seed=seed))
        images.unload()
    voice_wav, durations = stage("voice", lambda: tts.synthesize(texts, script.language, voice, job, speed=speed))

    def build_subs():
        try:
            heard = captions.word_timings(voice_wav, script.language)
            if len(heard) < len(script.full_narration().split()) * 0.6:
                raise RuntimeError("whisper returned too few words")
            words = captions.align_to_script(script.full_narration(), heard)
        except Exception as exc:  # captions must not sink the render
            progress(f"whisper timing failed ({exc}); using proportional timing")
            words = captions.fallback_timings(texts, durations)
        return captions.write_ass(words, job / "subs.ass", mode=sub_mode, font=sub_font, position=sub_position)

    subs = stage("captions", build_subs)
    bg_start = 0.0
    if background is None:
        video = stage("assembly", lambda: assemble.assemble(imgs, durations, voice_wav, subs, job / "video.mp4", music))
    else:
        import random
        total = assemble.probe_duration(background)
        # Random start so videos cut from the same recording don't open on the same frames.
        bg_start = random.Random(seed).uniform(0, max(0.0, total - sum(durations))) if total else 0.0
        video = stage("assembly", lambda: assemble.assemble_over_background(
            background, bg_start, sum(durations), voice_wav, subs, job / "video.mp4", music))
        imgs = assemble.background_frames(background, bg_start, sum(durations), job)
    covers = stage("covers", lambda: thumbnail.make_covers(imgs, script.cover_text or script.hook, job,
                                                          font=sub_font if sub_font in thumbnail.FONTS else "Arial Black"))

    meta = {
        "job": job.name, "idea": idea, "title": script.title, "caption": script.post_caption(),
        "hashtags": script.hashtags, "language": script.language, "voice": voice or config.LANGUAGES[script.language][1], "seed": seed,
        "variant_of": variant_of, "duration_s": round(sum(durations), 1), "timings_s": timings,
        "video": "video.mp4", "sha256": sha256(video), "approved": False, "ai_generated": True,
        "covers": [c.name for c in covers], "cover": None, "cover_text": script.cover_text,
        "subtitles": {"mode": sub_mode, "font": sub_font, "position": sub_position},
        "background": ({"file": background.name, "start_s": round(bg_start, 1)} if background else None),
        "voice_speed": speed,
        "risk": (topic or {}).get("risk", script.risk), "sources": script.sources,
        "claims": [asdict(c) for c in script.claims],
        "topic_key": (topic or {}).get("key"), "fresh_until": (topic or {}).get("fresh_until"),
        "models": {"script": f"{config.SCRIPT_PROVIDER}/{config.SCRIPT_MODEL}", "image": config.IMAGE_MODEL,
                   "voice": "kokoro-v1.0", "captions": f"faster-whisper-{config.WHISPER_MODEL}"},
    }
    save_meta(job, meta)
    progress(f"done: {video} ({meta['duration_s']}s video, timings {timings})")
    return video


def choose_cover(job: Path, cover_name: str) -> Path:
    """Bake the chosen cover in as the first frames; the published file becomes final.mp4."""
    meta = load_meta(job)
    if cover_name not in meta["covers"]:
        raise ValueError("unknown cover")
    out = thumbnail.apply_cover(job / "video.mp4", job / cover_name, job / "final.mp4")
    meta.update(cover=cover_name, video="final.mp4", sha256=sha256(out), approved=False)
    save_meta(job, meta)
    return out


def make(idea: str, seconds: int = 65, language: str = "English", voice: str | None = None, seed: int = 0,
         music: Path | None = None, progress: Progress = print, topic: dict | None = None,
         sources: list[dict] | None = None, style: str = "explainer", **render_opts) -> Path:
    t0 = time.perf_counter()
    progress("script...")
    kwargs = dict(seconds=seconds, language=language, sources=sources,
                  trending_tags=(topic or {}).get("hashtags"), risk=(topic or {}).get("risk", "low"), style=style)
    script = write_script(idea, **kwargs)
    unsupported = script.unsupported_claims()
    if unsupported:  # one self-correction pass; render() still blocks anything that survives it
        progress(f"news safety: rewriting without {len(unsupported)} single-source claim(s)")
        script = write_script(idea, drop_claims=unsupported, **kwargs)
    progress(f"script done in {time.perf_counter() - t0:.1f}s")
    video = render(script, voice=voice, seed=seed, music=music, progress=progress, idea=idea, topic=topic, **render_opts)
    meta = load_meta(video.parent)
    meta["timings_s"] = {"script": round(time.perf_counter() - t0 - sum(meta["timings_s"].values()), 1),
                         **meta["timings_s"]}
    save_meta(video.parent, meta)
    return video


def load_meta(job: Path) -> dict:
    return json.loads((job / "meta.json").read_text(encoding="utf-8"))


def save_meta(job: Path, meta: dict) -> None:
    (job / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
