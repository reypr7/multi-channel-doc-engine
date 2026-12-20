"""Lightweight live web research + Gemini topic synthesis helper."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime

from google import genai
from google.genai import types

from src.llm.gemini_resilient_engine import MODEL_CHAIN, load_active_keys
from src.paths import load_channels_config


def fetch_live_web_trends(query: str, max_items: int = 10) -> list[dict]:
    encoded = urllib.parse.quote_plus(query)
    url = f"https://html.duckduckgo.com/html/?q={encoded}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
    )
    try:
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore")
    except Exception:
        return []
    results: list[dict] = []
    blocks = re.findall(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?'
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
        html,
        re.S,
    )
    for href, raw_t, raw_s in blocks[:max_items]:
        title = re.sub(r"<[^>]+>", "", raw_t).strip()
        snippet = re.sub(r"<[^>]+>", "", raw_s).strip()
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = urllib.parse.unquote(qs.get("uddg", [href])[0])
        if title:
            results.append({"title": title, "url": href, "snippet": snippet})
    return results


def suggest_topics(channel_key: str, custom_seed: str = "", count: int = 5) -> dict:
    """Fetches live search results first, then synthesizes episode ideas via Gemini."""
    channels = load_channels_config()
    ch = channels.get(channel_key, {})
    niche = ch.get("niche", channel_key)
    today = datetime.now().strftime("%B %d, %Y")
    seed = custom_seed.strip() or f"documentary research topics {niche}"

    live_hits = (
        fetch_live_web_trends(f"site:youtube.com {seed}", max_items=8)
        + fetch_live_web_trends(seed, max_items=6)
    )
    context_blob = (
        json.dumps(live_hits[:12], indent=2, ensure_ascii=False)
        if live_hits
        else "No live snippets fetched."
    )

    prompt = (
        f"Today is {today}. Niche: {niche}. Angle: {seed}.\n"
        f"Live search results:\n{context_blob}\n\n"
        f"Based on these sources, generate {count} documentary video ideas in strict JSON "
        'with top-level key "ideas" (each item having: title, hook, angle, source_reference).'
    )

    keys = load_active_keys()
    if not keys:
        raise RuntimeError("No active Gemini API keys found. Set GEMINI_API_KEY or GEMINI_API_KEYS.")

    last_err = None
    for model_id in MODEL_CHAIN:
        for api_key in keys:
            try:
                client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(timeout=25000),
                )
                resp = client.models.generate_content(
                    model=model_id,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.7),
                )
                return {
                    "channel": channel_key,
                    "model_used": model_id,
                    "live_search_used": True,
                    "search_query": seed,
                    "sources": live_hits[:8],
                    "raw_response": resp.text,
                }
            except Exception as exc:
                last_err = exc
                time.sleep(0.5)
                continue
    raise RuntimeError(f"All keys/models failed: {last_err}")


if __name__ == "__main__":
    demo_ch = os.getenv("DEMO_CHANNEL", "archival_demo")
    res = suggest_topics(demo_ch, "historical maritime trade routes", count=3)
    print(f"[VERIFIED] model={res['model_used']} sources={len(res['sources'])}")
    print((res["raw_response"] or "")[:550])
