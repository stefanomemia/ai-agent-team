"""Daily hot-topic scan from free, terms-compliant sources -> scored topic cards with >=2 sources each.

Sources: Google Trends daily RSS (public feed), publisher RSS feeds, Hacker News official API, GDELT DOC API
(open data), Product Hunt RSS. Deliberately NOT used: TikTok Creative Center (terms forbid automated access),
Reddit (its Data API terms require a registered OAuth app; add one later if wanted), any HTML scraping.
"""
from __future__ import annotations

import email.utils
import hashlib
import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config
from .script_writer import ask_llm, extract_json

UA = "ai-video-agent/1.0 (personal trend digest)"
TRENDS_DIR = config.DATA_DIR / "trends"
HISTORY = config.DATA_DIR / "topic_history.json"
CHANNEL = config.DATA_DIR / "channel.json"
HISTORY_DAYS = 14

FEEDS = {
    # name: (url, kind, region)
    "Google Trends IT": ("https://trends.google.com/trending/rss?geo=IT", "trends", "IT"),
    "Google Trends US": ("https://trends.google.com/trending/rss?geo=US", "trends", "US"),
    "Google Trends GB": ("https://trends.google.com/trending/rss?geo=GB", "trends", "GB"),
    "ANSA": ("https://www.ansa.it/sito/ansait_rss.xml", "news", "IT"),
    "BBC World": ("https://feeds.bbci.co.uk/news/world/rss.xml", "news", "INT"),
    "The Guardian World": ("https://www.theguardian.com/world/rss", "news", "INT"),
    "Al Jazeera": ("https://www.aljazeera.com/xml/rss/all.xml", "news", "INT"),
    "The Verge": ("https://www.theverge.com/rss/index.xml", "tech", "INT"),
    "TechCrunch": ("https://techcrunch.com/feed/", "tech", "INT"),
    "Product Hunt": ("https://www.producthunt.com/feed", "launch", "INT"),
}

HIGH_RISK = re.compile(
    r"\b(war|guerra|attack|attacco|strike|missile|bomb|killed|morti|dead|death|shooting|terror|hostage|invasion|"
    r"election|elezioni|vote|voto|referendum|president|premier|minister|ministro|government|governo|"
    r"vaccine|vaccino|virus|cancer|disease|outbreak|epidemic|health|salute|drug|"
    r"earthquake|terremoto|flood|alluvione|crash|disaster|tragedy|tragedia|murder|omicidio|abuse|suicide|"
    r"scandal|scandalo|arrest|arrestato|indicted|charged|lawsuit|fraud|frode|corruption|corruzione)\b", re.I)
# Never turned into videos: gambling/betting promos, live-stream piracy bait, obituaries of private people.
EXCLUDE = re.compile(r"\b(odds|picks|prediction|pronostic\w*|scommess\w*|betting|bet365|casino|"
                     r"en vivo|live stream|dove vedere|dónde ver|where to watch|streaming gratis|obituary|necrolog\w*)\b",
                     re.I)
MEDIUM_RISK = re.compile(r"\b(stock|crypto|bitcoin|market|borsa|lawsuit|ban|tariff|dazi|sanction|sanzioni|protest)\b", re.I)
STOP = set("""a an the of to in on for and or with by at from as is are was were be been it its this that these those
new news live update updates says said after over into about how why what who will can could more than vs video
il lo la i gli le un una di da del della dei delle in con per su tra fra e o che non si al alla ai nel nella è""".split())


@dataclass
class Item:
    source: str
    kind: str
    title: str
    url: str
    summary: str = ""
    published: float = 0.0
    traffic: int = 0
    region: str = ""


# Regions whose audience speaks the channel language: their stories get a score bonus so an English channel
# leads with US/UK/global topics and an Italian one with Italian topics. Other regions still compete.
LANGUAGE_REGIONS = {"English": {"US", "GB", "INT"}, "Italiano": {"IT"}}
LANGUAGE_BONUS = 2.0


@dataclass
class Topic:
    key: str
    headline: str
    items: list[Item]
    score: float
    risk: str
    why: str = ""
    hook: str = ""
    angle: str = ""
    hashtags: list[str] = field(default_factory=list)
    scanned_at: float = 0.0
    fresh_until: float = 0.0

    def sources(self) -> list[dict]:
        seen, out = set(), []
        for it in self.items:
            if it.url and it.url not in seen and it.kind != "trends":
                seen.add(it.url)
                out.append({"outlet": it.source, "title": it.title, "url": it.url, "summary": it.summary})
        return out


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(text or ""))).strip()


def _date(text: str) -> float:
    try:
        return email.utils.parsedate_to_datetime(text).timestamp()
    except Exception:
        return time.time()


def _rss(name: str, url: str, kind: str) -> list[Item]:
    root = ET.fromstring(_get(url))
    ns = {"ht": "https://trends.google.com/trending/rss", "atom": "http://www.w3.org/2005/Atom"}
    items = []
    for node in root.iter("item"):
        title = _clean(node.findtext("title"))
        if not title:
            continue
        traffic = 0
        t = node.findtext("ht:approx_traffic", default="", namespaces=ns)
        if t:
            traffic = int(re.sub(r"[^0-9]", "", t) or 0)
        summary = _clean(node.findtext("description") or "")
        link = node.findtext("link") or ""
        if kind == "trends":
            # Trends items carry their own news articles: keep them as real sources.
            for news in node.findall("ht:news_item", ns):
                n_title = _clean(news.findtext("ht:news_item_title", default="", namespaces=ns))
                n_url = news.findtext("ht:news_item_url", default="", namespaces=ns)
                n_src = news.findtext("ht:news_item_source", default="", namespaces=ns)
                if n_url:
                    items.append(Item(n_src or name, "news", n_title, n_url, "", _date(node.findtext("pubDate")),
                                      traffic))
            link = ""
        items.append(Item(name, kind, title, link.strip(), summary[:500], _date(node.findtext("pubDate") or ""), traffic))
    for entry in root.findall("atom:entry", ns):  # Atom feeds (The Verge, Product Hunt)
        title = _clean(entry.findtext("atom:title", default="", namespaces=ns))
        link_el = entry.find("atom:link", ns)
        link = link_el.get("href", "") if link_el is not None else ""
        summary = _clean(entry.findtext("atom:summary", default="", namespaces=ns)
                         or entry.findtext("atom:content", default="", namespaces=ns))
        published = entry.findtext("atom:published", default="", namespaces=ns) or entry.findtext("atom:updated", default="", namespaces=ns)
        ts = time.time()
        try:
            ts = time.mktime(time.strptime(published[:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            pass
        if title:
            items.append(Item(name, kind, title, link, summary[:500], ts))
    return items


def _hacker_news(limit: int = 30) -> list[Item]:
    ids = json.loads(_get("https://hacker-news.firebaseio.com/v0/topstories.json"))[:limit]
    out = []
    for i in ids:
        it = json.loads(_get(f"https://hacker-news.firebaseio.com/v0/item/{i}.json"))
        if it and it.get("title"):
            out.append(Item("Hacker News", "tech", it["title"], it.get("url") or f"https://news.ycombinator.com/item?id={i}",
                             "", float(it.get("time", time.time())), int(it.get("score", 0))))
    return out


def gdelt_count(query: str) -> tuple[int, list[Item]]:
    """Corroboration from GDELT (open data): how many distinct outlets covered the topic in 24h."""
    q = urllib.parse.quote(query)
    url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={q}&mode=artlist&format=json&timespan=24h&maxrecords=50&sort=hybridrel"
    try:
        data = json.loads(_get(url, timeout=25) or b"{}")
    except Exception:
        return 0, []
    arts = data.get("articles", [])
    domains = {a.get("domain") for a in arts}
    items = [Item(a.get("domain", "GDELT"), "news", _clean(a.get("title", "")), a.get("url", ""), "",
                  time.time()) for a in arts[:6]]
    return len(domains), items


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[A-Za-zÀ-ÿ0-9]{3,}", text.lower())
    return {w for w in words if w not in STOP}


def _cluster(items: list[Item]) -> list[list[Item]]:
    clusters: list[tuple[set[str], list[Item]]] = []
    for it in sorted(items, key=lambda i: -i.traffic):
        toks = _tokens(it.title)
        if not toks:
            continue
        best, best_sim = None, 0.0
        for c in clusters:
            inter = len(toks & c[0])
            sim = inter / min(len(toks), len(c[0]))
            if inter >= 2 and sim > best_sim or (it.kind == "trends" and inter >= 1 and sim > best_sim):
                best, best_sim = c, sim
        if best is not None and best_sim >= 0.34:
            best[0].update(toks)
            best[1].append(it)
        else:
            clusters.append((set(toks), [it]))
    return [c[1] for c in clusters]


def _risk(text: str) -> str:
    if HIGH_RISK.search(text):
        return "HIGH"
    if MEDIUM_RISK.search(text):
        return "medium"
    return "low"


def channel_profile() -> dict:
    if CHANNEL.exists():
        return json.loads(CHANNEL.read_text(encoding="utf-8"))
    profile = {"niche_keywords": ["tech", "AI", "science", "space", "gadgets"], "regions": ["US", "GB", "INT"],
               "language": "English", "avoid_high_risk": False}
    CHANNEL.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return profile


def _history() -> dict[str, float]:
    if not HISTORY.exists():
        return {}
    cutoff = time.time() - HISTORY_DAYS * 86400
    return {k: v for k, v in json.loads(HISTORY.read_text(encoding="utf-8")).items() if v > cutoff}


def mark_used(keys: list[str]) -> None:
    hist = _history()
    for k in keys:
        hist[k] = time.time()
    HISTORY.write_text(json.dumps(hist, indent=2), encoding="utf-8")


def _key(cluster: list[Item]) -> str:
    toks = sorted(_tokens(" ".join(i.title for i in cluster)))[:8]
    return hashlib.sha1(" ".join(toks).encode()).hexdigest()[:16]


def _lenient_objects(text: str) -> list[dict]:
    """Parse every well-formed top-level {...} object; free-tier models sometimes emit one broken card."""
    try:
        data = json.loads(extract_json(text))
        return [d for d in (data if isinstance(data, list) else [data]) if isinstance(d, dict)]
    except (ValueError, json.JSONDecodeError):
        pass
    out, depth, start, in_str, esc = [], 0, -1, False, False
    for i, ch in enumerate(text):
        if in_str:
            esc = (ch == "\\") and not esc
            if ch == '"' and not esc:
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(text[start:i + 1])
                    if isinstance(obj, dict):
                        out.append(obj)
                except json.JSONDecodeError:
                    continue
    return out


CARD_PROMPT ="""You are a careful news editor for a short-video channel. Do NOT call tools. Reply with ONE JSON array only.
For each topic below (keep the same "id"), return {"id": str, "headline": str, "why": str, "hook": str, "angle": str, "hashtags": [str]}.
- headline: neutral, factual, max 12 words, in {language}. why: one sentence on why it is trending, citing outlets by name.
- hook: a curiosity-driven but ACCURATE opening line in {language}; angle: how to explain it in 60-90s for a general audience.
- hashtags: 3-5 without '#'. Allegations must be framed as "reported by <outlet>". Never target private individuals.
Topics:
{topics}"""


def scan(top_n: int = 8, use_llm: bool = True, log=print) -> Path:
    t0 = time.time()
    profile = channel_profile()
    items: list[Item] = []
    for name, (url, kind, region) in FEEDS.items():
        if region not in profile.get("regions", ["US", "GB", "INT"]) and region != "INT":
            continue
        try:
            got = _rss(name, url, kind)
            for it in got:
                it.region = region
            items += got
            log(f"{name}: {len(got)} items")
        except Exception as exc:
            log(f"{name}: skipped ({type(exc).__name__}: {str(exc)[:80]})")
    try:
        hn = _hacker_news()
        for it in hn:
            it.region = "INT"
        items += hn
        log(f"Hacker News: {len(hn)} items")
    except Exception as exc:
        log(f"Hacker News: skipped ({exc})")

    recent = [i for i in items if time.time() - i.published < 48 * 3600]
    hist = _history()
    niche = [k.lower() for k in profile.get("niche_keywords", [])]
    home = LANGUAGE_REGIONS.get(profile.get("language", "English"), set())
    scored: list[Topic] = []
    for cluster in _cluster(recent):
        key = _key(cluster)
        if key in hist:
            continue
        outlets = {i.source for i in cluster}
        text = " ".join(i.title + " " + i.summary for i in cluster)
        if EXCLUDE.search(text):
            continue
        age_h = (time.time() - max(i.published for i in cluster)) / 3600
        traffic = max(i.traffic for i in cluster)
        fit = sum(1 for k in niche if k in text.lower())
        score = (2.0 * len(outlets) + min(traffic, 500000) ** 0.5 / 50 + max(0.0, 2.0 - age_h / 12)
                 + 1.5 * min(fit, 3) + (1.0 if any(i.kind == "trends" for i in cluster) else 0.0)
                 + (LANGUAGE_BONUS if any(i.region in home for i in cluster) else 0.0))
        risk = _risk(text)
        if risk == "HIGH" and profile.get("avoid_high_risk"):
            continue
        headline = max(cluster, key=lambda i: (i.kind != "trends", len(i.title))).title
        scored.append(Topic(key, headline, cluster, round(score, 2), risk))
    scored.sort(key=lambda t: -t.score)

    # Corroborate the leaders through GDELT until each card has >= 2 real sources (rate limit: be gentle).
    cards: list[Topic] = []
    for topic in scored[: top_n * 3]:
        if len(cards) >= top_n:
            break
        if len(topic.sources()) < 2:
            query = " ".join(sorted(_tokens(topic.headline), key=len, reverse=True)[:4])
            count, extra = gdelt_count(f'"{query}"' if len(query.split()) == 1 else query)
            time.sleep(5)
            topic.items += [e for e in extra if e.url]
            topic.score += min(count, 20) / 4
        if len(topic.sources()) >= 2:
            cards.append(topic)
    now = time.time()
    for c in cards:
        c.scanned_at = now
        c.fresh_until = now + (24 if c.risk == "HIGH" else 48) * 3600

    if use_llm and cards:
        listing = "\n".join(json.dumps({"id": c.key, "headline": c.headline, "risk": c.risk,
                                        "sources": [f"{s['outlet']}: {s['title']}" for s in c.sources()[:5]]},
                                       ensure_ascii=False) for c in cards)
        try:
            reply = ask_llm(CARD_PROMPT.replace("{language}", profile.get("language", "English"))
                            .replace("{topics}", listing), "Write the topic cards.")
            by_id = {r["id"]: r for r in _lenient_objects(reply) if "id" in r}
            for c in cards:
                r = by_id.get(c.key, {})
                c.headline = r.get("headline") or c.headline
                c.why, c.hook, c.angle = r.get("why", ""), r.get("hook", ""), r.get("angle", "")
                c.hashtags = [str(h).lstrip("#") for h in r.get("hashtags", [])]
        except Exception as exc:
            log(f"card writing skipped ({exc}); showing raw headlines")
    for c in cards:
        if not c.why:
            c.why = "Covered by " + ", ".join(sorted({s["outlet"] for s in c.sources()})[:4])

    TRENDS_DIR.mkdir(exist_ok=True)
    out = TRENDS_DIR / time.strftime("%Y-%m-%d_%H%M.json")
    out.write_text(json.dumps({"scanned_at": now, "took_s": round(time.time() - t0, 1), "items_seen": len(items),
                               "cards": [asdict(c) for c in cards]}, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"{len(cards)} cards -> {out} in {time.time() - t0:.0f}s")
    return out


def latest_cards() -> tuple[Path | None, list[dict]]:
    files = sorted(TRENDS_DIR.glob("*.json")) if TRENDS_DIR.exists() else []
    if not files:
        return None, []
    data = json.loads(files[-1].read_text(encoding="utf-8"))
    return files[-1], data["cards"]


def card_sources(card: dict) -> list[dict]:
    seen, out = set(), []
    for it in card["items"]:
        if it["url"] and it["url"] not in seen and it["kind"] != "trends":
            seen.add(it["url"])
            out.append({"outlet": it["source"], "title": it["title"], "url": it["url"], "summary": it["summary"]})
    return out


if __name__ == "__main__":
    import sys
    scan(use_llm="--no-llm" not in sys.argv)
