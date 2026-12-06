"""Cover/thumbnail variants: sharpest scene images + bold hook text inside TikTok's UI safe zone.

The Content Posting API has no cover-image upload (only video_cover_timestamp_ms), so the chosen cover is
prepended to the video as a short still and the cover timestamp points at it.
"""
from __future__ import annotations

import subprocess
import shutil
import textwrap
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import config

# TikTok overlays: status/search bar at the top, caption + buttons at the bottom, action rail on the right.
SAFE_TOP, SAFE_BOTTOM, SAFE_RIGHT, SAFE_LEFT = 150, 400, 120, 60
FONTS = {
    "Arial Black": "C:/Windows/Fonts/ariblk.ttf",
    "Impact": "C:/Windows/Fonts/impact.ttf",
    "Segoe UI Black": "C:/Windows/Fonts/seguibl.ttf",
    "Verdana Bold": "C:/Windows/Fonts/verdanab.ttf",
}
COVER_STILL_S = 0.3
COVER_TIMESTAMP_MS = 100

VARIANTS = [
    # (vertical anchor 0..1 within safe zone, text fill, highlight box colour or None)
    (0.12, (255, 255, 255), (230, 30, 70)),
    (0.50, (255, 230, 0), None),
    (0.85, (255, 255, 255), (20, 20, 20)),
]


def _sharpness(path: Path) -> float:
    g = np.asarray(Image.open(path).convert("L").resize((288, 512)), dtype=np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var() + g.std() * 2)  # detail + contrast


def _stroke(size: int) -> int:
    return max(4, size // 14)


def _fit_font(draw: ImageDraw.ImageDraw, text: str, font_path: str, max_w: int, max_h: int) -> tuple[ImageFont.FreeTypeFont, str]:
    for size in range(150, 50, -6):
        font = ImageFont.truetype(font_path, size)
        for width in range(8, 30, 2):
            wrapped = textwrap.fill(text, width=width)
            box = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=size // 6, align="center",
                                          stroke_width=_stroke(size))
            if box[2] - box[0] <= max_w and box[3] - box[1] <= max_h and wrapped.count("\n") <= 2:
                return font, wrapped
    return ImageFont.truetype(font_path, 54), textwrap.fill(text, width=18)


def make_covers(images: list[Path], text: str, out_dir: Path, font: str = "Arial Black") -> list[Path]:
    font_path = FONTS.get(font, FONTS["Arial Black"])
    ranked = sorted(images, key=_sharpness, reverse=True)
    text = (text or "").upper().strip()
    covers = []
    for n, (anchor, fill, box_colour) in enumerate(VARIANTS):
        src = ranked[n % len(ranked)]
        img = Image.open(src).convert("RGB").resize((config.WIDTH, config.HEIGHT), Image.LANCZOS)
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=60))
        draw = ImageDraw.Draw(img, "RGBA")
        safe_w = config.WIDTH - SAFE_LEFT - SAFE_RIGHT
        safe_h = config.HEIGHT - SAFE_TOP - SAFE_BOTTOM
        if text:
            pad = 28
            # Fit inside safe zone minus the highlight-box padding so the box never pokes past the margins.
            fnt, wrapped = _fit_font(draw, text, font_path, safe_w - 2 * pad, int(safe_h * 0.35))
            spacing, stroke = int(fnt.size) // 6, _stroke(int(fnt.size))
            # stroke_width must match the draw call: Pillow widens line spacing by the stroke.
            bbox = draw.multiline_textbbox((0, 0), wrapped, font=fnt, spacing=spacing, align="center",
                                           stroke_width=stroke)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            x = SAFE_LEFT + (safe_w - tw) // 2 - bbox[0]
            y = SAFE_TOP + int((safe_h - th) * anchor) - bbox[1]
            if box_colour:
                draw.rounded_rectangle((x + bbox[0] - pad, y + bbox[1] - pad, x + bbox[2] + pad, y + bbox[3] + pad),
                                       radius=24, fill=(*box_colour, 225))
            draw.multiline_text((x, y), wrapped, font=fnt, fill=fill, spacing=spacing, align="center",
                                stroke_width=stroke, stroke_fill=(0, 0, 0))
        path = out_dir / f"cover_{n + 1}.png"
        img.save(path, optimize=True)
        covers.append(path)
    return covers


def apply_cover(video: Path, cover: Path, out: Path) -> Path:
    """Prepend the cover as a short still (re-encode once) so it can be the post's cover frame."""
    exe = shutil.which("ffmpeg")
    fc = (f"[0:v]scale={config.WIDTH}:{config.HEIGHT},setsar=1,fps={config.FPS},format=yuv420p[c];"
          f"[1:v]setsar=1,format=yuv420p[v];"
          f"anullsrc=r=48000:cl=stereo,atrim=0:{COVER_STILL_S}[s];"
          f"[c][s][v][1:a]concat=n=2:v=1:a=1[ov][oa]")
    proc = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(config.FPS), "-loop", "1", "-t", str(COVER_STILL_S), "-i", str(cover),
         "-i", str(video), "-filter_complex", fc, "-map", "[ov]", "-map", "[oa]", "-c:v", "libx264", "-preset",
         # veryfast at crf 18: ~3x quicker than medium for a GUI click; TikTok re-encodes uploads anyway.
         "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(config.FPS), "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg cover failed: {proc.stderr[-800:]}")
    return out
