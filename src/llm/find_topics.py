import os
import argparse
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from src.orchestrator.build_episode import load_keys, discover_models

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StudioTrendScanner/3.0"}


def _load_channels_cfg() -> dict:
    p = ROOT / "config/demo_channels.example.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def fetch_json(url: str, timeout: int = 10):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_google_news_rss(query: str, max_items: int = 8) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        q = urllib.parse.quote_plus(query)
        url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            xml_bytes = r.read()
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item")[:max_items]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if title and link:
                out.append({"title": title, "url": link, "snippet": pub})
    except Exception:
        pass
    return out


def fetch_ddg_web_hits(query: str, max_items: int = 8) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        q = urllib.parse.quote_plus(query)
        req = urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}", headers=UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            html_txt = r.read().decode("utf-8", errors="ignore")
        blocks = re.findall(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?(?:class="result__snippet"[^>]*>(.*?)</a|</div>)',
            html_txt,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for href, raw_t, raw_s in blocks[:max_items]:
            title = re.sub(r"<[^>]+>", "", raw_t).strip()
            snippet = re.sub(r"<[^>]+>", "", raw_s).strip()
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = urllib.parse.unquote(qs.get("uddg", [href])[0])
            if title and href.startswith("http"):
                out.append({"title": title, "url": href, "snippet": snippet})
    except Exception:
        pass
    return out


def deep_research_topic(channel_key: str, topic: str) -> list[dict[str, str]]:
    """Collect real live news/web source URLs, dates, and snippets for a chosen documentary topic."""
    ch_cfg = _load_channels_cfg().get(channel_key, {})
    niche = str(ch_cfg.get("niche") or "")
    seen: set[str] = set()
    sources: list[dict[str, str]] = []

    def _add_all(items: list[dict[str, str]]):
        for it in items:
            u = str(it.get("url") or "").strip()
            if u and u not in seen:
                seen.add(u)
                sources.append(it)

    _add_all(fetch_ddg_web_hits(f"{topic} facts timeline numbers", max_items=6))
    _add_all(fetch_google_news_rss(topic, max_items=6))
    if niche:
        _add_all(fetch_ddg_web_hits(f"{topic} {niche.split(',')[0]}", max_items=4))

    # Wikipedia lead summary as extra verified date/entity anchor
    try:
        wp_q = urllib.parse.quote_plus(topic[:80])
        wp_data = fetch_json(
            f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={wp_q}&srlimit=2&format=json",
            timeout=8,
        )
        for hit in (wp_data.get("query") or {}).get("search", []):
            title = str(hit.get("title") or "").strip()
            if title:
                wp_url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
                snip = re.sub(r"<[^>]+>", "", str(hit.get("snippet") or "")).strip()
                _add_all([{"title": f"Wikipedia: {title}", "url": wp_url, "snippet": snip}])
    except Exception:
        pass

    return sources[:12]


def gather_live_signals(channel_key: str) -> str:
    lines: list[str] = []
    subs_map = {
        "archival_demo": ["history", "Documentaries", "cartography", "geography"],
        "noir_telemetry_demo": ["netsec", "cybersecurity", "engineering", "technology"],
    }
    web_queries = {
        "archival_demo": "historical geography archival mystery engineering documentary",
        "noir_telemetry_demo": "systems failure audit trail infrastructure investigation",
    }
    subs = subs_map.get(channel_key, ["Documentaries", "history"])
    for sub in subs:
        try:
            data = fetch_json(f"https://www.reddit.com/r/{sub}/hot.json?limit=6", timeout=8)
            for child in data.get("data", {}).get("children", []):
                d = child.get("data", {})
                if not d.get("stickied") and d.get("title"):
                    lines.append(f"[r/{sub} | score:{d.get('score',0)}] {d['title']}")
        except Exception:
            pass

    if channel_key in ("noir_telemetry_demo", "noir_telemetry_demo", "archival_demo"):
        try:
            ids = fetch_json("https://hacker-news.firebaseio.com/v0/topstories.json", timeout=8)[:16]
            for sid in ids[:8]:
                it = fetch_json(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=6)
                if it and it.get("title"):
                    lines.append(f"[HackerNews | pts:{it.get('score',0)}] {it['title']}")
        except Exception:
            pass

    for news_it in fetch_google_news_rss(news_q_map.get(channel_key, channel_key), max_items=6):
        lines.append(f"[News] {news_it['title']}")

    return "\n".join(lines[:34]) if lines else "Use live Google Search grounding to find breaking stories and sleeper twists."


def parse_topic_array(txt: str) -> list[dict]:
    m = re.search(r"```(?:json)?\s*(.*?)```", txt, flags=re.DOTALL | re.IGNORECASE)
    clean = m.group(1).strip() if m else txt.strip()
    arr_m = re.search(r"\[[\s\S]*\]", clean)
    if arr_m:
        clean = arr_m.group(0)
    arr = json.loads(clean)
    out = []
    for item in arr[:7]:
        mins = int(item.get("minutes", 12))
        mins = min(14, max(8, mins))
        topic = str(item.get("topic", "")).strip()
        cat = str(item.get("category") or "trending").strip().lower()
        if cat not in ("trending", "sleeper"):
            cat = "sleeper" if len(out) >= 4 else "trending"
        if topic:
            out.append({
                "topic": topic,
                "minutes": mins,
                "category": cat,
                "hook_angle": str(item.get("hook_angle", "")).strip(),
                "source_signal": str(item.get("source_signal", "Live Web")).strip(),
            })
    return out


def scan_channel_topics(channel_key: str) -> list[dict]:
    keys = load_keys()
    models = discover_models(keys[0])
    signals = gather_live_signals(channel_key)
    ch_cfg = _load_channels_cfg().get(channel_key, {})
    ch_name = str(ch_cfg.get("name") or channel_key).upper()
    ch_niche = str(ch_cfg.get("niche") or "investigative documentary topics")
    niche_desc = f"{ch_name} — {ch_niche}"

    prompt = f"""You are the Head of Research & YouTube Strategy for: {niche_desc}
VIRAL DOCUMENTARY SELECTION RULES (STRICT):
- Return 6 topics total:
  (A) 4 TOP ONGOING STORIES gaining traction right now ("category": "trending") with high search momentum and real stakes.
  (B) 2 UNDERRATED "CRAZY SLEEPER" ANGLES ("category": "sleeper") — lesser-known anomalies, overlooked loopholes, or bizarre true twists with huge documentary curiosity gap.
- Every topic MUST have verifiable facts, named people/entities, and real dollar/date/spec numbers.
- Pick optimal runtime in minutes from [8, 10, 12, 14].

LIVE WEB, NEWS, REDDIT & HN SIGNALS RIGHT NOW:
{signals}

Return ONLY a valid JSON array of 6 objects (no markdown outside JSON):
[
  {{
    "topic": "Specific high-CTR documentary title/topic",
    "category": "trending" | "sleeper",
    "minutes": 12,
    "hook_angle": "1-sentence twist or why this hooks viewers immediately",
    "source_signal": "News / Reddit / HackerNews / Sleeper Archive"
  }}
]"""

    last_err = "Unknown error"
    idx = 0
    fast_models = models[:4] if models else ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-flash-lite-latest"]
    attempts = [(True, fast_models[:2], 2), (False, fast_models, 4)]
    for use_search, mod_pool, max_tries in attempts:
        for model in mod_pool:
            err_503 = 0
            for _ in range(min(len(keys), max_tries)):
                key = keys[idx % len(keys)]
                idx += 1
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                body = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.55, "maxOutputTokens": 4096},
                }
                if use_search:
                    body["tools"] = [{"google_search": {}}]
                else:
                    body["generationConfig"]["responseMimeType"] = "application/json"

                req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                print(f"  [TOPICS SCAN] {model} (search={use_search}, key #{(idx-1)%len(keys)+1})...", flush=True)
                try:
                    with urllib.request.urlopen(req, timeout=28) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        parts = data["candidates"][0]["content"]["parts"]
                        txt = "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
                        out = parse_topic_array(txt)
                        if out:
                            return out
                except Exception as e:
                    last_err = f"{model} (search={use_search}): {e}"
                    msg = str(e)
                    print(f"  [TOPICS RETRY] {msg[:120]}", flush=True)
                    if "404" in msg or ("400" in msg and use_search):
                        break
                    if "503" in msg or "timed out" in msg.lower():
                        err_503 += 1
                        if err_503 >= 2:
                            break
    raise RuntimeError(last_err)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--channel",
        choices=list(_load_channels_cfg().keys()) or ["archival_demo", "noir_telemetry_demo", "human_pattern", "archival_demo", "noir_telemetry_demo"],
        required=True,
    )
    args = ap.parse_args()
    print(json.dumps(scan_channel_topics(args.channel), indent=2, ensure_ascii=False))
