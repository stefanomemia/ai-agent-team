# AI Video Agent (TikTok)

A local GUI that:
1. Scans trending topics daily.
2. Turns an idea or a trend card into a finished vertical video: 1080×1920, 30 fps, H.264 + AAC, burned-in word-highlight captions.
3. Makes cover thumbnails and the post caption.
4. Waits for **your approval**.
5. Schedules and publishes to your TikTok accounts through **TikTok's official Content Posting API**.

Everything runs free on this PC. The script and caption step uses the free Gemini tier through DeepSeek Harness.

## Pipeline and models (all free, commercial use allowed)

| Step | Model / tool | Runs on | Licence |
|---|---|---|---|
| Trend scan (stories from regions that speak the channel language score +2; English channel = US, UK and global feeds, Italian channel adds Google Trends IT + ANSA) | Google Trends RSS (US / GB / IT), ANSA / BBC / Guardian / Al Jazeera / The Verge / TechCrunch / Product Hunt RSS, Hacker News API, GDELT | network | Public feeds and open APIs |
| Script + cover text + caption + hashtags (one call) | Gemini `gemini-flash-lite-latest` through DeepSeek Harness (`agent-team`) | Google free tier | You own the outputs |
| Images | DreamShaper 8 (SD 1.5) + LCM-LoRA, 6 steps, 576×1024 | RTX 3050 4 GB | CreativeML OpenRAIL-M / OpenRAIL++ |
| Motion | ffmpeg Ken-Burns zoom/pan → 1080×1920 | CPU | — |
| Voice | Kokoro v1.0 through `kokoro-onnx`. **English is the default** (`af_heart`, Kokoro's highest-rated voice; also `af_bella`, `am_michael`, `am_fenrir`, `bf_emma`, `bm_george`). Italian is selectable (`if_sara`, `im_nicola`). | CPU | Apache-2.0 |
| Captions | faster-whisper `small` word timestamps → karaoke or classic subtitles | CPU | MIT |
| Covers | 3 variants: sharpest scenes + hook text inside TikTok's safe zone | CPU | — |
| Music | None by default; you can add your own **royalty-free** file | — | Your responsibility |

**Considered and rejected:**
- **SDXL-Turbo / SD-Turbo:** restricted or non-commercial licences.
- **MusicGen:** CC-BY-NC weights.
- **Local text-to-video** (Wan 2.1 needs about 8 GB VRAM): doesn't fit a 4 GB GPU. A Google Colab notebook running Wan 2.1 (Apache-2.0) is the realistic manual option.
- **Free cloud video generators:** usually watermarked and/or non-commercial on free plans, so none are integrated.

## Measured on this PC (RTX 3050 4 GB, 16 GB RAM)

The first end-to-end run took trend card "Microsoft Outlook/Teams outage" (3 outlets) and produced an 86 s Italian video in about **3.7 minutes**:

| Stage | Time |
|---|---|
| script (Gemini, including one news-safety rewrite) | 12 s |
| images (11 scenes) | 114 s |
| voice | 35 s |
| captions | 19 s |
| assembly | 48 s |
| covers | 5 s |
| apply chosen cover | about 30 s |

Free Gemini daily caps limit how many videos you can make per day, roughly 10–20 on Flash-Lite. Add more free keys (Groq, OpenRouter) in DeepSeek Harness to raise that.

## Setup (one time)

```bash
cd video-agent
```
```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python.exe download_models.py
```
This downloads about 3.5 GB into `models\`. The DeepSeek Harness team must also be installed with a working Gemini key (see `..\README.md`).

Run the GUI (or double-click `start.bat`):
```bash
.venv\Scripts\python.exe app.py
```
Install the daily 07:00 trend scan and the 10-minute post runner. This creates two Windows scheduled tasks for your user (`AIVideoAgent-TrendScan`, `AIVideoAgent-PostRunner`); remove them with `cli.py unregister-tasks`.
```bash
.venv\Scripts\python.exe cli.py register-tasks 07:00
```

## Using it

0. **Trends:** click **Scan now** or wait for 07:00. Each card shows the headline, why it's trending, a hook and angle, a risk tag, a freshness deadline and **source links**. Click **Use this topic →**. Under *Channel profile*, set your niche keywords, regions, language and whether to skip high-risk topics.
1. **Create:** choose length (over 60 s for Creator Rewards), language, voice and subtitle style (karaoke or classic, font, position). Click **Write script**, edit it if you want, then **Render**.
2. **Review & publish:**
   - Click a **cover variant**. It gets baked in as the video's first frame, because TikTok's API only lets you pick a cover *timestamp*, not upload an image.
   - Edit the caption, then click **Approve**.
   - Click **Add to queue** (best time) or **Publish now**.
   - For another account, click **Make variant**: new hook, wording and visuals.
3. **Schedule:** see every queued, sent, missed or blocked post. Reschedule (`YYYY-MM-DD HH:MM` in the account's timezone), cancel, run due posts, or learn the best hours.
4. **Accounts:** set up the TikTok developer app, connect accounts, and set the timezone, posts per day and minimum gap per account.

## Story videos over gameplay (e.g. Minecraft parkour)

- In **Create**, set **Style = Story** to get an original, fictional storytime script. The caption is marked "(fictional story)".
- Then pick a **Background** clip: any `.mp4/.mkv/.mov/.webm` you put in `video-agent\backgrounds\`.
  - The clip is cropped to vertical, its own audio is muted, and it loops if it's shorter than the narration.
  - Each video starts at a random point in the clip.
- **Use footage you recorded yourself.** In Minecraft, record with Xbox Game Bar (`Win+Alt+R`); a few minutes of parkour is plenty.
  - Mojang's usage guidelines allow monetized gameplay videos.
  - Don't download other creators' "parkour background" uploads: that is their copyright and an unoriginal-content flag on TikTok.
- No background clips are included in this repository (they are large). `tools\make_voxel_background.py` generates an **original** parkour run (first-person sprint and jumps over floating blocks, no game assets), free to monetize:
  `.venv\Scripts\python.exe tools\make_voxel_background.py --seconds 120 --seed 2 --out backgrounds\voxel_parkour_02.mp4` (about 1 minute for 2 minutes of footage).
- CLI example: `cli.py make "idea" --story --voice bf_emma --background parkour.mp4 --subs-position middle`

## Voice speed

Kokoro at speed 1.0–1.05 measured about 2.2 words/s on real scripts, which is too slow for TikTok. The default is now **1.2**, and long pauses are trimmed to 0.3 s, giving about 3.5 words/s. Adjust it with the **Voice speed** slider in Create.

Renders also opt out of Windows "efficiency mode" throttling: a background-launched render had taken 167 s for the voice step, and now takes about 31 s.

## Publishing to TikTok (official API only)

1. Create a free developer account at **developers.tiktok.com** and create an app with **Login Kit**, **Content Posting API** and, optionally, **Display API** (for best-time learning). Set it to Desktop, with redirect URI `http://localhost:3455/callback/`.
2. Paste the **Client key / secret** in the Accounts tab. They are encrypted with Windows DPAPI on this PC. Never paste them in a chat.
3. Click **Connect account** for each account you own. The owner signs in on TikTok's own page.
4. Modes:
   - **draft:** the video goes to the account's TikTok inbox, and you finish and post it in the app.
   - **direct:** posts at the slot with the **AI-generated** label. Until TikTok **audits** your app, direct posts can only be **private (SELF_ONLY)**.
5. **Direct-post screen** (built to TikTok's content-sharing guidelines, which the app audit checks):
   - Picking an account fetches fresh `creator_info` and shows "Posting as **nickname** (@username)". If TikTok says the account can't post right now, the screen says so.
   - **Who can view:** only the options TikTok returns for that account, with **no preselected value**.
   - **Allow comments / Duet / Stitch:** all off by default. If the creator turned one off in TikTok, it's greyed out.
   - **Disclose video content:** off by default. When on, pick **Your brand** ("Promotional content" label) and/or **Branded content** ("Paid partnership" label). Branded content can't be private.
   - The required declaration (**Music Usage Confirmation**, plus **Branded Content Policy** when relevant) sits above the buttons.
   - Videos longer than the account's max duration are blocked.
   - After upload the app polls the post status for up to 60 s. **Check post status** refreshes it later.
   - Queued direct posts store these choices, and at the slot the app re-fetches `creator_info` and re-checks them. If an option is no longer allowed, the post fails visibly instead of being changed silently.

## Scheduling: how it works and its limits

- TikTok's API has **no "publish at" field**, so this PC publishes queued posts itself, checking every 10 minutes. The **PC must be on and online** at the slot. A slot that's more than 20 minutes late is marked **MISSED** in the Schedule tab and is **never posted late**.
- **Starting slots** are defaults for the audience's timezone (Europe/Rome: 07:30, 13:00, 19:00, 21:30). They are labelled as defaults, not data.
- **Learning:** **Learn best hours** pulls each account's video stats (Display API, scope `video.list`). It only replaces the defaults after **20+ posts**; the sample size is shown.
- **Limits:** 1–3 posts per day per account (default 3), at least 2 hours apart, and different accounts at least 45 minutes apart, because posting from several accounts at the same moment looks coordinated.
- **Trend videos expire:** each one has a freshness deadline (48 h, or 24 h for high-risk topics), and the queue flags slots that fall after it.

## News, scandals and geopolitics: safety rules (read this)

- Every factual claim in a news video must be backed by **at least 2 of the cited sources**. Rendering is **blocked** until unsupported claims are fixed or removed. Sources and the claim-to-source mapping are shown in the Review tab.
- Allegations about real people or companies are always phrased as **"reported by <outlet>"**, never as fact (defamation risk). No claims about private individuals.
- **No realistic AI images or voices of real people.** News images are symbolic: places, objects, maps. TikTok's synthetic-media rules ban deepfakes of real people.
- **HIGH RISK** tag (war, elections, health, disasters, deaths, scandals, arrests): TikTok often limits reach and monetization on these topics, and misinformation strikes can **ban the account**. Check these extra carefully, or turn on `avoid_high_risk` in the channel profile.
- Sources deliberately **not** used:
  - **TikTok Creative Center:** its terms forbid automated access.
  - **Reddit:** its Data API terms require a registered OAuth app.
  - **HTML scraping** of any site.
- Betting, "where to watch live" and obituary items are filtered out.

## Monetization: honest expectations

- **Creator Rewards** requires 10,000 followers, 100,000 views in the last 30 days, an 18+ account in an eligible country, and videos **over 1 minute** that are **original**.
- Mass-produced, low-effort AI slideshow videos are often flagged as unoriginal and earn nothing, or get the account's reach throttled. Use this as a drafting assistant: pick strong topics, check facts, edit the script, and keep each account in one niche.
- The same video file **cannot** be sent to two accounts (duplicates look like spam and aren't eligible). Use **Make variant**. Nothing is ever published without your **Approve** click.

## Files

| Path | What |
|---|---|
| `app.py` / `start.bat` | Gradio GUI (http://127.0.0.1:7860) |
| `cli.py` | `scan`, `run-queue`, `learn`, `make`, `register-tasks`, `unregister-tasks` |
| `va/trends.py` | Feeds → clusters → scored topic cards (≥2 sources) → `data/trends/*.json`; history in `data/topic_history.json` |
| `va/script_writer.py` | Script, cover text, caption and hashtags through DeepSeek Harness; news mode with cited claims |
| `va/images.py`, `va/tts.py`, `va/captions.py`, `va/assemble.py`, `va/thumbnail.py` | Media steps |
| `va/pipeline.py` | Orchestration + per-stage timings in `output/<job>/meta.json` |
| `va/tiktok.py` | OAuth (PKCE) + Content Posting API (inbox draft / direct post, chunked upload, status) |
| `va/scheduler.py` | Queue, best-time slots, runner, learning, Windows tasks |
| `va/ledger.py` | Approval / duplicate / cap / spacing checks (`data/publish_log.json`) |
| `va/secure_store.py` | DPAPI-encrypted secrets (`data/secrets.dpapi`) |
| `tests/test_core.py` | Offline tests: `.venv\Scripts\python.exe -m unittest discover tests` |
