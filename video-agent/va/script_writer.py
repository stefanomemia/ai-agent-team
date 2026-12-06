"""Idea (optionally a trending news topic with sources) -> structured TikTok script, via DeepSeek Harness headless.

Going through the harness keeps the Gemini key inside the harness credential store; this code never sees it.
One LLM call produces script + cover text + post caption + hashtags, to stay inside free-tier daily caps.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config

CAPTION_LIMIT = 2200  # TikTok post title/caption limit (UTF-16 units; we count characters conservatively)
AI_DISCLOSURE = {"English": "🤖 AI-generated video", "Italiano": "🤖 Video generato con IA"}


@dataclass
class Scene:
    narration: str
    image_prompt: str


@dataclass
class Claim:
    text: str
    sources: list[str]


@dataclass
class Script:
    title: str
    hook: str
    scenes: list[Scene]
    caption: str
    hashtags: list[str] = field(default_factory=list)
    language: str = "English"
    cover_text: str = ""
    claims: list[Claim] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)  # [{title, url, outlet}] the news mode was grounded on
    risk: str = "low"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @staticmethod
    def from_json(text: str) -> "Script":
        raw = json.loads(text)
        scenes = [Scene(narration=str(s["narration"]).strip(), image_prompt=str(s["image_prompt"]).strip())
                  for s in raw["scenes"] if str(s.get("narration", "")).strip()]
        if not scenes:
            raise ValueError("script has no scenes with narration")
        return Script(
            title=str(raw.get("title", "")).strip(),
            hook=str(raw.get("hook", "")).strip(),
            scenes=scenes,
            caption=str(raw.get("caption", "")).strip(),
            hashtags=[str(h).strip().lstrip("#").replace(" ", "") for h in raw.get("hashtags", []) if str(h).strip()],
            language=str(raw.get("language", "English")),
            cover_text=str(raw.get("cover_text", "")).strip(),
            claims=[Claim(str(c.get("text", "")), [str(u) for u in c.get("sources", [])]) for c in raw.get("claims", [])],
            sources=list(raw.get("sources", [])),
            risk=str(raw.get("risk", "low")),
        )

    def full_narration(self) -> str:
        return " ".join(s.narration for s in self.scenes)

    def post_caption(self) -> str:
        """Caption + hashtags + AI disclosure, trimmed to TikTok's limit."""
        tags = " ".join("#" + h for h in self.hashtags[:5])
        disclosure = AI_DISCLOSURE.get(self.language, AI_DISCLOSURE["English"])
        body = self.caption.strip()
        room = CAPTION_LIMIT - len(tags) - len(disclosure) - 4
        return f"{body[:room]}\n\n{tags}\n{disclosure}".strip()

    def unsupported_claims(self) -> list[str]:
        """News safety: every factual claim needs >= 2 distinct sources that were actually provided."""
        if not self.sources:
            return []
        known = {s.get("url") for s in self.sources}
        bad = []
        for c in self.claims:
            # Small models under-cite, so a source also counts when its own title/summary carries the claim's key terms.
            backing = {u for u in c.sources if u in known} | {
                s["url"] for s in self.sources if _supports(c.text, s.get("title", "") + " " + s.get("summary", ""))}
            if len(backing) < 2:
                bad.append(c.text)
        return bad


_STOP = set("""the a an of to in on for and or with by at from as is are was were be been has have had its it this that
these those after over into about than says said also still new il lo la i gli le un una di da del della dei delle in con per
su tra fra e o che non si al alla ai nel nella è sono ha hanno""".split())


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ0-9]{4,}", text.lower()) if w not in _STOP}


def _supports(claim: str, source_text: str, need: float = 0.5, min_hits: int = 3) -> bool:
    """Lexical support: at least half of the claim's key terms (and 3+) appear in the source's own text."""
    terms = _terms(claim)
    if not terms:
        return False
    hits = len(terms & _terms(source_text))
    return hits >= min_hits and hits / len(terms) >= need


BASE_RULES ="""You are a TikTok scriptwriter. Do NOT call any tools. Reply with ONE JSON object only, no markdown fences, no commentary.
Schema:
{"title": str, "hook": str, "cover_text": str, "scenes": [{"narration": str, "image_prompt": str}], "caption": str, "hashtags": [str], "claims": [{"text": str, "sources": [url]}], "language": str}
Rules:
- "narration" is spoken voice-over in {language}; the FIRST scene's narration must start with the hook (curiosity or stakes, under 2 seconds).
- Total narration about {words} words (~{seconds} seconds at 2.7 words/second), split into {n_scenes} scenes of similar length.
- "cover_text": 3-6 punchy words in {language} for the thumbnail. Must be accurate, no misleading clickbait.
- "image_prompt" is ENGLISH, a vivid vertical-frame Stable Diffusion description: subject, setting, lighting, style, camera. NEVER depict or name real people (no politicians, celebrities, victims); use symbolic or illustrative scenes, objects, maps, places. No text, logos, flags of violence, gore, or copyrighted characters/brands.
- Content must be original and factually careful: no invented statistics, no medical/financial promises, safe for TikTok community guidelines.
- "caption" in {language}: a hook line, then 1-2 short lines of context, then a call to action question. Under 300 characters.
- "hashtags": 3-5 tags without '#': one broad, the rest niche/topic tags{trending}. No #fyp/#viral spam.
- "claims": list every factual claim the narration makes, each with the source URLs that support it (empty list allowed for non-news ideas).
{news}{variant}"""

NEWS_RULES = """NEWS MODE - this video is about a real current topic. Extra rules, mandatory:
- Use ONLY facts present in the SOURCES below. Every factual claim must be supported by at least 2 different source URLs from that list; drop any claim you cannot support twice.
- Build the narration around the core facts that SEVERAL sources share (usually what their headlines agree on), phrased at that level of detail. Skip numbers, quotes and details that only one source mentions. Fill the remaining time with clearly non-factual framing: why it matters, what to watch next, a question to the audience.
- In "claims", list for each claim EVERY source URL whose title or summary supports it (not just one).
- Attribute: say "according to <outlet>" / "<outlet> reports" for anything contested. Allegations of wrongdoing by real people or companies must be phrased as "reported by <outlet>", never as established fact.
- No claims about private individuals. Do not speculate about motives, guilt, or outcomes. Neutral tone on politics, war, elections, health or tragedies.
- Image prompts must be symbolic (places, objects, abstract scenes), never realistic depictions of the real people involved.
SOURCES:
{sources}
"""


STORY_RULES = """STORY MODE - an ORIGINAL, FICTIONAL, fun short story told by a narrator over gameplay footage. Extra rules:
- First person, casual spoken style, like telling a friend. Strong hook in the first sentence, escalating funny situation, a twist, and a punchline ending. No moral lecture.
- Completely made up: no real people, no real brands as characters, no copying or retelling existing stories, posts, films or games.
- Family-friendly: no sex, no slurs, no self-harm, no dangerous challenges anyone could copy.
- "claims" must be an empty list. "image_prompt" may be an empty string (the background is gameplay video).
- "caption" must make clear it is a fictional story (e.g. ends with "(fictional story)").
"""


def _pinned_settings() -> Path:
    """Copy of the user's harness settings with the default model pinned to the script model.

    A default model saved in the Harness app (settings layer) overrides composition config, so the agent
    points the headless run at this copy instead of touching the user's own choice. Keys live in a separate
    credentials file and are not copied.
    """
    import yaml

    src = Path.home() / ".dsh" / "settings.yaml"
    data = yaml.safe_load(src.read_text(encoding="utf-8")) if src.exists() else {}
    data = data or {}
    data["agent-default-model"] = {"provider": config.SCRIPT_PROVIDER, "model": config.SCRIPT_MODEL}
    dst = config.DATA_DIR / "harness-settings.yaml"
    dst.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return dst


def _harness_patch(system_prompt: str) -> Path:
    indented = "\n".join("      " + line for line in system_prompt.splitlines())
    settings = _pinned_settings().as_posix()
    patch = f"""- id: settings
  config:
    path: '{settings}'
    watch: false
- id: agent-default-model
  config:
    provider: '{config.SCRIPT_PROVIDER}'
    model: '{config.SCRIPT_MODEL}'
- id: system-prompt
  config:
    personaSuffix: ''
    personaPrefix: |-
{indented}
"""
    fd, name = tempfile.mkstemp(prefix="video-agent-", suffix=".patch.yml")
    os.close(fd)
    path = Path(name)
    path.write_text(patch, encoding="utf-8")
    return path


def ask_llm(system_prompt: str, user_text: str, timeout_s: int = 600) -> str:
    """One headless DeepSeek Harness run on the free Gemini route; returns the final answer text."""
    if not config.HARNESS_BIN.exists():
        raise RuntimeError("Harness CLI runtime missing: run agent-team\\install.ps1 first.")
    patch = _harness_patch(system_prompt)
    workdir = config.OUTPUT_DIR / "_llm"
    workdir.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
    env["DSH_PERMISSION_MODE"] = "read-only"
    try:
        proc = subprocess.run(
            [str(config.HARNESS_NODE), str(config.HARNESS_BIN), "--profile", "headless", "--patch", str(patch),
             "--json", user_text],
            cwd=workdir, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_s, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    finally:
        patch.unlink(missing_ok=True)
    final = ""
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "final":
            final = event.get("text", "")
    if not final:
        err = [l for l in proc.stderr.strip().splitlines() if l.strip()]
        raise RuntimeError("LLM call failed: " + (err[-1][:500] if err else f"exit {proc.returncode}, no output"))
    return final


def extract_json(text: str) -> str:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*([\[{].*[\]}])\s*```", text, re.S)
    if fence:
        return fence.group(1)
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise ValueError(f"no JSON in model reply: {text[:300]}")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    return text[start:end + 1]


def _fill(template: str, values: dict) -> str:
    # str.format would choke on the literal JSON braces in the schema.
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def write_script(idea: str, seconds: int = 65, language: str = "English", variant_of: Script | None = None,
                 sources: list[dict] | None = None, trending_tags: list[str] | None = None,
                 risk: str = "low", drop_claims: list[str] | None = None, style: str = "explainer") -> Script:
    n_scenes = max(4, min(14, round(seconds / 6)))
    news = STORY_RULES if style == "story" else ""
    if sources:
        listing = "\n".join(f"- [{s.get('outlet', '')}] {s.get('title', '')} :: {s.get('summary', '')[:400]} :: {s['url']}"
                            for s in sources)
        news = _fill(NEWS_RULES, {"sources": listing})
        if drop_claims:
            news += ("A previous draft made these claims that are NOT supported by 2 different sources. Leave them out "
                     "entirely (or replace with something 2 sources state):\n- " + "\n- ".join(drop_claims) + "\n")
    variant = ""
    if variant_of is not None:
        variant = ("This is a VARIANT for a different account: same topic, but a NEW hook, NEW wording, different "
                   "scene order/angles, different image prompts and cover text than this previous version:\n"
                   + variant_of.to_json())
    trending = f"; prefer relevant ones from this trending list if they truly fit: {', '.join(trending_tags)}" \
        if trending_tags else ""
    # 2.7 words/s matches Kokoro at tts.DEFAULT_SPEED after pause trimming.
    prompt = _fill(BASE_RULES, {"language": language, "words": int(seconds * 2.7), "seconds": seconds,
                                "n_scenes": n_scenes, "news": news, "variant": variant, "trending": trending})
    target = int(seconds * 2.7)
    script = Script.from_json(extract_json(ask_llm(prompt, f"Video idea: {idea}")))
    words = len(script.full_narration().split())
    if not target * 0.9 <= words <= target * 1.2:
        # Flash-Lite misses length both ways (measured 317 and 127 words for a 175-word brief): one correction pass.
        how = "Cut it down" if words > target else "Expand it (more funny detail, same plot)"
        script = Script.from_json(extract_json(ask_llm(prompt, (
            f"Video idea: {idea}\nYour previous draft was {words} words, but it must be about {target} words. "
            f"{how} to {target} words total, keeping the best hook and punchline:\n{script.to_json()}"))))
    script.language = language
    script.sources = sources or []
    script.risk = risk
    return script
