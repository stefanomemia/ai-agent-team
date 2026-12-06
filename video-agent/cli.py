"""Command line for scheduled tasks and testing.

  cli.py scan                     daily trend scan (Task Scheduler runs this at 07:00)
  cli.py run-queue                publish due queue items (Task Scheduler runs this every 10 min)
  cli.py learn                    update best posting hours for every connected account
  cli.py make "idea" [--seconds 65] [--lang English|Italiano] [--card N] [--story] [--background clip.mp4]
                   [--voice bf_emma] [--speed 1.2] [--subs-position middle]
  cli.py register-tasks [HH:MM]   create the two Windows scheduled tasks (current user, no admin)
  cli.py unregister-tasks
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from va import config  # noqa: E402

LOG = config.DATA_DIR / "agent.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan")
    sub.add_parser("run-queue")
    sub.add_parser("learn")
    mk = sub.add_parser("make")
    mk.add_argument("idea", nargs="?", default="")
    mk.add_argument("--seconds", type=int, default=65)
    mk.add_argument("--lang", default="English", choices=list(config.LANGUAGES))
    mk.add_argument("--card", type=int, help="use topic card N (1-based) from the latest scan")
    mk.add_argument("--seed", type=int, default=0)
    mk.add_argument("--story", action="store_true", help="original fictional story instead of an explainer")
    mk.add_argument("--background", help="gameplay clip in backgrounds\\ (file name) instead of AI images")
    mk.add_argument("--voice")
    mk.add_argument("--speed", type=float)
    mk.add_argument("--subs-position", default="lower third")
    rt = sub.add_parser("register-tasks")
    rt.add_argument("time", nargs="?", default="07:00")
    sub.add_parser("unregister-tasks")
    args = ap.parse_args()

    if args.cmd == "scan":
        from va import trends
        trends.scan(log=log)
    elif args.cmd == "run-queue":
        from va import scheduler
        fired = scheduler.run_due(log=log)
        if fired:
            log(f"queue: {len(fired)} item(s) processed")
    elif args.cmd == "learn":
        from va import scheduler, tiktok
        for label in tiktok.account_labels() or []:
            log(scheduler.learn(label))
        if not tiktok.account_labels():
            log("learn: no connected accounts yet - nothing to learn from")
    elif args.cmd == "make":
        from va import pipeline, trends
        topic, sources, idea = None, None, args.idea
        if args.card:
            _, cards = trends.latest_cards()
            topic = cards[args.card - 1]
            sources = trends.card_sources(topic)
            idea = idea or f"{topic['headline']}. Angle: {topic.get('angle') or topic.get('why')}"
            trends.mark_used([topic["key"]])
        if not idea:
            ap.error("give an idea or --card N")
        opts = {"sub_position": args.subs_position}
        if args.background:
            opts["background"] = config.BACKGROUNDS_DIR / args.background
            if not opts["background"].exists():
                ap.error(f"no such background clip: {opts['background']}")
        if args.speed:
            opts["speed"] = args.speed
        video = pipeline.make(idea, seconds=args.seconds, language=args.lang, voice=args.voice, seed=args.seed,
                              progress=log, topic=topic, sources=sources, style="story" if args.story else "explainer",
                              **opts)
        log(f"video: {video}")
    elif args.cmd == "register-tasks":
        from va import scheduler
        log(scheduler.register_tasks(args.time))
    elif args.cmd == "unregister-tasks":
        from va import scheduler
        log(scheduler.unregister_tasks())
    return 0


if __name__ == "__main__":
    sys.exit(main())
