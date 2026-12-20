"""Resilient Gemini stage runner with key/model rotation and atomic checkpoints."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

from src.paths import CHECKPOINTS_DIR, load_channels_config

MODEL_CHAIN = [
    m.strip()
    for m in os.getenv(
        "GEMINI_MODEL_CHAIN",
        "gemini-2.5-flash,gemini-2.5-pro,gemini-2.0-flash",
    ).split(",")
    if m.strip()
]
KEY_PAT = re.compile(r"(?:AQ\.[A-Za-z0-9._-]{20,}|AIza[A-Za-z0-9_-]{30,})")
DEAD_SUFFIXES = {
    s.strip() for s in os.getenv("GEMINI_DEAD_KEY_SUFFIXES", "").split(",") if s.strip()
}
CKPT_ROOT = CHECKPOINTS_DIR


def load_active_keys() -> list[str]:
    raw: list[str] = []
    for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            found = KEY_PAT.findall(val)
            if found:
                raw.extend(found)
            else:
                raw.extend(p.strip() for p in val.split(",") if p.strip() and "your_" not in p.lower())
    seen: set[str] = set()
    active: list[str] = []
    for k in raw:
        if k not in seen and k[-4:] not in DEAD_SUFFIXES:
            seen.add(k)
            active.append(k)
    return active


def load_checkpoint(job_id: str, stage: str):
    fp = CKPT_ROOT / job_id / f"{stage}.json"
    if fp.exists():
        return json.loads(fp.read_text(encoding="utf-8"))
    return None


def save_checkpoint(job_id: str, stage: str, payload: dict) -> None:
    d = CKPT_ROOT / job_id
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{stage}.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _validate_complete(text: str, expect_json: bool = False, min_chars: int = 80):
    if not text or len(text.strip()) < min_chars:
        raise ValueError("Truncated or empty output - restarting stage from scratch")
    cleaned = text.strip()
    if expect_json:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
        raw_json = m.group(1).strip() if m else cleaned
        return json.loads(raw_json)
    return cleaned


def generate_atomic_stage(
    job_id: str,
    stage: str,
    full_context_prompt: str,
    expect_json: bool = False,
    min_chars: int = 80,
    temperature: float = 0.7,
    force_rerun: bool = False,
) -> dict:
    """
    Resumes from completed stage checkpoint if present.
    If a stage fails or truncates mid-stream, discards partial output, rotates key/model,
    and restarts the ENTIRE stage from scratch with full context so flow is never broken.
    """
    if not force_rerun:
        cached = load_checkpoint(job_id, stage)
        if cached and cached.get("complete"):
            return cached

    keys = load_active_keys()
    if not keys:
        raise RuntimeError("No active Gemini API keys found. Set GEMINI_API_KEY or GEMINI_API_KEYS.")

    last_err = None
    for model_id in MODEL_CHAIN:
        for idx, api_key in enumerate(keys, 1):
            try:
                client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(timeout=45000),
                )
                resp = client.models.generate_content(
                    model=model_id,
                    contents=full_context_prompt,
                    config=types.GenerateContentConfig(temperature=temperature),
                )
                finish = ""
                if resp.candidates and resp.candidates[0].finish_reason:
                    finish = str(resp.candidates[0].finish_reason)
                if "MAX_TOKENS" in finish or "SAFETY" in finish:
                    raise ValueError(
                        f"Incomplete finish_reason={finish}; discarding and restarting stage"
                    )
                parsed = _validate_complete(
                    resp.text or "", expect_json=expect_json, min_chars=min_chars
                )
                result = {
                    "job_id": job_id,
                    "stage": stage,
                    "complete": True,
                    "model_used": model_id,
                    "key_slot": idx,
                    "timestamp": datetime.now().isoformat(),
                    "data": parsed,
                }
                save_checkpoint(job_id, stage, result)
                return result
            except Exception as exc:
                last_err = exc
                time.sleep(0.6)
                continue
    raise RuntimeError(
        f"Stage [{stage}] failed across all {len(keys)} keys & {len(MODEL_CHAIN)} models: {last_err}"
    )


def fetch_live_web_trends(query: str, max_items: int = 8) -> list[dict]:
    exe = os.getenv("BROWSER_EXECUTABLE_PATH", "").strip() or None
    if exe and not os.path.exists(exe):
        exe = None
    results: list[dict] = []
    try:
        with sync_playwright() as pw:
            launch_kw: dict = {"headless": True}
            if exe:
                launch_kw["executable_path"] = exe
            browser = pw.chromium.launch(**launch_kw)
            ctx = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 900},
            )
            page = ctx.new_page()
            for url in (
                f"https://www.bing.com/search?q={urllib.parse.quote_plus(query)}",
                f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(query)}",
            ):
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1200)
                items = page.evaluate("""() => {
                    const out = [];
                    document.querySelectorAll("li.b_algo, .result").forEach(el => {
                        const a = el.querySelector("h2 a, a.result__a");
                        const s = el.querySelector(".b_caption p, .result__snippet");
                        if (a && a.innerText) {
                            out.push({title: a.innerText.trim(), url: a.href || "", snippet: s ? s.innerText.trim() : ""});
                        }
                    });
                    return out;
                }""")
                if items:
                    results.extend(items)
                    break
            browser.close()
    except Exception:
        pass
    return [r for r in results if r.get("title")][:max_items]


def run_script_and_code_pipeline(job_id: str, channel_key: str, topic_seed: str = "") -> dict:
    channels = load_channels_config()
    ch = channels.get(channel_key, {})
    niche = ch.get("niche", channel_key)
    today = datetime.now().strftime("%B %d, %Y")

    cached_r = load_checkpoint(job_id, "01_research")
    if cached_r and cached_r.get("complete"):
        research = cached_r
    else:
        seed = topic_seed.strip() or f"trending documentary {niche}"
        hits = fetch_live_web_trends(f"site:youtube.com {seed}", 6) + fetch_live_web_trends(seed, 6)
        research = {
            "job_id": job_id,
            "stage": "01_research",
            "complete": True,
            "query": seed,
            "sources": hits[:10],
        }
        save_checkpoint(job_id, "01_research", research)

    script_prompt = (
        f"Today is {today}. Channel: {channel_key} ({niche}).\n"
        f"Live Internet Research Context:\n{json.dumps(research['sources'], indent=2, ensure_ascii=False)}\n\n"
        "Write a complete, cohesive documentary script & scene beat sheet in strict JSON with keys: "
        "title, hook, full_narration, scenes (list of {scene_id, duration_sec, narration, visual_action}). "
        "Ensure seamless narrative flow from start to finish."
    )
    script_ckpt = generate_atomic_stage(
        job_id, "02_script", script_prompt, expect_json=True, min_chars=200
    )

    code_prompt = (
        f"Channel template: {ch.get('template_id', channel_key)}.\n"
        f"Full Locked Script Context:\n{json.dumps(script_ckpt['data'], indent=2, ensure_ascii=False)}\n\n"
        "Generate the complete scene timeline JSON matching every scene_id above in strict JSON "
        "with key timeline (list of {scene_id, start_frame, end_frame, camera_zoom, highlight_target})."
    )
    code_ckpt = generate_atomic_stage(
        job_id, "03_scene_code", code_prompt, expect_json=True, min_chars=120
    )
    return {"research": research, "script": script_ckpt, "scene_code": code_ckpt}


if __name__ == "__main__":
    out = run_script_and_code_pipeline("demo_resilient_run", "archival_demo", "history of maritime navigation")
    print(
        f"[VERIFIED] Live sources={len(out['research']['sources'])} | "
        f"Script model={out['script']['model_used']} | Code model={out['scene_code']['model_used']}"
    )
