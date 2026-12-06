"""Wait for a Minecraft world window, record it, then build a story video over the recording.

You play; this records the game window (desktop region, so OpenGL isn't captured black) once the window title shows
you're in a world, beeps at start/end, saves to backgrounds\\, renders the story and opens the result.

  python tools/record_gameplay.py --seconds 180 --idea "..." [--voice bf_emma]
"""
from __future__ import annotations

import argparse
import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
import winsound
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from va import config  # noqa: E402

GAME_TITLE = re.compile(r"^Minecraft\*?\s+\d")          # "Minecraft* 1.21.11 - Singleplayer"
IN_WORLD = re.compile(r"Singleplayer|Multiplayer|LAN", re.I)
LOG = config.DATA_DIR / "record.log"

user32 = ctypes.windll.user32


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def game_window() -> tuple[int, str] | None:
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if GAME_TITLE.search(buf.value) and "launcher" not in buf.value.lower():
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def client_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Screen-space (x, y, w, h) of the window's client area (no title bar/borders)."""
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    return pt.x, pt.y, w - w % 2, h - h % 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--idea", default="A funny story about the time my little brother tried to speedrun our family road trip")
    ap.add_argument("--voice", default="bf_emma")
    ap.add_argument("--story-seconds", type=int, default=70)
    ap.add_argument("--wait-minutes", type=int, default=45)
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # physical pixels, so the capture box matches the window

    log("waiting for a Minecraft world window (open TLauncher and join a world)...")
    deadline = time.time() + args.wait_minutes * 60
    win = None
    while time.time() < deadline:
        win = game_window()
        if win and IN_WORLD.search(win[1]):
            break
        time.sleep(2)
    else:
        if not win:
            log("no Minecraft window appeared - giving up")
            return 1
    hwnd, title = win
    log(f"found '{title}' - recording starts in 5 s (3 beeps), go parkour!")
    for _ in range(3):
        winsound.Beep(880, 200)
        time.sleep(1.4)
    x, y, w, h = client_rect(hwnd)
    out = config.BACKGROUNDS_DIR / f"minecraft_parkour_{time.strftime('%Y%m%d_%H%M')}.mp4"
    log(f"recording {w}x{h} at ({x},{y}) for {args.seconds}s -> {out.name}")
    proc = subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "gdigrab", "-framerate", "30",
         "-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}", "-draw_mouse", "0", "-i", "desktop",
         "-t", str(args.seconds), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         str(out)],
        creationflags=0x00008000)  # ABOVE_NORMAL: keep 30 fps while the game is running
    winsound.Beep(440, 600)
    if proc.returncode != 0 or not out.exists():
        log("recording failed")
        return 1
    log("recording saved - writing and rendering the story...")

    from va import pipeline
    video = pipeline.make(args.idea, seconds=args.story_seconds, language="English", voice=args.voice, seed=0,
                          progress=log, style="story", background=out, sub_position="middle")
    log(f"DONE: {video}")
    os.startfile(video)  # noqa: S606 - opens the finished video for the user
    return 0


if __name__ == "__main__":
    sys.exit(main())
