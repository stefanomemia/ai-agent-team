"""Per-account post queue, best-time slots, local runner, and per-account learning from post results.

TikTok's Content Posting API has no scheduled-publish field, so a Windows scheduled task runs `run` every
10 minutes and publishes items whose slot has arrived. The PC must be on and online at the slot; anything more
than GRACE_MIN late is marked MISSED (shown in the GUI) instead of being posted late silently.
"""
from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, ledger
from .pipeline import load_meta

QUEUE = config.DATA_DIR / "queue.json"
PREFS = config.DATA_DIR / "account_prefs.json"
STATS = config.DATA_DIR / "post_stats.json"
GRACE_MIN = 20
STAGGER_MIN = 45  # different accounts never post within this window of each other
MIN_SAMPLE = 20   # posts needed before learned hours override the defaults

# Sensible starting points per audience timezone. These are DEFAULTS, not data about your audience.
DEFAULT_SLOTS = {
    "Europe/Rome": ["07:30", "13:00", "19:00", "21:30"],
    "America/New_York": ["07:00", "12:00", "19:00", "21:00"],
    "Europe/London": ["07:30", "12:30", "19:00", "21:00"],
}


# ---------------- storage ----------------

def _read(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def prefs(account: str) -> dict:
    p = _read(PREFS, {}).get(account, {})
    return {"tz": p.get("tz", "Europe/Rome"), "max_per_day": int(p.get("max_per_day", config.MAX_POSTS_PER_ACCOUNT_PER_DAY)),
            "min_gap_h": float(p.get("min_gap_h", config.MIN_HOURS_BETWEEN_POSTS)),
            "slots": p.get("slots"), "learned_from": p.get("learned_from", 0)}


def set_prefs(account: str, **values) -> None:
    data = _read(PREFS, {})
    data.setdefault(account, {}).update({k: v for k, v in values.items() if v is not None})
    _write(PREFS, data)


def queue() -> list[dict]:
    return _read(QUEUE, [])


def _save_queue(items: list[dict]) -> None:
    _write(QUEUE, items)


# ---------------- slot proposal ----------------

def slot_times(account: str) -> tuple[list[str], str]:
    p = prefs(account)
    if p["slots"] and p["learned_from"] >= MIN_SAMPLE:
        return p["slots"], f"learned from {p['learned_from']} posts"
    return DEFAULT_SLOTS.get(p["tz"], DEFAULT_SLOTS["Europe/Rome"]), \
        f"defaults for {p['tz']} (learning needs {MIN_SAMPLE} posts, have {p['learned_from']})"


def _busy_times(exclude_id: str | None = None) -> list[tuple[str, float]]:
    taken = [(q["account"], q["slot"]) for q in queue() if q["status"] == "queued" and q["id"] != exclude_id]
    taken += [(e["account"], e["time"]) for e in ledger.entries()]
    return taken


def check_slot(account: str, slot: float, exclude_id: str | None = None) -> str | None:
    p = prefs(account)
    busy = _busy_times(exclude_id)
    mine = [t for a, t in busy if a == account]
    if sum(1 for t in mine if abs(t - slot) < 86400 / 2 and _same_day(t, slot, p["tz"])) >= p["max_per_day"]:
        return f"{account} already has {p['max_per_day']} posts that day"
    if any(abs(t - slot) < p["min_gap_h"] * 3600 for t in mine):
        return f"less than {p['min_gap_h']}h from another {account} post"
    if any(abs(t - slot) < STAGGER_MIN * 60 for a, t in busy if a != account):
        return f"within {STAGGER_MIN} min of another account's post (looks coordinated)"
    return None


def _same_day(a: float, b: float, tz: str) -> bool:
    z = ZoneInfo(tz)
    return datetime.fromtimestamp(a, z).date() == datetime.fromtimestamp(b, z).date()


def propose_slot(account: str, after: float | None = None, days: int = 7) -> float:
    tz = ZoneInfo(prefs(account)["tz"])
    start = datetime.fromtimestamp(max(after or 0, time.time() + 15 * 60), tz)
    times, _ = slot_times(account)
    for day in range(days):
        date = (start + timedelta(days=day)).date()
        for hhmm in times:
            h, m = map(int, hhmm.split(":"))
            for jitter in (0, 15, 30, 50, 70):  # nudge to stagger against other accounts
                cand = datetime(date.year, date.month, date.day, h, m, tzinfo=tz) + timedelta(minutes=jitter)
                if cand < start:
                    continue
                if check_slot(account, cand.timestamp()) is None:
                    return cand.timestamp()
    raise RuntimeError(f"no free slot for {account} in the next {days} days")


def fmt(ts: float, account: str) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(prefs(account)["tz"])).strftime("%Y-%m-%d %H:%M")


def parse(text: str, account: str) -> float:
    return datetime.strptime(text.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(prefs(account)["tz"])).timestamp()


# ---------------- queue operations ----------------

def enqueue(job: str, account: str, mode: str = "draft", settings: dict | None = None, slot: float | None = None) -> dict:
    """settings = tiktok.PostSettings.to_dict() chosen on the post screen; required for direct posts."""
    meta = load_meta(config.OUTPUT_DIR / job)
    if mode == "direct" and not (settings or {}).get("privacy_level"):
        raise ValueError("direct posts need the post settings chosen on the Review tab (privacy has no default)")
    reason = ledger.check(account, meta, spacing=False)  # approval + duplicate rules; spacing judged per slot below
    if reason:
        raise ValueError(reason)
    if any(q["job"] == job and q["status"] == "queued" for q in queue()):
        raise ValueError("this video is already queued")
    slot = slot or propose_slot(account)
    problem = check_slot(account, slot)
    if problem:
        raise ValueError(problem)
    item = {"id": uuid.uuid4().hex[:8], "job": job, "account": account, "mode": mode,
            "privacy": (settings or {}).get("privacy_level") or "-", "settings": settings or {}, "slot": slot, "status": "queued", "created": time.time(), "result": "",
            "fresh_until": meta.get("fresh_until"),
            "stale": bool(meta.get("fresh_until") and slot > meta["fresh_until"])}
    items = queue()
    items.append(item)
    _save_queue(items)
    return item


def reschedule(item_id: str, slot: float) -> dict:
    items = queue()
    item = next(q for q in items if q["id"] == item_id)
    problem = check_slot(item["account"], slot, exclude_id=item_id)
    if problem:
        raise ValueError(problem)
    item["slot"] = slot
    item["stale"] = bool(item.get("fresh_until") and slot > item["fresh_until"])
    _save_queue(items)
    return item


def cancel(item_id: str) -> None:
    items = queue()
    for q in items:
        if q["id"] == item_id and q["status"] == "queued":
            q["status"] = "cancelled"
    _save_queue(items)


def run_due(now: float | None = None, publisher=None, log=print) -> list[dict]:
    """Publish queued items whose slot has arrived; mark ones past the grace window as missed."""
    if publisher is None:
        from . import tiktok
        publisher = tiktok.publish
    now = now or time.time()
    items = queue()
    fired = []
    for q in items:
        if q["status"] != "queued" or q["slot"] > now:
            continue
        if now - q["slot"] > GRACE_MIN * 60:
            q["status"], q["result"] = "missed", f"PC was off/offline at {fmt(q['slot'], q['account'])}; reschedule it"
            log(f"MISSED {q['id']} {q['account']}")
            continue
        job = config.OUTPUT_DIR / q["job"]
        meta = load_meta(job)
        reason = ledger.check(q["account"], meta, now=now)
        if reason:
            q["status"], q["result"] = "blocked", reason
            continue
        try:
            # Old queue items predate post settings: they only carried a privacy level.
            settings = q.get("settings") or {"privacy_level": q.get("privacy")}
            publish_id = publisher(q["account"], job / meta.get("video", "video.mp4"),
                                   meta.get("final_caption") or meta["caption"], mode=q["mode"], settings=settings,
                                   duration_s=meta.get("duration_s"))
            ledger.record(q["account"], meta, publish_id, q["mode"])
            q["status"], q["result"], q["fired_at"] = "sent", f"publish_id={publish_id}", now
            log(f"SENT {q['id']} {q['account']} {publish_id}")
        except Exception as exc:
            q["status"], q["result"] = "failed", str(exc)[:300]
            log(f"FAILED {q['id']}: {exc}")
        fired.append(q)
    _save_queue(items)
    return fired


# ---------------- learning best hours from the account's own results ----------------

def learn(account: str, log=print) -> str:
    """Pull the account's recent videos (Display API, scope video.list) and move slots toward the best hours."""
    from . import tiktok
    try:
        token = tiktok._access_token(account)
        videos, cursor = [], None
        for _ in range(5):
            body = {"max_count": 20, **({"cursor": cursor} if cursor else {})}
            data = tiktok._api("POST", "/video/list/?fields=id,create_time,view_count,like_count", token, body)
            videos += data.get("videos", [])
            if not data.get("has_more"):
                break
            cursor = data.get("cursor")
    except Exception as exc:
        return f"{account}: learning unavailable ({exc}). Needs the video.list scope (Display API) on your app; keeping defaults."
    stats = _read(STATS, {})
    stats[account] = {"fetched": time.time(), "videos": videos}
    _write(STATS, stats)
    n = len(videos)
    if n < MIN_SAMPLE:
        set_prefs(account, learned_from=n)
        return f"{account}: {n}/{MIN_SAMPLE} posts with stats - too few to trust, keeping default times."
    tz = ZoneInfo(prefs(account)["tz"])
    by_hour: dict[int, list[float]] = {}
    for v in videos:
        hour = datetime.fromtimestamp(v["create_time"], tz).hour
        by_hour.setdefault(hour, []).append(v.get("view_count", 0) + 5 * v.get("like_count", 0))
    ranked = sorted(((statistics.median(s), h) for h, s in by_hour.items() if len(s) >= 2), reverse=True)
    best = sorted(h for _, h in ranked[:4])
    if len(best) < 2:
        return f"{account}: not enough spread across hours yet, keeping defaults."
    slots = [f"{h:02d}:00" for h in best]
    set_prefs(account, slots=slots, learned_from=n)
    return f"{account}: learned slots {slots} from {n} posts (median views+5*likes per hour)."


# ---------------- Windows scheduled tasks ----------------

def register_tasks(scan_time: str = "07:00") -> str:
    """Daily trend scan + 10-minute queue runner as current-user scheduled tasks (no admin needed)."""
    py = Path(sys.executable).with_name("pythonw.exe")
    py = py if py.exists() else Path(sys.executable)
    root = config.ROOT
    tasks = {
        "AIVideoAgent-TrendScan": ["/SC", "DAILY", "/ST", scan_time],
        "AIVideoAgent-PostRunner": ["/SC", "MINUTE", "/MO", "10"],
    }
    cmds = {"AIVideoAgent-TrendScan": f'"{py}" "{root / "cli.py"}" scan',
            "AIVideoAgent-PostRunner": f'"{py}" "{root / "cli.py"}" run-queue'}
    out = []
    for name, sched in tasks.items():
        proc = subprocess.run(["schtasks", "/Create", "/F", "/TN", name, "/TR", cmds[name], *sched],
                              capture_output=True, text=True, errors="replace")
        out.append(f"{name}: {'ok' if proc.returncode == 0 else proc.stderr.strip() or proc.stdout.strip()}")
    return "\n".join(out)


def unregister_tasks() -> str:
    out = []
    for name in ("AIVideoAgent-TrendScan", "AIVideoAgent-PostRunner"):
        proc = subprocess.run(["schtasks", "/Delete", "/F", "/TN", name], capture_output=True, text=True, errors="replace")
        out.append(f"{name}: {'removed' if proc.returncode == 0 else proc.stderr.strip()}")
    return "\n".join(out)
