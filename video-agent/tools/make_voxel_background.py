"""Procedural first-person voxel parkour run -> vertical MP4 background (original art, no game assets).

A camera sprints and jumps along a generated path of floating blocks at dusk. Everything (world, palette, motion) is
generated here, so the footage is ours to monetize.

  python tools/make_voxel_background.py [--seconds 120] [--seed 1] [--out backgrounds/voxel_parkour_01.mp4]
"""
from __future__ import annotations

import argparse
import math
import random
import shutil
import subprocess
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

RW, RH = 540, 960          # render size; upscaled 2x to 1080x1920
FPS = 30
FOCAL = 430.0
NEAR = 0.15
VIEW = 46.0                # blocks ahead that are drawn
EYE = 1.62
SPEED = 5.2                # blocks per second (sprint)
PITCH = -0.32              # look slightly down at the path

SKY_TOP = np.array([28, 24, 72], np.float32)
SKY_HORIZON = np.array([255, 158, 122], np.float32)
FOG = np.array([236, 150, 140], np.float32)
PALETTE = [(184, 161, 255), (127, 224, 195), (255, 179, 138), (138, 198, 255), (255, 214, 102)]

SEED = 1
SECONDS = 120
_world = None


# ---------------- world ----------------

def build_world(seed: int, length: int):
    """Returns (blocks, path). blocks: list of (x, y, z, rgb). path: platform runs (z0, z1, top_y, centre_x)."""
    rng = random.Random(seed)
    blocks, path = [], []
    z, y, x = 0, 0, 0
    first = True
    while z < length:
        run = rng.randint(3, 6) if first else rng.choice([1, 1, 2, 2, 3, 4])
        first = False
        colour = PALETTE[rng.randrange(len(PALETTE))]
        width = rng.choice([1, 1, 2])
        for dz in range(run):
            for dx in range(width):
                blocks.append((x + dx, y, z + dz, colour))
                for d in range(1, rng.randint(1, 3)):  # a little column underneath for mass
                    blocks.append((x + dx, y - d, z + dz, tuple(int(c * 0.82) for c in colour)))
        path.append((z, z + run, y + 1, x + width / 2))
        gap = rng.choice([2, 2, 3, 3, 4])
        dy = rng.choice([-1, 0, 0, 1]) if gap <= 3 else rng.choice([-1, 0])
        z += run + gap
        y = max(-3, min(4, y + dy))
        x = max(-3, min(3, x + rng.choice([-1, 0, 0, 1])))
    # Scenery: floating clusters away from the path for depth.
    for _ in range(length // 3):
        cz = rng.uniform(0, length)
        cx = rng.choice([-1, 1]) * rng.uniform(7, 18)
        cy = rng.uniform(-6, 9)
        colour = PALETTE[rng.randrange(len(PALETTE))]
        for _ in range(rng.randint(1, 5)):
            blocks.append((int(cx + rng.randint(-1, 1)), int(cy + rng.randint(-1, 1)), int(cz + rng.randint(-1, 1)),
                           tuple(int(c * 0.9) for c in colour)))
    blocks = list({(b[0], b[1], b[2]): b for b in blocks}.values())
    return blocks, path


def _smooth(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def camera_at(path, z: float) -> tuple[float, float]:
    """(x, y) of the eye at depth z: walking on platforms, parabolic jumps across gaps."""
    for i, (z0, z1, top, cx) in enumerate(path):
        if z0 <= z < z1:
            return cx, top + EYE
        nxt = path[i + 1] if i + 1 < len(path) else None
        if nxt and z1 <= z < nxt[0]:
            t = (z - z1) / (nxt[0] - z1)
            y0, y1 = top + EYE, nxt[2] + EYE
            peak = max(y0, y1) + 1.1
            # Quadratic through (0,y0), (0.5,peak-ish), (1,y1)
            y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * (2 * peak - (y0 + y1) / 2) + t * t * y1
            return cx + (nxt[3] - cx) * _smooth(t), y
    last = path[-1]
    return last[3], last[2] + EYE


# ---------------- rendering ----------------

def _project(pts: np.ndarray, cam: np.ndarray, yaw: float, pitch: float) -> np.ndarray:
    d = pts - cam
    cy, sy = math.cos(yaw), math.sin(yaw)
    x = cy * d[:, 0] - sy * d[:, 2]
    z = sy * d[:, 0] + cy * d[:, 2]
    y = d[:, 1]
    cp, sp = math.cos(pitch), math.sin(pitch)
    y2 = cp * y - sp * z
    z2 = sp * y + cp * z
    return np.stack([x, y2, z2], axis=1)


def _clip_near(poly: np.ndarray) -> np.ndarray:
    out = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ain, bin_ = a[2] >= NEAR, b[2] >= NEAR
        if ain:
            out.append(a)
        if ain != bin_:
            t = (NEAR - a[2]) / (b[2] - a[2])
            out.append(a + (b - a) * t)
    return np.array(out) if out else np.empty((0, 3))


def _to_screen(poly: np.ndarray) -> list[tuple[float, float]]:
    return [(RW / 2 + FOCAL * p[0] / p[2], RH / 2 - FOCAL * p[1] / p[2]) for p in poly]


def _sky() -> Image.Image:
    t = np.linspace(0, 1, RH, dtype=np.float32)[:, None] ** 1.4
    rows = SKY_TOP * (1 - t) + SKY_HORIZON * t
    img = np.repeat(rows[:, None, :], RW, axis=1)
    rng = np.random.default_rng(3)  # a few stars high up
    for _ in range(90):
        sx, sy = rng.integers(0, RW), rng.integers(0, RH // 3)
        img[sy, sx] = [255, 245, 230]
    return Image.fromarray(img.astype(np.uint8))


_SKY = None

FACES = {  # name: (corner offsets, shade)
    "top": ([(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)], 1.0),
    "bottom": ([(0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)], 0.45),
    "front": ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], 0.72),   # -z face
    "back": ([(0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1)], 0.6),
    "left": ([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)], 0.82),   # -x face
    "right": ([(1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)], 0.82),
}


def _tint(x: int, y: int, z: int, i: int) -> float:
    h = (x * 73856093) ^ (y * 19349663) ^ (z * 83492791) ^ (i * 2654435761)
    return 0.9 + ((h >> 5) % 1000) / 1000 * 0.16


def render_frame(n: int) -> bytes:
    global _world, _SKY
    if _world is None:
        _world = build_world(SEED, int(SPEED * SECONDS) + 80)
        _SKY = _sky()
    blocks, path = _world
    zc = 2.0 + SPEED * n / FPS
    cx, cy = camera_at(path, zc)
    ax, _ = camera_at(path, zc + 4.0)
    yaw = math.atan2(ax - cx, 4.0) * 0.6
    bob = math.sin(zc * 2 * math.pi / 1.4) * 0.035
    cam = np.array([cx, cy + bob, zc])

    img = _SKY.copy()
    draw = ImageDraw.Draw(img)
    visible = [b for b in blocks if -1.5 < b[2] - zc < VIEW and abs(b[0] - cx) < VIEW]
    visible.sort(key=lambda b: -((b[0] + .5 - cx) ** 2 + (b[1] + .5 - cy) ** 2 + (b[2] + .5 - zc) ** 2))
    for bx, by, bz, colour in visible:
        faces = ["top"] if cam[1] > by + 1 else (["bottom"] if cam[1] < by else [])
        if cam[2] < bz:
            faces.append("front")
        elif cam[2] > bz + 1:
            faces.append("back")
        if cam[0] < bx:
            faces.append("left")
        elif cam[0] > bx + 1:
            faces.append("right")
        dist = math.sqrt((bx + .5 - cx) ** 2 + (by + .5 - cy) ** 2 + (bz + .5 - zc) ** 2)
        fog = min(1.0, max(0.0, (dist - 10) / (VIEW - 10))) ** 1.3
        for face in faces:
            corners, shade = FACES[face]
            base = np.array(colour, np.float32) * shade
            if face == "top" and dist < 22:  # 3x3 tinted tiles up close: reads as a textured block
                for i in range(3):
                    for j in range(3):
                        quad = np.array([(bx + i / 3, by + 1, bz + j / 3), (bx + (i + 1) / 3, by + 1, bz + j / 3),
                                         (bx + (i + 1) / 3, by + 1, bz + (j + 1) / 3), (bx + i / 3, by + 1, bz + (j + 1) / 3)])
                        poly = _clip_near(_project(quad, cam, yaw, PITCH))
                        if len(poly) >= 3:
                            c = np.clip(base * _tint(bx, by, bz, i * 3 + j), 0, 255)
                            c = c * (1 - fog) + FOG * fog
                            draw.polygon(_to_screen(poly), fill=tuple(int(v) for v in c))
            quad = np.array([(bx + ox, by + oy, bz + oz) for ox, oy, oz in corners], dtype=np.float64)
            poly = _clip_near(_project(quad, cam, yaw, PITCH))
            if len(poly) < 3:
                continue
            c = base * (1 - fog) + FOG * fog
            outline = tuple(int(v) for v in (c * 0.62))
            if face == "top" and dist < 22:
                draw.polygon(_to_screen(poly), outline=outline, width=2 if dist < 8 else 1)
            else:
                draw.polygon(_to_screen(poly), fill=tuple(int(v) for v in c), outline=outline,
                             width=2 if dist < 8 else 1)
    return img.tobytes()


def _init(seed: int, seconds: int) -> None:
    global SEED, SECONDS
    SEED, SECONDS = seed, seconds


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "backgrounds" / "voxel_parkour_01.mp4"))
    args = ap.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from va.pipeline import _full_speed
    _full_speed()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = args.seconds * FPS
    ff = subprocess.Popen(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{RW}x{RH}", "-r", str(FPS), "-i", "-", "-vf", "scale=1080:1920:flags=lanczos,format=yuv420p",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-movflags", "+faststart", str(out)],
        stdin=subprocess.PIPE)
    with Pool(processes=max(2, (__import__("os").cpu_count() or 4) - 2), initializer=_init, initargs=(args.seed, args.seconds)) as pool:
        for i, frame in enumerate(pool.imap(render_frame, range(frames), chunksize=6)):
            ff.stdin.write(frame)
            if i % (FPS * 10) == 0:
                print(f"{i / FPS:.0f}s / {args.seconds}s", flush=True)
    ff.stdin.close()
    if ff.wait() != 0:
        raise SystemExit("ffmpeg failed")
    print(f"done: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
