# AI Agent Team + AI Video Agent

**A team of free AI models does the work. Claude checks it. Nothing gets published until you click Approve.**

Two connected projects:

1. **Agent Team:** an orchestrator on a free model (Gemini Flash-Lite) splits a task and hands each step to team members on free providers (Google AI Studio, OpenRouter, Groq, NVIDIA NIM, or local models via Ollama). **Claude joins as reviewer** through a small MCP bridge to the official Claude Code CLI, capped at 3 calls per task.
2. **AI Video Agent:** a local app that goes from a trending topic to a finished vertical video: script, images, voice, karaoke subtitles, cover. **Measured: an 86-second video in about 3.7 minutes on a laptop with a 4 GB RTX 3050**, all with free, commercially licensed models.

`free models only` · `Claude as reviewer via MCP` · `human approval before publishing` · `MIT licence`

*[Versione italiana più sotto](#in-italiano).*

```
 trending topic ──> script (agent team) ──> images (SD 1.5 + LCM, 4 GB GPU)
                                         ──> voice (Kokoro) ──> subtitles (faster-whisper)
                                         ──> cover ──> [ YOU: Approve ] ──> scheduled post
```

**Why it's built this way:**
- **No surprise bills:** the bridge strips `ANTHROPIC_API_KEY` and never touches the login token, so Claude can't silently switch to paid API billing.
- **Least privilege:** Claude can read, or edit inside one folder. It never gets a shell.
- **No misinformation by default:** every factual claim in a news video needs 2 cited sources, or rendering is blocked. No realistic images or voices of real people.

> **How it was built.** I am not a programmer. I designed the system, set the requirements and the rules, and tested and checked every result. The code was written by Claude Code (Anthropic) under my direction.

---

## 1. Agent Team (this folder)

One **orchestrator** model plans a task and hands each step to a team member running on a free model. **Claude** joins as reviewer.

| Role | Tool the orchestrator calls | Default model (`team.json`) |
|---|---|---|
| Orchestrator | the session itself | Google Gemini Flash-Lite (free tier) |
| Coder | `agent_coder` | configurable |
| Researcher | `agent_researcher` | configurable |
| Generalist | `agent_generalist` | configurable |
| Reviewer | `ask_claude` (MCP) | Claude, through the official Claude Code CLI |

Routes are configured for several free providers (Google AI Studio, OpenRouter, Groq, NVIDIA NIM) and for local models through Ollama. If one model fails, the orchestrator moves the step to another member.

### Design choices worth noting

- **Compliant use of Claude.** `bridge/claude_mcp.py` is a small MCP server that runs the official `claude -p` CLI. It never reads or forwards the login token, and it strips `ANTHROPIC_API_KEY` and similar variables so a call can't switch to paid billing by accident.
- **Least privilege.** In `read` mode Claude can only read and search. `edit` mode adds file edits inside the working folder. Claude never gets shell access through the bridge.
- **Budget limits.** The orchestrator makes at most 3 Claude calls per task.
- **Configuration, not code.** Changing a model or a role is an edit to `team.json`, then `install.ps1`.

### Run it

Requires Windows, Python 3, DeepSeek Harness installed, at least one free API key set inside the harness, and the Claude Code CLI signed in.

1. Copy the harness's shipped `standard` preset file into `harness/standard.agent.cordis.yml` (it is not included here, because it belongs to the harness).
2. Install: `powershell -ExecutionPolicy Bypass -File .\install.ps1`
3. Run one task: `powershell -ExecutionPolicy Bypass -File .\run-team.ps1 "Build X in this folder, then have Claude review it"`
4. End-to-end test (the coder writes a small program, runs it, Claude reviews it): `.\test-team.ps1`

---

## 2. AI Video Agent (`video-agent/`)

A local web interface (Gradio) that goes from **trending topic → script → images → voice → subtitles → cover → approval → scheduled post**, all on free models running on a laptop with a 4 GB GPU.

| Step | Model / tool | Runs on |
|---|---|---|
| Trend scan | Google Trends RSS, news RSS feeds, Hacker News API, GDELT | network |
| Script, cover text, caption, hashtags | Gemini Flash-Lite through the agent team | free tier |
| Images | DreamShaper 8 (SD 1.5) + LCM-LoRA, 6 steps | GPU, 4 GB |
| Motion | ffmpeg zoom/pan to 1080×1920 | CPU |
| Voice | Kokoro v1.0 (English and Italian voices) | CPU |
| Subtitles | faster-whisper word timestamps, karaoke style | CPU |
| Publishing | TikTok official Content Posting API (OAuth with PKCE) | network |

**Measured:** the first full run turned a news trend into an 86-second video in about **3.7 minutes** on an RTX 3050 4 GB.

### Safety and quality rules built in

- **Nothing is published without a human "Approve" click.**
- **News claims need sources:** every factual claim must be backed by at least 2 cited sources, or rendering is blocked.
- **No deepfakes:** no realistic AI images or voices of real people; news images are symbolic.
- **High-risk topics** (wars, elections, health, disasters) are tagged and can be skipped automatically.
- **Licences checked:** only models that allow commercial use; models with non-commercial licences were rejected.
- **Official APIs only:** no scraping of sites whose terms forbid it.
- **Secrets encrypted** on the PC with Windows DPAPI, never stored in plain text.
- **Posting limits** per account (max 3 per day, minimum spacing), and a missed slot is never posted late.

### Run it

```
cd video-agent
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python download_models.py   # about 3.5 GB
.venv\Scripts\python app.py               # opens http://127.0.0.1:7860
```
Offline tests: `.venv\Scripts\python -m unittest discover tests`

---

## In italiano

Progetto personale in due parti:

1. **Agent Team.** Un modello "orchestratore" divide un compito in passi e li assegna a più agenti su modelli AI gratuiti (Gemini, Groq, OpenRouter, modelli locali). Claude fa da revisore, collegato in modo conforme ai termini d'uso tramite un piccolo server MCP.
2. **AI Video Agent.** Un'interfaccia locale che, partendo da un tema di tendenza, produce un video verticale completo: testo, immagini, voce, sottotitoli e copertina. Il video viene pubblicato su TikTok tramite le API ufficiali solo dopo l'approvazione manuale. Il primo test ha prodotto un video di 86 secondi in circa 3,7 minuti su un portatile con GPU da 4 GB.

**Come è stato realizzato:** non sono un programmatore. Ho progettato il sistema, definito requisiti e regole (fonti verificate, niente deepfake, licenze commerciali, approvazione umana) e testato i risultati. Il codice è stato scritto da Claude Code sotto la mia guida.
