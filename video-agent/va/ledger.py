"""Publish guard rails: human approval, no identical file on two accounts, per-account daily cap and spacing."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import config

LEDGER = config.DATA_DIR / "publish_log.json"


def _load() -> list[dict]:
    return json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else []


def _save(entries: list[dict]) -> None:
    LEDGER.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def entries() -> list[dict]:
    return _load()


def check(account: str, meta: dict, now: float | None = None, spacing: bool = True) -> str | None:
    """Return a reason the post is NOT allowed, or None when it may go ahead."""
    now = now or time.time()
    if not meta.get("approved"):
        return "Video not approved yet: watch it and click Approve first."
    log = _load()
    for e in log:
        if e["sha256"] == meta["sha256"] and e["account"] != account:
            return (f"This exact video already went to '{e['account']}'. Posting identical videos to several accounts "
                    "is treated as spam by TikTok: make a variant for this account instead.")
        if e["sha256"] == meta["sha256"] and e["account"] == account:
            return f"Already sent to '{account}' (publish_id {e['publish_id']})."
    if not spacing:
        return None
    mine = [e for e in log if e["account"] == account]
    today = [e for e in mine if now - e["time"] < 86400]
    if len(today) >= config.MAX_POSTS_PER_ACCOUNT_PER_DAY:
        return f"'{account}' already has {len(today)} posts in the last 24h (cap {config.MAX_POSTS_PER_ACCOUNT_PER_DAY})."
    if mine:
        gap_h = (now - max(e["time"] for e in mine)) / 3600
        if gap_h < config.MIN_HOURS_BETWEEN_POSTS:
            return f"Last post to '{account}' was {gap_h:.1f}h ago; wait {config.MIN_HOURS_BETWEEN_POSTS}h between posts."
    return None


def record(account: str, meta: dict, publish_id: str, mode: str) -> None:
    log = _load()
    log.append({"account": account, "sha256": meta["sha256"], "job": meta["job"], "publish_id": publish_id,
                "mode": mode, "time": time.time()})
    _save(log)
