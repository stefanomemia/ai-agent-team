"""ffmpeg assembly: Ken-Burns scene clips -> concat -> voice (+ optional music) -> burned captions -> 1080x1920 MP4."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from . import config


def _ffmpeg(args: list[str], cwd: Path) -> None:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found on PATH")
    proc = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", *args], cwd=cwd,
                          capture_output=True, text=True, errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-1500:]}")


def scene_clip(image: Path, duration: float, index: int, out: Path) -> Path:
    frames = max(1, round(duration * config.FPS))
    w, h = config.WIDTH, config.HEIGHT
    # Alternate zoom-in / zoom-out and drift so consecutive scenes don't feel identical.
    if index % 2 == 0:
        zoom = f"min(1+0.12*on/{frames},1.12)"
    else:
        zoom = f"max(1.12-0.12*on/{frames},1.0)"
    drift = "iw/2-(iw/zoom/2)" if index % 3 else f"(iw-iw/zoom)*on/{frames}"
    vf = (f"scale={w * 3 // 2}:{h * 3 // 2}:flags=lanczos,"
          f"zoompan=z='{zoom}':x='{drift}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={config.FPS},"
          f"format=yuv420p")
    _ffmpeg(["-loop", "1", "-i", str(image), "-vf", vf, "-frames:v", str(frames),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(config.FPS), str(out)], out.parent)
    return out


def probe_duration(path: Path) -> float:
    exe = shutil.which("ffprobe")
    proc = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return float(proc.stdout.strip() or 0)


def _cover_crop() -> str:
    # Fill 1080x1920 from any aspect ratio: scale up to cover, centre-crop (landscape gameplay -> vertical).
    w, h = config.WIDTH, config.HEIGHT
    return (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},setsar=1,"
            f"fps={config.FPS},format=yuv420p")


def assemble_over_background(background: Path, start_s: float, duration: float, voice: Path, subs: Path, out: Path,
                             music: Path | None = None) -> Path:
    """Narration + captions over a gameplay clip (its own audio muted), looping the clip if it is too short."""
    job = out.parent
    inputs = ["-stream_loop", "-1", "-ss", f"{start_s:.2f}", "-i", str(background.resolve()), "-i", str(voice.resolve())]
    if music is not None:
        inputs += ["-stream_loop", "-1", "-i", str(music.resolve())]
        audio = ("[1:a]volume=1.0[vo];[2:a]volume=0.12[m];"
                 "[vo][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    else:
        audio = "[1:a]anull[a]"
    _ffmpeg([*inputs, "-filter_complex", f"[0:v]{_cover_crop()},ass={subs.name}[v];{audio}",
             "-map", "[v]", "-map", "[a]", "-t", f"{duration:.2f}",
             "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-profile:v", "high", "-pix_fmt", "yuv420p",
             "-r", str(config.FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
             out.name], job)
    return out


def background_frames(background: Path, start_s: float, duration: float, out_dir: Path, n: int = 3) -> list[Path]:
    """Stills from the clip (cropped vertical) to build covers from."""
    total = probe_duration(background)
    frames = []
    for i in range(n):
        t = (start_s + duration * (i + 1) / (n + 1)) % max(total, 1.0)
        path = out_dir / f"bg_frame_{i}.png"
        _ffmpeg(["-ss", f"{t:.2f}", "-i", str(background.resolve()), "-frames:v", "1", "-vf", _cover_crop(),
                 path.name], out_dir)
        frames.append(path)
    return frames


def assemble(images: list[Path], durations: list[float], voice: Path, subs: Path, out: Path,
             music: Path | None = None) -> Path:
    job = out.parent
    clips = [scene_clip(img, dur, i, job / f"clip_{i:02d}.mp4") for i, (img, dur) in enumerate(zip(images, durations))]
    (job / "clips.txt").write_text("".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", "clips.txt", "-c", "copy", "visual.mp4"], job)

    inputs = ["-i", "visual.mp4", "-i", str(voice.resolve())]
    if music is not None:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        # normalize=0: amix otherwise halves the voice; [vo] label must not collide with the video's [v].
        audio = ("[1:a]volume=1.0[vo];[2:a]volume=0.12[m];"
                 "[vo][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    else:
        audio = "[1:a]anull[a]"
    # Subtitle path is relative because the ass filter mangles Windows drive letters.
    _ffmpeg([*inputs, "-filter_complex", f"[0:v]ass={subs.name}[v];{audio}", "-map", "[v]", "-map", "[a]",
             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high", "-pix_fmt", "yuv420p",
             "-r", str(config.FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
             "-shortest", out.name], job)
    for c in [*clips, job / "visual.mp4", job / "clips.txt"]:
        c.unlink(missing_ok=True)
    return out
