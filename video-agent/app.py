"""Local GUI: trends -> idea -> vertical AI video -> covers/caption -> approve -> schedule/publish via TikTok's official API."""
from __future__ import annotations

import json
import random
import time
import traceback
from pathlib import Path

import gradio as gr

from va import captions, config, ledger, scheduler, tiktok, trends
from va import tts
from va.pipeline import backgrounds, choose_cover, load_meta, render, save_meta
from va.script_writer import Script, write_script

RISK_BADGE = {"HIGH": "🔴 HIGH RISK", "medium": "🟠 medium", "low": "🟢 low"}


def jobs() -> list[str]:
    return sorted((p.name for p in config.OUTPUT_DIR.iterdir() if (p / "meta.json").exists()), reverse=True)


def _job(name: str) -> Path:
    path = (config.OUTPUT_DIR / (name or "")).resolve()
    if path.parent != config.OUTPUT_DIR.resolve() or not (path / "meta.json").exists():
        raise gr.Error("Pick a video first.")
    return path


def _err(prefix: str, exc: Exception):
    return gr.Error(f"{prefix}: {exc}")


# ---------------- Trends tab ----------------

def cards_markdown() -> tuple[str, list[str]]:
    path, cards = trends.latest_cards()
    if not cards:
        return "No scan yet: click **Scan now** (or wait for the daily 07:00 task).", []
    out = [f"Latest scan: `{path.name}`. Cards with ≥2 independent sources only.\n"]
    labels = []
    for i, c in enumerate(cards, 1):
        fresh = time.strftime("%d/%m %H:%M", time.localtime(c["fresh_until"]))
        srcs = trends.card_sources(c)[:6]
        links = " · ".join(f"[{s['outlet']}]({s['url']})" for s in srcs)
        out.append(f"### {i}. {c['headline']}\n{RISK_BADGE.get(c['risk'], c['risk'])} · score {c['score']} · "
                   f"fresh until {fresh}\n\n**Why trending:** {c.get('why', '')}\n\n**Hook:** {c.get('hook', '')}  \n"
                   f"**Angle:** {c.get('angle', '')}  \n**Tags:** {' '.join('#' + h for h in c.get('hashtags', []))}\n\n"
                   f"**Sources:** {links}\n\n---")
        labels.append(f"{i}. {c['headline'][:80]}")
    return "\n".join(out), labels


def do_scan(progress=gr.Progress()):
    lines = []
    try:
        trends.scan(log=lambda m: (lines.append(m), progress(min(0.9, len(lines) / 14), desc=m)))
    except Exception as exc:
        raise _err("Scan failed", exc)
    md, labels = cards_markdown()
    return md, gr.update(choices=labels, value=labels[0] if labels else None), "\n".join(lines)


def card_by_label(label: str) -> dict:
    _, cards = trends.latest_cards()
    return cards[int(label.split(".", 1)[0]) - 1]


def do_use_card(label):
    if not label:
        raise gr.Error("Pick a topic card.")
    card = card_by_label(label)
    idea = f"{card['headline']}. Angle: {card.get('angle') or card.get('why', '')}"
    warn = ""
    if card["risk"] == "HIGH":
        warn = ("⚠️ HIGH-RISK topic (war/elections/health/tragedy/allegations). TikTok may limit reach or monetization, "
                "and misinformation strikes can ban the account. Check every claim against the sources before approving.")
    return idea, json.dumps(card, ensure_ascii=False), warn


# ---------------- Create tab ----------------

def on_language(lang):
    voices = config.VOICES[lang]
    return gr.update(choices=voices, value=voices[0])


AI_IMAGES = "AI images (DreamShaper)"


def background_choices() -> list[str]:
    return [AI_IMAGES, *(p.name for p in backgrounds())]


def do_script(idea, seconds, lang, topic_json, style):
    if not idea.strip():
        raise gr.Error("Write the main idea first (or pick a trend card).")
    topic = json.loads(topic_json) if topic_json else None
    try:
        script = write_script(idea.strip(), seconds=int(seconds), language=lang,
                              sources=trends.card_sources(topic) if topic else None,
                              trending_tags=(topic or {}).get("hashtags"), risk=(topic or {}).get("risk", "low"),
                              style="story" if style == "Story" and not topic else "explainer")
    except Exception as exc:
        raise _err("Script failed", exc)
    msg = "Script ready: edit it if you like, then Render."
    bad = script.unsupported_claims()
    if bad:
        msg += "\n⚠️ Claims without 2 sources (fix or delete them before rendering):\n- " + "\n- ".join(bad)
    return script.to_json(), msg


def do_render(script_json, voice, seed, music, idea, sub_mode, sub_font, sub_pos, topic_json, bg, speed,
              progress=gr.Progress()):
    if not script_json.strip():
        raise gr.Error("Generate or paste a script first.")
    try:
        script = Script.from_json(script_json)
    except Exception as exc:
        raise _err("Script JSON invalid", exc)
    topic = json.loads(topic_json) if topic_json else None
    log: list[str] = []

    def report(msg):
        log.append(msg)
        progress(min(0.95, len(log) / 12), desc=msg)

    seed = int(seed) if seed is not None and int(seed) >= 0 else random.randint(0, 99999)
    try:
        video = render(script, voice=voice, seed=seed, music=Path(music) if music else None, progress=report,
                       idea=idea, sub_mode=sub_mode, sub_font=sub_font, sub_position=sub_pos, topic=topic,
                       background=None if not bg or bg == AI_IMAGES else config.BACKGROUNDS_DIR / bg,
                       speed=float(speed))
    except ValueError as exc:
        raise gr.Error(str(exc))
    except Exception:
        raise gr.Error("Render failed:\n" + traceback.format_exc()[-1200:])
    if topic:
        trends.mark_used([topic["key"]])
    meta = load_meta(video.parent)
    summary = (f"Job {meta['job']}: {meta['duration_s']}s video. Timings: "
               + ", ".join(f"{k} {v}s" for k, v in meta["timings_s"].items()))
    return str(video), summary + "\n\n" + "\n".join(log), gr.update(choices=jobs(), value=meta["job"])


# ---------------- Review tab ----------------

def on_job(name):
    empty = (None, [], "", "", "", "", gr.update(choices=tiktok.account_labels()))
    if not name:
        return empty
    job = _job(name)
    meta = load_meta(job)
    covers = [(str(job / c), f"{c}{' ✓ chosen' if c == meta.get('cover') else ''}") for c in meta.get("covers", [])]
    sent = [e for e in ledger.entries() if e["sha256"] == meta["sha256"]]
    queued = [q for q in scheduler.queue() if q["job"] == meta["job"] and q["status"] == "queued"]
    state = (("✅ APPROVED" if meta.get("approved") else "⏸ NOT APPROVED")
             + f" · {RISK_BADGE.get(meta.get('risk', 'low'), meta.get('risk'))}"
             + (f" · cover: {meta['cover']}" if meta.get("cover") else " · no cover chosen (first frame)")
             + (f" · sent: {', '.join(e['account'] for e in sent)}" if sent else "")
             + (f" · queued: {', '.join(q['account'] + ' @ ' + scheduler.fmt(q['slot'], q['account']) for q in queued)}"
                if queued else ""))
    srcs = meta.get("sources") or []
    facts = ""
    if srcs:
        facts = "**Sources used:**\n" + "\n".join(f"- [{s.get('outlet', '')}] [{s.get('title', '')}]({s['url']})" for s in srcs)
        if meta.get("claims"):
            facts += "\n\n**Claims → sources:**\n" + "\n".join(
                f"- {c['text']}  \n  ↳ " + ", ".join(f"[{i + 1}]({u})" for i, u in enumerate(c['sources'])) for c in meta["claims"])
    info = json.dumps({k: meta.get(k) for k in ("title", "language", "voice", "seed", "duration_s", "timings_s",
                                                "subtitles", "variant_of", "video", "models")}, indent=2, ensure_ascii=False)
    caption = meta.get("final_caption") or meta["caption"]
    return (str(job / meta.get("video", "video.mp4")), covers, caption, state, facts, info,
            gr.update(choices=tiktok.account_labels()))


def do_pick_cover(name, evt: gr.SelectData):
    job = _job(name)
    cover = load_meta(job)["covers"][evt.index]
    try:
        choose_cover(job, cover)
    except Exception as exc:
        raise _err("Cover failed", exc)
    return on_job(name)


def do_approve(name, caption, approve):
    job = _job(name)
    meta = load_meta(job)
    if len(caption) > 2200:
        raise gr.Error(f"Caption is {len(caption)} characters; TikTok's limit is 2200.")
    meta["approved"] = bool(approve)
    meta["final_caption"] = caption
    save_meta(job, meta)
    return on_job(name)


def do_variant(name, progress=gr.Progress()):
    job = _job(name)
    meta = load_meta(job)
    old = Script.from_json((job / "script.json").read_text(encoding="utf-8"))
    progress(0.05, desc="writing variant script")
    topic = {"key": meta.get("topic_key"), "risk": meta.get("risk"), "fresh_until": meta.get("fresh_until")} \
        if meta.get("topic_key") else None
    try:
        script = write_script(meta.get("idea") or old.title, seconds=int(meta["duration_s"]), language=old.language,
                              variant_of=old, sources=old.sources or None, risk=old.risk)
        sub = meta.get("subtitles", {})
        video = render(script, voice=meta.get("voice"), seed=random.randint(0, 99999),
                       progress=lambda m: progress(0.5, desc=m), idea=meta.get("idea", ""), variant_of=meta["job"],
                       sub_mode=sub.get("mode", captions.SUB_MODES[0]), sub_font=sub.get("font", "Arial Black"),
                       sub_position=sub.get("position", "lower third"), topic=topic)
    except Exception as exc:
        raise _err("Variant failed", exc)
    return gr.update(choices=jobs(), value=video.parent.name)


# --- post settings (TikTok content-sharing UX rules for direct posts) ---

INTERACTIONS = (("allow_comment", "comment_disabled", "Allow comments"),
                ("allow_duet", "duet_disabled", "Allow Duet"),
                ("allow_stitch", "stitch_disabled", "Allow Stitch"))


def _settings(privacy, comment, duet, stitch, commercial, your_brand, branded) -> tiktok.PostSettings:
    return tiktok.PostSettings(privacy_level=privacy or None, allow_comment=bool(comment), allow_duet=bool(duet),
                               allow_stitch=bool(stitch), commercial=bool(commercial), your_brand=bool(your_brand),
                               branded_content=bool(branded))


def on_post_target(account, mode, name):
    """Fresh creator_info every time the post screen opens for an account (TikTok requirement)."""
    direct = mode == "direct"
    reset = [gr.update(value=False, interactive=True, label=lbl) for _, _, lbl in INTERACTIONS]
    hidden = (gr.update(visible=direct), "", gr.update(choices=[], value=None), *reset, {})
    if not direct:
        return (gr.update(visible=False), "*Draft*: the video goes to the account's TikTok inbox. Privacy, interactions "
                "and disclosure are chosen in the TikTok app when you post it.", *hidden[2:])
    if not account:
        return (hidden[0], "Pick an account to load its posting options.", *hidden[2:])
    try:
        info = tiktok.creator_info(account)
    except Exception as exc:
        return (hidden[0], f"❌ Cannot post from **{account}** right now: {exc}", *hidden[2:])
    nick = info.get("creator_nickname") or account
    user = f" (@{info['creator_username']})" if info.get("creator_username") else ""
    max_s = info.get("max_video_post_duration_sec")
    lines = [f"Posting as **{nick}**{user}."]
    if max_s:
        lines.append(f"Max video length for this account: {max_s}s.")
        if name:
            dur = load_meta(_job(name)).get("duration_s") or 0
            if dur > max_s:
                lines.append(f"⚠️ This video is {dur:.0f}s: too long for this account.")
    choices = [(tiktok.PRIVACY_LABELS.get(p, p), p) for p in info.get("privacy_level_options", [])]
    boxes = []
    for _, flag, lbl in INTERACTIONS:
        off = bool(info.get(flag))
        boxes.append(gr.update(value=False, interactive=not off,
                               label=lbl + (" (turned off in this account's TikTok settings)" if off else "")))
    return (gr.update(visible=True), "\n\n".join(lines), gr.update(choices=choices, value=None), *boxes, info)


def on_disclosure(privacy, comment, duet, stitch, commercial, your_brand, branded):
    s = _settings(privacy, comment, duet, stitch, commercial, your_brand, branded)
    note = tiktok.disclosure_label(s)
    if s.commercial and not (s.your_brand or s.branded_content):
        note = "Select at least one: you must say whether this promotes yourself or a third party."
    if s.commercial and s.branded_content and s.privacy_level == "SELF_ONLY":
        note += " Branded content can't be private: change who can view it."
    return gr.update(visible=s.commercial), note, tiktok.consent_markdown(s)


def _checked_settings(info, name, *fields) -> tuple[tiktok.PostSettings, dict]:
    s = _settings(*fields)
    if not info:
        raise gr.Error("Post options not loaded: pick the account again.")
    problems = tiktok.settings_problems(s, info, load_meta(_job(name)).get("duration_s"))
    if problems:
        raise gr.Error("Can't post yet:\n- " + "\n- ".join(problems))
    return s, info


def do_publish_now(name, account, mode, caption, info, *fields, progress=gr.Progress()):
    if not account:
        raise gr.Error("Pick an account (connect one in the Accounts tab).")
    job = _job(name)
    meta = load_meta(job)
    reason = ledger.check(account, meta)
    if reason:
        raise gr.Error(reason)
    settings = _checked_settings(info, name, *fields)[0] if mode == "direct" else None
    progress(0.2, desc="uploading to TikTok")
    try:
        publish_id = tiktok.publish(account, job / meta.get("video", "video.mp4"), caption or meta["caption"],
                                    mode=mode, settings=settings, duration_s=meta.get("duration_s"))
    except tiktok.TikTokError as exc:
        raise gr.Error(str(exc))
    ledger.record(account, meta, publish_id, mode)
    progress(0.7, desc="waiting for TikTok to process the video")
    try:
        state_text = tiktok.describe_status(tiktok.wait_status(account, publish_id, timeout_s=60))
    except tiktok.TikTokError as exc:
        state_text = f"status check failed ({exc}); check again later"
    return f"Uploaded. publish_id={publish_id}\nStatus: {state_text}"


def do_check_status(account, pub_text):
    pid = next((part.split("=", 1)[1].split()[0] for part in (pub_text or "").split() if part.startswith("publish_id=")), "")
    if not (account and pid):
        raise gr.Error("Publish something first (needs the account and a publish_id).")
    try:
        return f"publish_id={pid}\nStatus: {tiktok.describe_status(tiktok.status(account, pid))}"
    except tiktok.TikTokError as exc:
        raise gr.Error(str(exc))


def do_queue(name, account, mode, info, *fields):
    if not account:
        raise gr.Error("Pick an account.")
    settings = _checked_settings(info, name, *fields)[0].to_dict() if mode == "direct" else None
    try:
        item = scheduler.enqueue(_job(name).name, account, mode=mode, settings=settings)
    except Exception as exc:
        raise _err("Cannot queue", exc)
    _, basis = scheduler.slot_times(account)
    stale = "\n⚠️ Slot is AFTER the topic's freshness deadline: the news may be old by then." if item["stale"] else ""
    return f"Queued for {account} at {scheduler.fmt(item['slot'], account)} ({basis}). Edit it in the Schedule tab.{stale}"


# ---------------- Schedule tab ----------------

def queue_rows():
    rows = []
    for q in sorted(scheduler.queue(), key=lambda q: q["slot"], reverse=True):
        flag = {"missed": "⚠️ MISSED", "failed": "❌ failed", "blocked": "⛔ blocked", "sent": "✅ sent",
                "cancelled": "cancelled", "queued": "🕒 queued"}[q["status"]]
        if q.get("stale") and q["status"] == "queued":
            flag += " · past freshness"
        rows.append([q["id"], q["account"], scheduler.fmt(q["slot"], q["account"]), q["job"], q["mode"],
                     q["privacy"], flag, q.get("result", "")])
    return rows or [["", "", "", "", "", "", "queue empty", ""]]


def do_reschedule(item_id, when):
    try:
        item = next(q for q in scheduler.queue() if q["id"] == item_id.strip())
        scheduler.reschedule(item["id"], scheduler.parse(when, item["account"]))
    except StopIteration:
        raise gr.Error("Unknown queue id.")
    except Exception as exc:
        raise _err("Cannot reschedule", exc)
    return queue_rows()


def do_cancel(item_id):
    scheduler.cancel(item_id.strip())
    return queue_rows()


def do_learn():
    labels = tiktok.account_labels()
    if not labels:
        return "No connected accounts yet - learning starts once accounts have posts (needs 20+ per account)."
    return "\n".join(scheduler.learn(a) for a in labels)


def slot_info():
    labels = tiktok.account_labels()
    if not labels:
        return f"Default slots (Europe/Rome): {', '.join(scheduler.DEFAULT_SLOTS['Europe/Rome'])} · labelled defaults, not data."
    return "\n".join(f"**{a}**: {', '.join(scheduler.slot_times(a)[0])} — {scheduler.slot_times(a)[1]}" for a in labels)


# ---------------- Accounts tab ----------------

def accounts_table():
    rows = []
    for label, a in tiktok.accounts().items():
        p = scheduler.prefs(label)
        rows.append([label, a.get("display_name", ""), p["tz"], p["max_per_day"], p["min_gap_h"], a.get("scope", "")])
    return rows or [["(none)", "", "", "", "", ""]]


def do_save_app(key, secret):
    try:
        tiktok.set_app_credentials(key, secret)
    except tiktok.TikTokError as exc:
        raise gr.Error(str(exc))
    return "", "", "TikTok app credentials saved (encrypted with Windows DPAPI)."


def do_connect(label):
    if not label.strip():
        raise gr.Error("Give the account a label, e.g. 'tech-it'.")
    try:
        name = tiktok.connect_account(label.strip())
    except tiktok.TikTokError as exc:
        raise gr.Error(str(exc))
    return f"Connected '{label}' ({name}).", accounts_table()


def do_prefs(label, tz, max_day, gap):
    if not label.strip():
        raise gr.Error("Account label required.")
    scheduler.set_prefs(label.strip(), tz=tz, max_per_day=int(max_day), min_gap_h=float(gap))
    return f"Saved preferences for {label}.", accounts_table()


def do_remove(label):
    tiktok.remove_account(label.strip())
    return f"Removed '{label}'.", accounts_table()


def app_status():
    return "App credentials: " + ("✅ set" if tiktok.app_credentials() else "❌ NOT set - publishing disabled until you add them")


def channel_get():
    return json.dumps(trends.channel_profile(), indent=2, ensure_ascii=False)


def channel_save(text):
    try:
        data = json.loads(text)
    except Exception as exc:
        raise _err("Invalid JSON", exc)
    trends.CHANNEL.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return "Channel profile saved: next scan uses it."


with gr.Blocks(title="AI Video Agent") as ui:
    topic_state = gr.State("")
    gr.Markdown("# AI Video Agent\nTrends → idea → script (Gemini via DeepSeek Harness) → images (DreamShaper 8) → voice (Kokoro) "
                "→ captions (Whisper) → 1080×1920 MP4 + covers → **your approval** → schedule → TikTok (official API).")
    with gr.Tab("0 · Trends"):
        with gr.Row():
            btn_scan = gr.Button("Scan now", variant="primary")
            card_pick = gr.Dropdown([], label="Topic card")
            btn_use = gr.Button("Use this topic →", variant="secondary")
        scan_log = gr.Textbox(label="Scan log", lines=3)
        cards_md = gr.Markdown(cards_markdown()[0])
        with gr.Accordion("Channel profile (niche keywords, regions, language, avoid high-risk)", open=False):
            channel_box = gr.Code(channel_get(), language="json")
            gr.Button("Save profile").click(channel_save, channel_box, scan_log)
    with gr.Tab("1 · Create"):
        risk_warn = gr.Markdown("")
        with gr.Row():
            with gr.Column(scale=2):
                idea = gr.Textbox(label="Main idea of the video", lines=4,
                                  placeholder="e.g. 3 little-known facts about octopuses that sound fake")
                with gr.Row():
                    seconds = gr.Slider(30, 120, value=65, step=5, label="Target length (s) - Creator Rewards needs >60s")
                    lang = gr.Dropdown(list(config.LANGUAGES), value="English", label="Language")
                    voice = gr.Dropdown(config.VOICES["English"], value="af_heart", label="Voice")
                with gr.Row():
                    sub_mode = gr.Dropdown(captions.SUB_MODES, value=captions.SUB_MODES[0], label="Subtitles")
                    sub_font = gr.Dropdown(captions.SUB_FONTS, value="Arial Black", label="Font")
                    sub_pos = gr.Dropdown(list(captions.SUB_POSITIONS), value="lower third", label="Position (safe zone)")
                with gr.Row():
                    style = gr.Radio(["Explainer", "Story"], value="Explainer", label="Style (Story = original fictional storytime)")
                    bg = gr.Dropdown(background_choices(), value=AI_IMAGES,
                                     label="Background (put your own gameplay recordings in video-agent\\backgrounds)")
                    speed = gr.Slider(0.9, 1.5, value=tts.DEFAULT_SPEED, step=0.05, label="Voice speed")
                with gr.Row():
                    seed = gr.Number(value=-1, label="Seed (-1 = random)", precision=0)
                    music = gr.File(label="Optional background music (royalty-free only!)", file_types=["audio"],
                                    type="filepath")
                btn_script = gr.Button("1. Write script", variant="secondary")
                script_box = gr.Code(label="Script (editable JSON; news claims need 2 sources each)", language="json", lines=18)
                btn_render = gr.Button("2. Render video", variant="primary")
            with gr.Column(scale=1):
                video_out = gr.Video(label="Preview", height=640)
                render_log = gr.Textbox(label="Log / timings", lines=10)
        lang.change(on_language, lang, voice)
    with gr.Tab("2 · Review & publish"):
        with gr.Row():
            with gr.Column(scale=1):
                job_pick = gr.Dropdown(jobs(), label="Video", value=(jobs() or [None])[0])
                review_video = gr.Video(label="Video", height=600)
            with gr.Column(scale=1):
                state = gr.Markdown()
                covers = gr.Gallery(label="Cover variants: click one to use it (baked in as first frame)", columns=3,
                                    height=330, object_fit="contain")
                caption = gr.Textbox(label="Post caption + hashtags (editable, max 2200)", lines=6)
                with gr.Row():
                    btn_ok = gr.Button("Approve", variant="primary")
                    btn_no = gr.Button("Un-approve")
                    btn_var = gr.Button("Make variant (for another account)")
                facts = gr.Markdown()
                gr.Markdown("**Schedule or publish** (official TikTok API). *Draft* = goes to the account's TikTok inbox, "
                            "you post from the app. *Direct* = posts at the slot; until TikTok audits your developer app "
                            "only 'Only me' is offered. Every direct post is labelled AI-generated.")
                with gr.Row():
                    account = gr.Dropdown(tiktok.account_labels(), label="Account", value=None)
                    mode = gr.Radio(["draft", "direct"], value="draft", label="Mode")
                creator_md = gr.Markdown()
                creator_state = gr.State({})
                with gr.Group(visible=False) as direct_box:
                    privacy = gr.Dropdown([], value=None, label="Who can view this video (required)")
                    with gr.Row():
                        allow_comment = gr.Checkbox(False, label="Allow comments")
                        allow_duet = gr.Checkbox(False, label="Allow Duet")
                        allow_stitch = gr.Checkbox(False, label="Allow Stitch")
                    commercial = gr.Checkbox(False, label="Disclose video content (promotes a brand, product or service)")
                    with gr.Row(visible=False) as brand_row:
                        your_brand = gr.Checkbox(False, label="Your brand (promoting yourself or your own business)")
                        branded = gr.Checkbox(False, label="Branded content (promoting a third party)")
                    disclosure_md = gr.Markdown()
                consent_md = gr.Markdown(tiktok.consent_markdown(tiktok.PostSettings()))
                with gr.Row():
                    btn_q = gr.Button("Add to queue (best time)", variant="primary")
                    btn_pub = gr.Button("Publish now", variant="stop")
                    btn_status = gr.Button("Check post status")
                pub_out = gr.Textbox(label="Result", lines=3)
                info = gr.Code(label="Details", language="json", lines=10)
    with gr.Tab("3 · Schedule"):
        gr.Markdown("TikTok's API cannot schedule posts, so this PC publishes them: it must be **on and online** at each "
                    f"slot. Slots more than {scheduler.GRACE_MIN} min late are marked **MISSED**, never posted late. "
                    f"Accounts are staggered ≥{scheduler.STAGGER_MIN} min apart.")
        slots_md = gr.Markdown(slot_info())
        queue_df = gr.Dataframe(queue_rows(), headers=["id", "account", "slot (local tz)", "video", "mode", "privacy",
                                                       "status", "result"], interactive=False, wrap=True)
        with gr.Row():
            q_id = gr.Textbox(label="Queue id")
            q_when = gr.Textbox(label="New time (YYYY-MM-DD HH:MM, account timezone)")
            btn_resched = gr.Button("Reschedule")
            btn_cancel = gr.Button("Cancel")
            btn_refresh = gr.Button("Refresh")
        with gr.Row():
            btn_learn = gr.Button("Learn best hours from my posts")
            btn_tasks = gr.Button("Install Windows tasks (07:00 scan + 10-min runner)")
            btn_run = gr.Button("Run due posts now")
        sched_out = gr.Textbox(label="Result", lines=4)
    with gr.Tab("4 · Accounts & settings"):
        app_state = gr.Markdown(app_status())
        gr.Markdown("Create a free developer app at developers.tiktok.com (Login Kit + Content Posting API; Display API for "
                    f"best-time learning). Redirect URI: `{tiktok.REDIRECT_URI}`. Keys are stored encrypted on this PC only.")
        with gr.Row():
            key = gr.Textbox(label="Client key", type="password")
            secret = gr.Textbox(label="Client secret", type="password")
            btn_app = gr.Button("Save app credentials")
        with gr.Row():
            label = gr.Textbox(label="Account label (your own name for it)")
            btn_conn = gr.Button("Connect account (opens TikTok login)", variant="primary")
            btn_rm = gr.Button("Remove account")
        with gr.Row():
            tz = gr.Dropdown(list(scheduler.DEFAULT_SLOTS), value="Europe/Rome", label="Audience timezone")
            max_day = gr.Slider(1, 3, value=config.MAX_POSTS_PER_ACCOUNT_PER_DAY, step=1, label="Max posts/day")
            gap = gr.Slider(1, 12, value=config.MIN_HOURS_BETWEEN_POSTS, step=0.5, label="Min hours between posts")
            btn_prefs = gr.Button("Save account preferences")
        acct_msg = gr.Textbox(label="Result")
        acct_table = gr.Dataframe(accounts_table(), headers=["label", "display name", "timezone", "max/day", "gap h", "scopes"],
                                  interactive=False)

    review_outputs = [review_video, covers, caption, state, facts, info, account]
    btn_scan.click(do_scan, None, [cards_md, card_pick, scan_log])
    btn_use.click(do_use_card, card_pick, [idea, topic_state, risk_warn])
    btn_script.click(do_script, [idea, seconds, lang, topic_state, style], [script_box, render_log])
    btn_render.click(do_render, [script_box, voice, seed, music, idea, sub_mode, sub_font, sub_pos, topic_state, bg, speed],
                     [video_out, render_log, job_pick])
    job_pick.change(on_job, job_pick, review_outputs)
    covers.select(do_pick_cover, job_pick, review_outputs)
    btn_ok.click(lambda n, c: do_approve(n, c, True), [job_pick, caption], review_outputs)
    btn_no.click(lambda n, c: do_approve(n, c, False), [job_pick, caption], review_outputs)
    btn_var.click(do_variant, job_pick, job_pick)
    post_fields = [privacy, allow_comment, allow_duet, allow_stitch, commercial, your_brand, branded]
    target_outputs = [direct_box, creator_md, privacy, allow_comment, allow_duet, allow_stitch, creator_state]
    for trigger in (account.change, mode.change):
        trigger(on_post_target, [account, mode, job_pick], target_outputs).then(
            on_disclosure, post_fields, [brand_row, disclosure_md, consent_md])
    for box in (privacy, commercial, your_brand, branded):
        box.change(on_disclosure, post_fields, [brand_row, disclosure_md, consent_md])
    btn_pub.click(do_publish_now, [job_pick, account, mode, caption, creator_state, *post_fields], pub_out)
    btn_status.click(do_check_status, [account, pub_out], pub_out)
    btn_q.click(do_queue, [job_pick, account, mode, creator_state, *post_fields], pub_out).then(queue_rows, None, queue_df)
    btn_resched.click(do_reschedule, [q_id, q_when], queue_df)
    btn_cancel.click(do_cancel, q_id, queue_df)
    btn_refresh.click(queue_rows, None, queue_df).then(slot_info, None, slots_md)
    btn_learn.click(do_learn, None, sched_out).then(slot_info, None, slots_md)
    btn_tasks.click(lambda: scheduler.register_tasks(), None, sched_out)
    btn_run.click(lambda: "\n".join(f"{q['id']}: {q['status']} {q['result']}" for q in scheduler.run_due()) or "Nothing due.",
                  None, sched_out).then(queue_rows, None, queue_df)
    btn_app.click(do_save_app, [key, secret], [key, secret, acct_msg]).then(app_status, None, app_state)
    btn_conn.click(do_connect, label, [acct_msg, acct_table])
    btn_rm.click(do_remove, label, [acct_msg, acct_table])
    btn_prefs.click(do_prefs, [label, tz, max_day, gap], [acct_msg, acct_table])
    # Choices are computed per page load: videos and scans created after startup must appear without a restart.
    ui.load(lambda: gr.update(choices=jobs(), value=(jobs() or [None])[0]), None, job_pick).then(
        on_job, job_pick, review_outputs)
    ui.load(lambda: (cards_markdown()[0], gr.update(choices=cards_markdown()[1])), None, [cards_md, card_pick])
    ui.load(queue_rows, None, queue_df)
    ui.load(lambda: gr.update(choices=background_choices()), None, bg)

if __name__ == "__main__":
    ui.queue(default_concurrency_limit=1).launch(server_name="127.0.0.1", server_port=7860, inbrowser=True,
                                                 allowed_paths=[str(config.OUTPUT_DIR)])
