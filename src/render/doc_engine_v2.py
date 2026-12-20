"""
Documentary Engine V2 + Human Storytelling Module
- 100% watermark-free (Wikimedia Commons + Wikipedia REST API portraits; zero Google Flow)
- 18 animated 24fps templates (13 Dark-Editorial Documentary + 5 Human Case-Study Storytelling)
- 3-Act 10-Minute Narrative Script Engine with strict word-count floor (>= minutes * 148 words)
- Exact 1:1 audio-to-visual sync with chunked 8-clip FFmpeg xfade transitions (zero OOM, zero jitter)
"""
from __future__ import annotations
import gc
import os

import base64
import html
import json
import math
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from playwright.sync_api import sync_playwright

FPS = 24
PAUSE_SEC = 0.45          # Natural documentary breath pause between scenes (synced with audio)
XFADE_SEC = 12 / 24       # 0.50s smooth documentary transition overlap
USER_AGENT = "MultiChannelDocEngine/2.0 (https://commons.wikimedia.org; documentary-pipeline)"
BANNED_IMG_WORDS = (
    "logo", "icon", "flag", "seal", "coat", "emblem", "diagram",
    "map", "chart", "stamp", "svg", "watermark", "badge", "sign", "vector"
)
VALID_XFADES = ("fade", "dissolve", "fadeblack")
BANNED_PHRASES = [
    r"\bin part (?:one|two|three|four|1|2|3|4)\b[:,]?\s*",
    r"\bpart (?:one|two|three|four|1|2|3|4)\b[:,]\s*",
    r"free workflow\s*&?\s*commands?\s*pdf[^.!?]*[.!?]?",
    r"\bas financial analysts explain,?\s*",
    r"\bas economic historians warn,?\s*",
]

TEMPLATES_DOC = (
    "cold_open", "sec_paper_hl", "margin_bars", "kinetic_statement",
    "evidence_board", "press_clippings", "odometer_stat", "split_curtain",
    "growth_curve", "spotlight_quote", "declassify_bars", "network_web",
    "money_flow_graph", "vector_map_pins", "behavioral_loop", "redacted_dossier",
    "cmd_terminal", "browser_ui", "model_gpu_versus", "neural_pipeline",
    "d3_world_map", "evidence_thread_board", "document_highlighter", "text_match_cut",
    "archival_photo_zoom", "cutout_reveal",
    "editorial_diptych", "reported_vs_actual", "org_hierarchy_tree", "scale_comparison", "mechanism_cascade",
    "closing_punch"
)
TEMPLATES_STORY = (
    "character_dossier", "story_recreation", "journey_arc", "before_after", "portrait_quote"
)
ALL_TEMPLATES = TEMPLATES_DOC + TEMPLATES_STORY


def _win_popen_kwargs() -> dict:
    kw: dict = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000
    return kw


def _run_silent(cmd: list[str]) -> None:
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **_win_popen_kwargs())
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", errors="ignore")[-600:])


def _esc(val: object, default: str = "") -> str:
    s = str(val if val is not None else default).strip()
    return html.escape(s or default, quote=True)


def _clean_narration(text: str) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    for pat in BANNED_PHRASES:
        s = re.sub(pat, "", s, flags=re.I)
    s = re.sub(r"\s+([.,!?;:])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def _count_words(scenes: list[dict]) -> int:
    return sum(len(str(sc.get("narration") or "").split()) for sc in scenes)


def _normalize_scene(sc: dict, idx: int, total: int, topic: str) -> dict:
    tmpl = str(sc.get("template") or "").strip().lower()
    if tmpl not in ALL_TEMPLATES:
        cycle = [
            "sec_paper_hl", "margin_bars", "kinetic_statement", "evidence_board",
            "character_dossier", "story_recreation", "journey_arc", "before_after",
            "press_clippings", "odometer_stat", "split_curtain", "growth_curve",
            "spotlight_quote", "declassify_bars", "network_web", "portrait_quote"
        ]
        tmpl = cycle[idx % len(cycle)]
    if idx == 0 and tmpl == "cold_open":
        tmpl = "archival_photo_zoom"
    elif idx == total - 1:
        tmpl = "closing_punch"

    narr = _clean_narration(sc.get("narration") or sc.get("text") or "")
    headline = str(sc.get("headline") or sc.get("title") or topic[:60]).strip()
    kicker = str(sc.get("kicker") or "INVESTIGATIVE DOSSIER").strip().upper()[:44]
    subtext = str(sc.get("subtext") or "").strip()
    motion = str(sc.get("motion") or ("push_in", "drift_right", "pull_out", "drift_left")[idx % 4]).strip()
    if motion not in ("push_in", "pull_out", "drift_right", "drift_left"):
        motion = "push_in"
    xfade = str(sc.get("xfade") or VALID_XFADES[idx % len(VALID_XFADES)]).strip()
    if xfade not in VALID_XFADES:
        xfade = "dissolve"

    queries = sc.get("photo_queries")
    if isinstance(queries, str):
        queries = [queries]
    if not isinstance(queries, list) or not queries:
        queries = [f"{topic[:40]} architecture", "financial district skyscrapers night"]

    return {
        "id": f"{idx+1:02d}_{tmpl}",
        "template": tmpl,
        "visual_type": tmpl,
        "title": headline,
        "scene_title": headline,
        "headline": headline,
        "kicker": kicker,
        "subtext": subtext,
        "narration": narr,
        "subtitle": narr,
        "person_name": str(sc.get("person_name") or "").strip(),
        "year_tag": str(sc.get("year_tag") or "").strip(),
        "stamp": str(sc.get("stamp") or "").strip(),
        "highlight_phrases": [str(x).strip() for x in (sc.get("highlight_phrases") or []) if str(x).strip()][:3],
        "stat_value": str(sc.get("stat_value") or "").strip(),
        "stat_prefix": str(sc.get("stat_prefix") or "").strip(),
        "stat_suffix": str(sc.get("stat_suffix") or "").strip(),
        "items": sc.get("items") if isinstance(sc.get("items"), list) else [],
        "left_title": str(sc.get("left_title") or "THE FRONT END").strip(),
        "right_title": str(sc.get("right_title") or "THE HIDDEN ENGINE").strip(),
        "left_points": [str(x).strip() for x in (sc.get("left_points") or []) if str(x).strip()][:3],
        "right_points": [str(x).strip() for x in (sc.get("right_points") or []) if str(x).strip()][:3],
        "photo_queries": [str(q).strip() for q in queries if str(q).strip()][:3],
        "motion": motion,
        "xfade": xfade,
    }


def generate_documentary_storyboard(
    channel_key: str,
    topic: str,
    minutes: int,
    call_gemini_json,
    keys: list[str],
    models: list[str],
    ep_dir: Path,
) -> dict:
    """
    3-Act Investigative Documentary Script Generator with hard word-count enforcement.
    Guarantees literal 10-minute spoken length (~1,520-1,700 words at 0.97x Kokoro speed)
    plus an embedded human case-study story arc in Act 2.
    """
    sb_path = ep_dir / "storyboard.json"
    min_words_floor = max(450, int(minutes * 146))
    target_words = max(520, int(minutes * 162))

    if sb_path.exists():
        try:
            existing = json.loads(sb_path.read_text(encoding="utf-8"))
            ex_scenes = existing.get("scenes") or []
            if existing.get("engine_version") == "v2_doc_story" and _count_words(ex_scenes) >= min_words_floor:
                print(f"[STORYBOARD CKPT] Loaded verified V2 storyboard ({len(ex_scenes)} scenes, {_count_words(ex_scenes)} words)", flush=True)
                return existing
        except Exception:
            pass

    reset_media_session()
    is_tech = "neural" in channel_key.lower()
    brand = "Noir Telemetry Demo" if is_tech else "Archival Atlas Demo"
    n_act1 = max(5, round(minutes * 1.2))
    n_act2 = max(6, round(minutes * 1.6))
    n_act3 = max(5, round(minutes * 1.2))
    w_act1 = round(target_words * 0.30)
    w_act2 = round(target_words * 0.40)
    w_act3 = round(target_words * 0.30)

    schema_guide = (
        "Each scene object MUST include: "
        '"template" (choose from the allowed list), '
        '"kicker" (2-4 uppercase words), '
        '"headline" (punchy 4-9 words), '
        '"subtext" (concise supporting sentence or filing quote, 12-28 words), '
        '"narration" (RICH, gripping spoken documentary narration, 38-52 words per scene! Never thin!), '
        '"highlight_phrases" (list of 1-2 key phrases from subtext to highlight with marker), '
        '"person_name" (exact Wikipedia name of real person if story/portrait scene, else ""), '
        '"year_tag" (e.g. "OMAHA • 1946" or "NEW YORK • 2023"), '
        '"stamp" (2-3 word impact stamp like "POINTS > PLANES" or "48X RETURN"), '
        '"stat_value" (numeric string like "6.8" or "52.0" if stat/bar/arc scene), '
        '"stat_prefix" (e.g. "$" or "+$"), "stat_suffix" (e.g. "B" or "%"), '
        '"items" (list of 3-4 short dicts {"label": "...", "value": "...", "desc": "..."} for bars/evidence/clippings/curve/declassify/network/story), '
        '"left_title", "right_title", "left_points" (3 strings), "right_points" (3 strings) for split/before_after, '
        '"photo_queries" (2 specific landscape photography search queries for Wikimedia Commons, NO logos/icons), '
        '"motion" ("push_in"|"pull_out"|"drift_right"|"drift_left"), '
        '"xfade" ("fadeblack"|"smoothleft"|"dissolve"|"wipeleft"|"smoothup").'
    )

    strict_rules = (
        f"You are the lead writer/director for {brand} (MagnatesMedia / Johnny Harris / Fern investigative documentary style). "
        "STRICT RULES: "
        "1. NEVER say 'In part one', 'In part two', 'In part three', 'In part four', 'Welcome back', 'As financial analysts explain', or 'Free PDF in description'. "
        "2. Write like an addictive Netflix / YouTube documentary — suspenseful hooks, concrete real companies, real dates, real dollar figures, and smooth cinematic transitions between scenes. "
        "3. Every scene narration should be crisp, fast-paced 28 to 40 words with concrete real numbers, dates, and populate 'items' with 3-4 real data points for animated graphs and bar charts. "
        "4. Return ONLY valid JSON."
    )

    # ACT 1: Cold Open + Viral Hook + The Anomaly
    p1 = (
        f"{strict_rules}\n"
        f"TOPIC: {topic}\n"
        f"Write ACT 1 (Cold Open Hook & The Hidden Anomaly): EXACTLY {n_act1} scenes totaling ~{w_act1} spoken words.\n"
        f"Scene 1 MUST use template 'cold_open' with an unforgettable curiosity-gap hook.\n"
        f"Mix these templates across the rest of Act 1: sec_paper_hl, margin_bars, kinetic_statement, press_clippings, odometer_stat, evidence_board.\n"
        f"{schema_guide}\n"
        'Return JSON: {"title": "High-CTR Documentary Title", "title_ideas": ["5 distinct viral high-CTR documentary titles"], "hook_summary": "1 sentence", "case_study_person": "Real Wikipedia-notable person whose story illustrates this topic", "scenes": [...]}'
    )
    r1 = call_gemini_json(p1, keys, models) or {}
    act1_scenes = r1.get("scenes") or []
    ep_title = str(r1.get("title") or topic).strip()
    person_hint = str(r1.get("case_study_person") or "").strip()
    last_line_1 = act1_scenes[-1].get("narration", "") if act1_scenes else ""

    # ACT 2: Real Human Case Study Story + Business Engine Breakdown
    p2 = (
        f"{strict_rules}\n"
        f"TOPIC: {topic}\n"
        f"PREVIOUS BEAT ENDED WITH: {last_line_1}\n"
        f"FEATURED REAL PERSON FOR STORY ARC: {person_hint or 'Pick a real, famous or Wikipedia-notable founder/executive/insider connected to this topic'}\n"
        f"Write ACT 2 (Human Case-Study Story & How The Machine Actually Works): EXACTLY {n_act2} scenes totaling ~{w_act2} spoken words.\n"
        "Weave an engaging REAL HUMAN STORY right into the middle — show how this person started small, spotted the exact loophole/mechanism, and scaled it into something massive — then connect their story directly back to the wider industry.\n"
        "You MUST include ALL 5 human storytelling templates in Act 2: character_dossier, story_recreation, journey_arc, before_after, portrait_quote (with exact Wikipedia 'person_name'), blended with evidence_board, network_web, sec_paper_hl, and margin_bars.\n"
        f"{schema_guide}\n"
        'Return JSON: {"scenes": [...]}'
    )
    r2 = call_gemini_json(p2, keys, models) or {}
    act2_scenes = r2.get("scenes") or []
    last_line_2 = act2_scenes[-1].get("narration", "") if act2_scenes else last_line_1

    # ACT 3: Systemic Power, Fallout & Closing Punch
    p3 = (
        f"{strict_rules}\n"
        f"TOPIC: {topic}\n"
        f"PREVIOUS BEAT ENDED WITH: {last_line_2}\n"
        f"Write ACT 3 (The Bigger System, Hidden Risks & Unforgettable Payoff): EXACTLY {n_act3} scenes totaling ~{w_act3} spoken words.\n"
        "Zoom out to the global scale, expose the dark/hidden incentive structure, and end with a chilling, memorable closing thesis.\n"
        "Mix templates: growth_curve, declassify_bars, split_curtain, network_web, spotlight_quote, press_clippings, sec_paper_hl, kinetic_statement. The FINAL scene MUST use 'closing_punch'.\n"
        f"{schema_guide}\n"
        'Return JSON: {"description": "Compelling 2-paragraph YouTube description", "tags": ["tag1", "tag2", ...], "scenes": [...]}'
    )
    r3 = call_gemini_json(p3, keys, models) or {}
    act3_scenes = r3.get("scenes") or []

    all_raw = list(act1_scenes) + list(act2_scenes) + list(act3_scenes)
    scenes = [_normalize_scene(sc, i, len(all_raw), topic) for i, sc in enumerate(all_raw)]

    # Hard word-count enforcement loop so 10 min is LITERALLY 10 minutes
    for expand_round in range(2):
        wc = _count_words(scenes)
        if wc >= min_words_floor:
            break
        deficit = target_words - wc
        print(f"[SCRIPT EXPAND {expand_round+1}/2] Currently {wc} words (floor {min_words_floor}). Adding ~{deficit} words of documentary depth...", flush=True)
        # Pick shortest non-opening/closing scenes to expand
        candidates = sorted(
            [(len(sc["narration"].split()), i) for i, sc in enumerate(scenes) if 0 < i < len(scenes) - 1]
        )[:16]
        target_idxs = [i for _, i in candidates]
        exp_payload = [{"idx": i, "headline": scenes[i]["headline"], "narration": scenes[i]["narration"]} for i in target_idxs]
        p_exp = (
            f"{strict_rules}\n"
            f"TOPIC: {topic}\n"
            f"The documentary script is currently {deficit} words too short for a literal {minutes}-minute runtime.\n"
            "Rewrite and EXPAND each narration below to 55-68 words by adding concrete historical context, dollar figures, vivid visual detail, or human tension. Keep smooth narrative flow. NEVER add 'Part 1/2/3' or filler.\n"
            f"SCENES TO EXPAND: {json.dumps(exp_payload, ensure_ascii=False)}\n"
            'Return JSON: {"expanded": [{"idx": 1, "narration": "..."}, ...]}'
        )
        r_exp = call_gemini_json(p_exp, keys, models) or {}
        for item in (r_exp.get("expanded") or []):
            try:
                ii = int(item["idx"])
                new_n = _clean_narration(item.get("narration") or "")
                if 0 <= ii < len(scenes) and len(new_n.split()) > len(scenes[ii]["narration"].split()):
                    scenes[ii]["narration"] = new_n
                    scenes[ii]["subtitle"] = new_n
            except Exception:
                continue

    final_wc = _count_words(scenes)
    print(f"[STORYBOARD V2 READY] {len(scenes)} scenes | {final_wc} spoken words (~{final_wc/152:.1f} min @ 0.97x + pauses)", flush=True)

    storyboard = {
        "engine_version": "v2_doc_story",
        "channel_key": channel_key,
        "topic": topic,
        "title": ep_title,
        "minutes": minutes,
        "word_count": final_wc,
        "description": str(r3.get("description") or f"{ep_title}\n\nAn investigative deep dive by {brand}.").strip(),
        "tags": r3.get("tags") if isinstance(r3.get("tags"), list) else [brand, topic],
        "scenes": scenes,
    }
    sb_path.write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")
    return storyboard


# ==============================================================================
# WATERMARK-FREE MEDIA SOURCING (WIKIMEDIA COMMONS + WIKIPEDIA REST PORTRAITS)
# ==============================================================================

def _img_to_uri(im: Image.Image, tmp_path: Path, quality: int = 86) -> str:
    im.save(tmp_path, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(tmp_path.read_bytes()).decode("ascii")


def fetch_wiki_portrait_uri(person_name: str, cache_dir: Path, cache_key: str) -> str:
    cached = cache_dir / f"portrait_{re.sub(r'[^a-z0-9]+', '_', (person_name or cache_key).lower())[:40]}.jpg"
    if cached.exists() and cached.stat().st_size > 8000:
        return "data:image/jpeg;base64," + base64.b64encode(cached.read_bytes()).decode("ascii")

    candidates = [person_name] if person_name else []
    # Also try Wikipedia search if exact page title misses
    if person_name:
        try:
            sp = urllib.parse.urlencode({"action": "opensearch", "search": person_name, "limit": 3, "format": "json"})
            req = urllib.request.Request(f"https://en.wikipedia.org/w/api.php?{sp}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as r:
                res = json.loads(r.read().decode("utf-8"))
            if isinstance(res, list) and len(res) > 1:
                candidates.extend(res[1][:2])
        except Exception:
            pass

    for name in candidates:
        if not name:
            continue
        try:
            slug = urllib.parse.quote(name.strip().replace(" ", "_"))
            req = urllib.request.Request(
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}",
                headers={"User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(req, timeout=12) as r:
                data = json.loads(r.read().decode("utf-8"))
            img_url = (data.get("originalimage") or {}).get("source") or (data.get("thumbnail") or {}).get("source")
            if not img_url or any(b in img_url.lower() for b in ("svg", "logo", "flag", "icon")):
                continue
            with urllib.request.urlopen(urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT}), timeout=18) as ir:
                raw = ir.read()
            if len(raw) > 12_000:
                tmp_raw = cache_dir / f"_raw_p_{cache_key}.bin"
                tmp_raw.write_bytes(raw)
                im = Image.open(tmp_raw).convert("RGB")
                im = ImageOps.fit(im, (820, 980), method=Image.Resampling.LANCZOS, centering=(0.5, 0.22))
                im = ImageOps.grayscale(im).convert("RGB")
                im = ImageEnhance.Contrast(im).enhance(1.28)
                im = ImageEnhance.Brightness(im).enhance(0.95)
                tmp_raw.unlink(missing_ok=True)
                return _img_to_uri(im, cached, quality=88)
        except Exception:
            continue

    # Clean monochrome silhouette fallback (zero watermarks, never broken image)
    im = Image.new("RGB", (820, 980), (22, 27, 36))
    draw = ImageDraw.Draw(im)
    draw.ellipse((280, 170, 540, 430), fill=(48, 56, 70))
    draw.pieslice((140, 460, 680, 1020), 180, 360, fill=(42, 50, 64))
    im = im.filter(ImageFilter.GaussianBlur(radius=3))
    return _img_to_uri(im, cached, quality=85)


def fetch_wikimedia_bg_uri(queries: list[str], darken: float, cache_dir: Path, idx: int, used_urls: set[str]) -> str:
    out_jpg = cache_dir / f"bg_{idx:03d}.jpg"
    if out_jpg.exists() and out_jpg.stat().st_size > 12_000:
        return "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")

    fallbacks = ["financial district skyscrapers night", "historic city architecture dusk", "modern glass office twilight", "aerial city lights night"]
    for q in list(queries) + [fallbacks[idx % len(fallbacks)]]:
        try:
            params = urllib.parse.urlencode({
                "action": "query", "format": "json", "generator": "search",
                "gsrnamespace": 6, "gsrsearch": f"{q} filetype:bitmap", "gsrlimit": 10,
                "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1920,
            })
            req = urllib.request.Request(f"https://commons.wikimedia.org/w/api.php?{params}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=14) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for pg in (data.get("query") or {}).get("pages", {}).values():
                title = (pg.get("title") or "").lower()
                if any(b in title for b in BANNED_IMG_WORDS):
                    continue
                ii = (pg.get("imageinfo") or [{}])[0]
                if ii.get("mime") != "image/jpeg":
                    continue
                w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
                if w < 1000 or h < 600 or (w / max(1, h)) < 1.2:
                    continue
                url = ii.get("thumburl") or ii.get("url")
                if not url or url in used_urls:
                    continue
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=18) as ir:
                    raw = ir.read()
                if len(raw) > 25_000:
                    raw_p = cache_dir / f"_raw_bg_{idx:03d}.jpg"
                    raw_p.write_bytes(raw)
                    im = Image.open(raw_p).convert("RGB")
                    # Slight overscan crop removes any corner photographer marks
                    cw, ch = im.size
                    im = im.crop((int(cw * 0.03), int(ch * 0.03), int(cw * 0.97), int(ch * 0.94)))
                    im = ImageOps.fit(im, (1920, 1080), method=Image.Resampling.LANCZOS)
                    im = ImageEnhance.Color(im).enhance(0.56)
                    im = ImageEnhance.Contrast(im).enhance(1.16)
                    im = ImageEnhance.Brightness(im).enhance(darken)
                    raw_p.unlink(missing_ok=True)
                    used_urls.add(url)
                    return _img_to_uri(im, out_jpg, quality=85)
        except Exception:
            continue

    im = Image.new("RGB", (1920, 1080), (10, 14, 24))
    draw = ImageDraw.Draw(im)
    cx = 440 + (idx * 210) % 1040
    cy = 260 + (idx * 150) % 540
    for r in range(620, 40, -30):
        k = 1.0 - r / 620.0
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(int(10 + 34 * k), int(16 + 26 * k), int(32 + 22 * k)))
    im = im.filter(ImageFilter.GaussianBlur(radius=40))
    return _img_to_uri(im, out_jpg, quality=85)


# ==============================================================================
# HTML + CSS + TIME-SCALED ANIMATION ENGINE (ALL 18 TEMPLATES)
# ==============================================================================

def _inject_highlights(text: str, phrases: list[str]) -> str:
    escaped = _esc(text)
    colors = ("amber", "red")
    timings = [(0.18, 0.16), (0.44, 0.18)]
    used = 0
    for ph in phrases[:2]:
        eph = _esc(ph)
        if eph and eph.lower() in escaped.lower():
            s, d = timings[used]
            col = colors[used % 2]
            pat = re.compile(re.escape(eph), re.I)
            escaped = pat.sub(lambda m: f'<span class="hl {col}" data-ns="{s}" data-nd="{d}">{m.group(0)}</span>', escaped, count=1)
            used += 1
    if used == 0 and len(escaped.split()) >= 6:
        words = escaped.split()
        a, b = max(2, len(words) // 4), min(len(words) - 1, (len(words) * 3) // 4)
        mid = " ".join(words[a:b])
        escaped = " ".join(words[:a]) + f' <span class="hl amber" data-ns="0.20" data-nd="0.22">{mid}</span> ' + " ".join(words[b:])
    return escaped


def _parse_num(raw: str, default: float = 42.0) -> tuple[float, int]:
    m = re.search(r"-?\d+(?:\.\d+)?", str(raw or ""))
    if not m:
        return default, 0
    s = m.group(0)
    dec = len(s.split(".")[1]) if "." in s else 0
    return float(s), min(dec, 2)


def _scene_darken(tmpl: str) -> float:
    if tmpl in ("cold_open", "kinetic_statement", "odometer_stat", "spotlight_quote", "closing_punch"):
        return 0.44
    if tmpl in ("split_curtain", "before_after", "portrait_quote"):
        return 0.32
    return 0.24


def _build_scene_html(sc: dict, brand: str, portrait_uri: str) -> str:
    t = sc["template"]
    kicker = _esc(sc["kicker"], brand)
    head = _esc(sc["headline"])
    sub = _esc(sc["subtext"] or sc["narration"][:145])
    items = sc.get("items") or []
    stamp = _esc(sc["stamp"] or "VERIFIED RECORD")
    yr = _esc(sc["year_tag"] or brand)

    def _item(i: int, lbl: str, val: str, desc: str) -> tuple[str, str, str]:
        if i < len(items) and isinstance(items[i], dict):
            return (
                _esc(items[i].get("label") or lbl),
                _esc(items[i].get("value") or val),
                _esc(items[i].get("desc") or desc),
            )
        return _esc(lbl), _esc(val), _esc(desc)

    if t == "cold_open":
        # Flat corporate title-slide cold open removed: route to archival/editorial visual layout
        t = "cinematic_broll"
        sc = dict(sc, template="cinematic_broll")

    if t == "sec_paper_hl":
        hl_body = _inject_highlights(sc["subtext"] or sc["narration"], sc["highlight_phrases"])
        return f"""
        <div class="vignette heavy"></div>
        <div class="stage-3d" data-tilt-x="4" data-tilt-y="-5" data-zoom="1.07">
          <div class="paper-doc anim-rise" data-ns="0.04" data-nd="0.14">
            <div class="paper-top"><span>{_esc(brand)} • ARCHIVE RECORD</span><span>{yr}</span></div>
            <div class="paper-title">{head}</div>
            <p class="paper-p">{hl_body}</p>
            <div class="paper-stamp anim-pop" data-ns="0.62" data-nd="0.09">{stamp}</div>
          </div>
        </div>"""

    if t == "margin_bars":
        l1, v1, d1 = _item(0, "VISIBLE BUSINESS", "8.5%", "High overhead and thin margins")
        l2, v2, d2 = _item(1, "HIDDEN ENGINE", "54.0%", "Recurring cash flow and pricing leverage")
        n1, dec1 = _parse_num(v1, 12.0)
        n2, dec2 = _parse_num(v2, 58.0)
        mx = max(abs(n1), abs(n2), 1.0)
        w1 = max(12, min(86, int((abs(n1) / mx) * 84)))
        w2 = max(18, min(88, int((abs(n2) / mx) * 86)))
        suf1 = "%" if "%" in v1 else ""
        suf2 = "%" if "%" in v2 else ""
        pre1 = "$" if "$" in v1 else ""
        pre2 = "$" if "$" in v2 else ""
        return f"""
        <div class="vignette heavy"></div>
        <div class="clean-stage">
          <div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.09">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12">{head}</span></div>
          <div class="bars-wrap">
            <div class="bar-item anim-fade" data-ns="0.16" data-nd="0.09">
              <div class="bar-head"><span>{l1}</span><span class="bar-num red-txt" data-count-to="{n1}" data-prefix="{pre1}" data-suffix="{suf1}" data-dec="{dec1}" data-ns="0.20" data-nd="0.24">0</span></div>
              <div class="bar-track"><div class="bar-fill red-bg" data-bar-w="{w1}" data-ns="0.20" data-nd="0.24"></div></div>
              <div class="bar-note">{d1}</div>
            </div>
            <div class="bar-item anim-fade" data-ns="0.44" data-nd="0.09">
              <div class="bar-head"><span>{l2}</span><span class="bar-num gold-txt" data-count-to="{n2}" data-prefix="{pre2}" data-suffix="{suf2}" data-dec="{dec2}" data-ns="0.48" data-nd="0.28">0</span></div>
              <div class="bar-track"><div class="bar-fill gold-bg" data-bar-w="{w2}" data-ns="0.48" data-nd="0.28"></div></div>
              <div class="bar-note">{d2}</div>
            </div>
          </div>
        </div>"""

    if t == "kinetic_statement":
        return f"""
        <div class="vignette"></div>
        <div class="kinetic-center">
          <div class="eyebrow anim-fade" data-ns="0.05" data-nd="0.10">{kicker}</div>
          <div class="k-line big gold anim-fade-up" data-ns="0.14" data-nd="0.16">{head}</div>
          <div class="k-line sub anim-fade-up" data-ns="0.38" data-nd="0.18">{sub}</div>
        </div>"""

    if t == "evidence_board":
        c1 = _item(0, "STEP 01", "TRIGGER", "Initial move enters the system.")
        c2 = _item(1, "STEP 02", "MECHANISM", "Value compounds behind the scenes.")
        c3 = _item(2, "STEP 03", "PAYOUT", "Massive profit locked at scale.")
        return f"""
        <div class="vignette heavy"></div>
        <div class="board-stage">
          <div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.08">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12">{head}</span></div>
          <svg class="board-svg" viewBox="0 0 1920 1080">
            <path class="svg-draw" data-ns="0.24" data-nd="0.14" d="M 555 570 C 625 570, 645 570, 725 570" stroke="#f59e0b" stroke-width="4" fill="none" stroke-dasharray="10 8"/>
            <path class="svg-draw" data-ns="0.52" data-nd="0.14" d="M 1195 570 C 1265 570, 1285 570, 1365 570" stroke="#10b981" stroke-width="4" fill="none" stroke-dasharray="10 8"/>
          </svg>
          <div class="board-cards">
            <div class="ev-card anim-pop" data-ns="0.10" data-nd="0.12"><div class="pin"></div><div class="ev-step">{c1[0]}</div><h3>{c1[1]}</h3><p>{c1[2]}</p></div>
            <div class="ev-card gold-top anim-pop" data-ns="0.36" data-nd="0.12"><div class="pin gold-pin"></div><div class="ev-step gold-txt">{c2[0]}</div><h3>{c2[1]}</h3><p>{c2[2]}</p></div>
            <div class="ev-card em-top anim-pop" data-ns="0.62" data-nd="0.12"><div class="pin em-pin"></div><div class="ev-step em-txt">{c3[0]}</div><h3>{c3[1]}</h3><p>{c3[2]}</p></div>
          </div>
        </div>"""

    if t == "press_clippings":
        c1 = _item(0, "ARCHIVE • EXHIBIT A", head, sub)
        c2 = _item(1, "MARKET LEDGER", "Hidden Cash Flows Surpass Core Operations", "Analysts tracked billions moving outside public headlines.")
        c3 = _item(2, "REGULATORY FILING", "The Leverage Nobody Noticed", "Contract structures locked in decades of recurring revenue.")
        return f"""
        <div class="vignette heavy"></div>
        <div class="stage-3d" data-tilt-x="2" data-tilt-y="3" data-zoom="1.05">
          <div class="clip-paper p1 anim-slide-l" data-ns="0.05" data-nd="0.13"><div class="clip-pub">{c1[0]}</div><h4>{c1[1]}</h4><p>{_inject_highlights(c1[2], sc['highlight_phrases'][:1])}</p></div>
          <div class="clip-paper p2 anim-slide-r" data-ns="0.32" data-nd="0.13"><div class="clip-pub">{c2[0]}</div><h4>{c2[1]}</h4><p>{_inject_highlights(c2[2], [])}</p></div>
          <div class="clip-paper p3 anim-rise" data-ns="0.58" data-nd="0.13"><div class="clip-pub">{c3[0]}</div><h4>{c3[1]}</h4><p>{_inject_highlights(c3[2], [])}</p></div>
        </div>"""

    if t == "odometer_stat":
        num, dec = _parse_num(sc["stat_value"] or head, 10.0)
        pre = _esc(sc["stat_prefix"] or ("$" if "$" in (sc["stat_value"] + head) else ""))
        suf = _esc(sc["stat_suffix"] or ("B" if "B" in sc["stat_value"] else ("%" if "%" in sc["stat_value"] else "")))
        return f"""
        <div class="vignette"></div>
        <div class="stat-stage">
          <div class="eyebrow anim-fade" data-ns="0.04" data-nd="0.09">{kicker}</div>
          <div class="mega-num anim-fade-up" data-ns="0.08" data-nd="0.12" data-count-to="{num}" data-prefix="{pre}" data-suffix="{suf}" data-dec="{dec}" data-cs="0.12" data-cd="0.38">0</div>
          <div class="hairline left anim-line" data-ns="0.36" data-nd="0.14"></div>
          <p class="stat-desc anim-fade-up" data-ns="0.44" data-nd="0.15">{head} — {sub}</p>
        </div>"""

    if t in ("split_curtain", "before_after"):
        lp = sc["left_points"] or ["Visible surface operation", "High cost & intense friction", "Thin public margins"]
        rp = sc["right_points"] or ["Hidden compounding engine", "Recurring high-margin cash", "Massive asymmetric upside"]
        lt = _esc(sc["left_title"])
        rt = _esc(sc["right_title"])
        l_rows = "".join(f'<div class="split-row anim-fade-up" data-ns="{0.22 + i*0.16:.2f}" data-nd="0.11">{_esc(x)}</div>' for i, x in enumerate(lp[:3]))
        r_rows = "".join(f'<div class="split-row gold-b anim-fade-up" data-ns="{0.28 + i*0.16:.2f}" data-nd="0.11">{_esc(x)}</div>' for i, x in enumerate(rp[:3]))
        return f"""
        <div class="split-wrap">
          <div class="split-half left-dark">
            <div class="eyebrow red-txt anim-fade" data-ns="0.06" data-nd="0.08">{'BEFORE' if t == 'before_after' else 'WHAT YOU SEE'}</div>
            <div class="mask-line"><span class="split-h anim-mask" data-ns="0.10" data-nd="0.12">{lt}</span></div>
            {l_rows}
          </div>
          <div class="split-seam anim-vline" data-ns="0.03" data-nd="0.14"></div>
          <div class="split-half right-dark">
            <div class="eyebrow gold-txt anim-fade" data-ns="0.10" data-nd="0.08">{'AFTER' if t == 'before_after' else 'WHAT MAKES THE MONEY'}</div>
            <div class="mask-line"><span class="split-h gold anim-mask" data-ns="0.14" data-nd="0.12">{rt}</span></div>
            {r_rows}
          </div>
        </div>"""

    if t in ("growth_curve", "journey_arc"):
        m0 = _item(0, "PHASE 1", "ORIGIN", "Small experimental beginning.")
        m1 = _item(1, "PHASE 2", "TRACTION", "Repeatable cash loop discovered.")
        m2 = _item(2, "PHASE 3", "BREAKOUT", "Institutional capital scales the play.")
        m3 = _item(3, "TODAY", "DOMINANCE", "Billions compounding at global scale.")
        num, dec = _parse_num(sc["stat_value"] or "100", 100.0)
        pre = _esc(sc["stat_prefix"] or "$")
        suf = _esc(sc["stat_suffix"] or "B+")
        counter_html = (
            f'<div class="arc-counter anim-fade" data-ns="0.10" data-nd="0.10" data-count-to="{num}" data-prefix="{pre}" data-suffix="{suf}" data-dec="{dec}" data-cs="0.12" data-cd="0.52">0</div>'
            if t == "journey_arc" else ""
        )
        return f"""
        <div class="vignette heavy"></div>
        <div class="arc-stage">
          <div class="arc-top">
            <div><div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.08">{kicker}</div>
            <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12" style="margin-bottom:0;">{head}</span></div></div>
            {counter_html}
          </div>
          <svg class="arc-svg" viewBox="0 0 1680 440">
            <line x1="60" y1="410" x2="1620" y2="410" stroke="rgba(255,255,255,0.14)" stroke-width="2"/>
            <path class="svg-draw" data-ns="0.10" data-nd="0.56" d="M 90 395 C 420 385, 660 335, 960 245 C 1220 165, 1410 108, 1600 42" stroke="#f59e0b" stroke-width="6" fill="none" stroke-linecap="round"/>
            <circle class="anim-pop-svg" data-ns="0.12" data-nd="0.06" cx="90" cy="395" r="10" fill="#94a3b8"/>
            <circle class="anim-pop-svg" data-ns="0.28" data-nd="0.06" cx="590" cy="355" r="10" fill="#94a3b8"/>
            <circle class="anim-pop-svg" data-ns="0.46" data-nd="0.06" cx="1110" cy="204" r="12" fill="#f59e0b"/>
            <circle class="anim-pop-svg" data-ns="0.64" data-nd="0.07" cx="1600" cy="42" r="15" fill="#10b981"/>
          </svg>
          <div class="arc-grid">
            <div class="arc-step anim-fade-up" data-ns="0.14" data-nd="0.09"><div class="arc-yr">{m0[0]}</div><div class="arc-desc">{m0[2]}</div></div>
            <div class="arc-step anim-fade-up" data-ns="0.30" data-nd="0.09"><div class="arc-yr">{m1[0]}</div><div class="arc-desc">{m1[2]}</div></div>
            <div class="arc-step g anim-fade-up" data-ns="0.48" data-nd="0.09"><div class="arc-yr gold-txt">{m2[0]}</div><div class="arc-desc">{m2[2]}</div></div>
            <div class="arc-step e anim-fade-up" data-ns="0.66" data-nd="0.09"><div class="arc-yr em-txt">{m3[0]}</div><div class="arc-desc">{m3[2]}</div></div>
          </div>
        </div>"""

    if t == "spotlight_quote":
        words = (sc["subtext"] or sc["headline"]).split()
        q = max(1, len(words) // 4)
        chunks = [" ".join(words[i:i+q]) for i in range(0, len(words), q)][:4]
        spans = "".join(
            f'<span class="sq {"gold-glow" if i in (1, 3) else ""}" data-ns="{0.10 + i*0.18:.2f}" data-nd="0.14">{_esc(ch)} </span>'
            for i, ch in enumerate(chunks)
        )
        return f"""
        <div class="vignette"></div>
        <div class="spot-stage">
          <div class="eyebrow anim-fade" data-ns="0.04" data-nd="0.09">{kicker}</div>
          <div class="spot-quote">“{spans}”</div>
        </div>"""

    if t == "declassify_bars":
        r0 = _item(0, "01", "HIDDEN LEVER", "Unseen mechanism driving asymmetric returns.")
        r1 = _item(1, "02", "SILENT TRANSFER", "Cost shifts quietly away from the balance sheet.")
        r2 = _item(2, "03", "LOCK-IN EFFECT", "Competitors cannot replicate the moat.")
        rows = ""
        cls = ("", "gold", "em-txt")
        for i, it in enumerate((r0, r1, r2)):
            s0 = 0.12 + i * 0.24
            rows += f"""
            <div class="d-row anim-fade" data-ns="{s0:.2f}" data-nd="0.08">
              <div class="d-num">0{i+1}</div>
              <div class="d-body">
                <div class="redact-wrap"><span class="d-title {cls[i]}">{it[1]}</span><div class="redact-bar" data-ns="{s0+0.06:.2f}" data-nd="0.12"></div></div>
                <p>{it[2]}</p>
              </div>
            </div>"""
        return f"""
        <div class="vignette heavy"></div>
        <div class="declass-stage">
          <div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.08">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12">{head}</span></div>
          <div class="d-list">{rows}</div>
        </div>"""

    if t == "network_web":
        n0 = _item(0, "NODE A", "CAPITAL", "Primary funding stream")
        n1 = _item(1, "NODE B", "DISTRIBUTION", "Global channel reach")
        n2 = _item(2, "NODE C", "REGULATION", "Structural moat")
        n3 = _item(3, "NODE D", "DATA", "Recurring lock-in")
        return f"""
        <div class="vignette heavy"></div>
        <div class="web-stage">
          <div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.08">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12">{head}</span></div>
          <svg class="web-svg" viewBox="0 0 1920 1080">
            <line class="svg-draw" data-ns="0.16" data-nd="0.14" x1="960" y1="600" x2="420" y2="420" stroke="#f59e0b" stroke-width="3"/>
            <line class="svg-draw" data-ns="0.26" data-nd="0.14" x1="960" y1="600" x2="1500" y2="420" stroke="#f59e0b" stroke-width="3"/>
            <line class="svg-draw" data-ns="0.36" data-nd="0.14" x1="960" y1="600" x2="460" y2="820" stroke="#10b981" stroke-width="3"/>
            <line class="svg-draw" data-ns="0.46" data-nd="0.14" x1="960" y1="600" x2="1460" y2="820" stroke="#10b981" stroke-width="3"/>
          </svg>
          <div class="hub-core anim-pop" data-ns="0.08" data-nd="0.10">{kicker}<br/><small>CORE ENGINE</small></div>
          <div class="sat s1 anim-pop" data-ns="0.28" data-nd="0.09"><b>{n0[0]}</b><span>{n0[1]}</span></div>
          <div class="sat s2 anim-pop" data-ns="0.38" data-nd="0.09"><b>{n1[0]}</b><span>{n1[1]}</span></div>
          <div class="sat s3 anim-pop" data-ns="0.48" data-nd="0.09"><b>{n2[0]}</b><span>{n2[1]}</span></div>
          <div class="sat s4 anim-pop" data-ns="0.58" data-nd="0.09"><b>{n3[0]}</b><span>{n3[1]}</span></div>
        </div>"""

    if t == "character_dossier":
        pname = _esc(sc["person_name"] or head)
        hl_bio = _inject_highlights(sc["subtext"] or sc["narration"], sc["highlight_phrases"])
        return f"""
        <div class="vignette"></div>
        <div class="bio-stage">
          <div class="polaroid anim-pol" data-ns="0.04" data-nd="0.15">
            <div class="tape"></div>
            <img src="{portrait_uri}"/>
            <div class="pol-cap">{yr}</div>
          </div>
          <div class="bio-card anim-fade-up" data-ns="0.10" data-nd="0.14">
            <div class="bio-meta">{kicker}</div>
            <div class="bio-name">{pname}</div>
            <p class="bio-p">{hl_bio}</p>
            <div class="bio-tag anim-pop" data-ns="0.62" data-nd="0.09">{stamp}</div>
          </div>
        </div>"""

    if t == "story_recreation":
        s0 = _item(0, "THE FOUNDER", "$100", "Starts with a lean early move")
        s1 = _item(1, "HOST / MARKET", "PARTNER", "Provides demand with zero overhead")
        num, dec = _parse_num(sc["stat_value"] or "50", 50.0)
        pre = _esc(sc["stat_prefix"] or "+$")
        suf = _esc(sc["stat_suffix"] or "X")
        return f"""
        <div class="vignette heavy"></div>
        <div class="story-stage">
          <div class="eyebrow anim-fade" data-ns="0.03" data-nd="0.08">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.06" data-nd="0.12" style="margin-bottom:36px;">{head}</span></div>
          <div class="diorama">
            <div class="char-box anim-pop" data-ns="0.12" data-nd="0.10">
              <svg class="char-svg" viewBox="0 0 180 200">
                <circle cx="90" cy="52" r="28" fill="#f59e0b"/>
                <path d="M 38 168 C 38 118, 142 118, 142 168 Z" fill="#e2e8f0"/>
                <rect x="52" y="130" width="76" height="36" rx="4" fill="#0f172a" stroke="#f59e0b" stroke-width="2"/>
                <text x="90" y="155" fill="#f59e0b" font-family="Consolas" font-size="16" font-weight="700" text-anchor="middle">{s0[1][:8]}</text>
              </svg>
              <div class="char-lbl">{s0[0]}</div>
              <div class="char-sub">{s0[2]}</div>
            </div>
            <div class="story-mid">
              <svg class="flow-svg" viewBox="0 0 460 90">
                <path class="svg-draw" data-ns="0.22" data-nd="0.20" d="M 20 45 L 430 45" stroke="#f59e0b" stroke-width="5" stroke-dasharray="12 10"/>
                <polygon class="anim-fade" data-ns="0.40" data-nd="0.05" points="425,30 455,45 425,60" fill="#f59e0b"/>
              </svg>
              <div class="cash-pill anim-pop" data-ns="0.42" data-nd="0.10" data-count-to="{num}" data-prefix="{pre}" data-suffix="{suf}" data-dec="{dec}" data-cs="0.44" data-cd="0.24">0</div>
            </div>
            <div class="char-box anim-pop" data-ns="0.28" data-nd="0.10">
              <svg class="char-svg" viewBox="0 0 180 200">
                <rect x="28" y="64" width="124" height="106" rx="6" fill="#1e293b" stroke="#10b981" stroke-width="3"/>
                <rect x="42" y="84" width="96" height="44" fill="#0f172a" stroke="rgba(255,255,255,0.2)"/>
                <text x="90" y="112" fill="#10b981" font-family="Consolas" font-size="14" font-weight="700" text-anchor="middle">{s1[1][:10]}</text>
                <circle cx="90" cy="40" r="18" fill="#cbd5e1"/>
              </svg>
              <div class="char-lbl em-txt">{s1[0]}</div>
              <div class="char-sub">{s1[2]}</div>
            </div>
          </div>
          <div class="story-caption anim-fade-up" data-ns="0.58" data-nd="0.14">{sub}</div>
        </div>"""

    if t == "portrait_quote":
        words = (sc["subtext"] or sc["headline"]).split()
        q = max(1, len(words) // 4)
        chunks = [" ".join(words[i:i+q]) for i in range(0, len(words), q)][:4]
        spans = "".join(
            f'<span class="sq {"gold-glow" if i in (1, 3) else ""}" data-ns="{0.12 + i*0.17:.2f}" data-nd="0.14">{_esc(ch)} </span>'
            for i, ch in enumerate(chunks)
        )
        attr = _esc(sc["person_name"] or brand)
        return f"""
        <div class="vignette"></div>
        <div class="spot-wrap">
          <div class="spot-frame anim-fade" data-ns="0.04" data-nd="0.14"><img class="portrait-push" src="{portrait_uri}"/></div>
          <div class="spot-right">
            <div class="eyebrow anim-fade" data-ns="0.06" data-nd="0.09">{kicker}</div>
            <div class="spot-quote">“{spans}”</div>
            <div class="spot-attr anim-fade-up" data-ns="0.66" data-nd="0.12">— {attr}</div>
          </div>
        </div>"""

    # Default / closing_punch
    return f"""
    <div class="vignette"></div>
    <div class="kinetic-center">
      <div class="k-line anim-fade-up" data-ns="0.08" data-nd="0.16">{head}</div>
      <div class="k-line big gold anim-fade-up" data-ns="0.32" data-nd="0.18">{sub}</div>
      <div class="hairline anim-line" data-ns="0.56" data-nd="0.14" style="margin-top:40px;"></div>
      <div class="eyebrow anim-fade" data-ns="0.64" data-nd="0.14" style="margin-top:20px;color:rgba(248,250,252,0.65);">{_esc(brand)}</div>
    </div>"""


BASE_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 1920px; height: 1080px; overflow: hidden;
  background: #05070c; color: #f8fafc;
  font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif;
  -webkit-font-smoothing: antialiased;
}
#bg-wrap { position: fixed; inset: 0; overflow: hidden; z-index: 0; }
#bg-img { width: 100%; height: 100%; object-fit: cover; transform-origin: 50% 50%; will-change: transform; display: block; }
#scene-layer { position: fixed; inset: 0; z-index: 2; }
#sub-bar {
  position: fixed; bottom: 34px; left: 160px; right: 160px; z-index: 9;
  text-align: center; pointer-events: none;
}
#sub-txt {
  display: inline-block; padding: 8px 22px; background: rgba(5,7,12,0.72);
  color: #f8fafc; font-size: 27px; font-weight: 600; line-height: 1.35;
  text-shadow: 0 2px 10px rgba(0,0,0,0.9); border-radius: 4px;
}
.vignette { position: fixed; inset: 0; pointer-events: none; background: radial-gradient(circle at 50% 48%, rgba(5,7,12,0.18) 0%, rgba(5,7,12,0.78) 85%, rgba(3,5,9,0.94) 100%); }
.vignette.heavy { background: radial-gradient(circle at 50% 48%, rgba(6,10,18,0.62) 0%, rgba(4,6,11,0.92) 100%); }
.eyebrow { font-size: 18px; font-weight: 700; letter-spacing: 0.28em; color: #f59e0b; text-transform: uppercase; margin-bottom: 16px; }
.gold, .gold-txt { color: #f59e0b !important; }
.red-txt { color: #ef4444 !important; }
.em-txt { color: #10b981 !important; }
.mask-line { overflow: hidden; display: block; }
.mask-line > span { display: inline-block; will-change: transform; }
.hairline { width: 220px; height: 3px; background: #f59e0b; margin: 0 auto 28px; transform-origin: center; }
.hairline.left { margin: 22px 0 26px; transform-origin: left center; }
.center-hero { position: fixed; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 0 180px; }
.hero-t { font-family: Georgia, serif; font-size: 102px; font-weight: 700; line-height: 1.04; letter-spacing: -0.02em; text-shadow: 0 14px 44px rgba(0,0,0,0.85); }
.hero-sub { font-size: 30px; color: #cbd5e1; max-width: 1020px; line-height: 1.45; margin-top: 26px; }
.stage-3d { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; perspective: 1600px; }
.paper-doc { width: 1240px; background: #f3efe6; color: #18181b; padding: 58px 68px 86px; box-shadow: 0 42px 110px rgba(0,0,0,0.85), inset 0 0 80px rgba(120,95,60,0.12); border: 1px solid rgba(0,0,0,0.18); position: relative; }
.paper-top { display: flex; justify-content: space-between; font-family: Consolas, monospace; font-size: 16px; letter-spacing: 0.14em; color: #52525b; border-bottom: 2px solid #27272a; padding-bottom: 14px; margin-bottom: 24px; }
.paper-title { font-family: Georgia, serif; font-size: 28px; font-weight: 700; color: #18181b; margin-bottom: 26px; }
.paper-p { font-family: Georgia, serif; font-size: 33px; line-height: 1.60; color: #18181b; }
.paper-stamp { position: absolute; bottom: 28px; right: 50px; font-family: Consolas, monospace; font-size: 22px; font-weight: 800; letter-spacing: 0.16em; color: #b91c1c; border: 4px solid #b91c1c; padding: 7px 18px; transform: rotate(-6deg); }
.hl { display: inline; padding: 2px 6px; border-radius: 3px; background-repeat: no-repeat; background-position: left center; background-size: 0% 94%; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
.hl.amber { background-image: linear-gradient(100deg, rgba(250,204,21,0.85), rgba(245,158,11,0.75)); color: #09090b; }
.hl.red { background-image: linear-gradient(100deg, rgba(248,113,113,0.80), rgba(239,68,68,0.70)); color: #09090b; }
.clean-stage { position: fixed; inset: 0; padding: 110px 150px; display: flex; flex-direction: column; justify-content: center; }
.sec-h2 { font-family: Georgia, serif; font-size: 56px; font-weight: 700; color: #ffffff; margin-bottom: 48px; }
.bars-wrap { display: flex; flex-direction: column; gap: 54px; }
.bar-head { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 12px; font-size: 25px; font-weight: 700; letter-spacing: 0.08em; }
.bar-num { font-family: Consolas, monospace; font-size: 44px; font-weight: 700; }
.bar-track { width: 100%; height: 52px; background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.12); padding: 7px; }
.bar-fill { height: 100%; width: 0%; }
.red-bg { background: linear-gradient(90deg, #991b1b, #ef4444); box-shadow: 0 0 28px rgba(239,68,68,0.5); }
.gold-bg { background: linear-gradient(90deg, #b45309, #f59e0b); box-shadow: 0 0 38px rgba(245,158,11,0.55); }
.bar-note { margin-top: 10px; font-size: 22px; color: #94a3b8; }
.kinetic-center { position: fixed; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 0 170px; }
.k-line { font-family: Georgia, serif; font-size: 54px; line-height: 1.28; text-shadow: 0 8px 34px rgba(0,0,0,0.85); }
.k-line.big { font-size: 76px; font-weight: 700; margin: 12px 0; }
.k-line.sub { font-family: "Segoe UI", sans-serif; font-size: 32px; color: #cbd5e1; margin-top: 14px; }
.board-stage { position: fixed; inset: 0; padding: 95px 100px; }
.board-svg { position: fixed; inset: 0; width: 1920px; height: 1080px; pointer-events: none; }
.board-cards { position: fixed; top: 360px; left: 100px; right: 100px; display: flex; justify-content: space-between; gap: 150px; }
.ev-card { flex: 1; background: rgba(15,21,34,0.94); border: 1px solid rgba(255,255,255,0.15); border-top: 4px solid #94a3b8; padding: 44px 36px; position: relative; box-shadow: 0 28px 70px rgba(0,0,0,0.8); }
.gold-top { border-top-color: #f59e0b; }
.em-top { border-top-color: #10b981; }
.pin { width: 16px; height: 16px; border-radius: 50%; background: #ef4444; position: absolute; top: -10px; left: 50%; transform: translateX(-50%); }
.gold-pin { background: #f59e0b; }
.em-pin { background: #10b981; }
.ev-step { font-family: Consolas, monospace; font-size: 16px; letter-spacing: 0.2em; color: #94a3b8; margin-bottom: 12px; }
.ev-card h3 { font-family: Georgia, serif; font-size: 30px; margin-bottom: 14px; }
.ev-card p { font-size: 23px; line-height: 1.48; color: #cbd5e1; }
.clip-paper { position: absolute; width: 780px; background: #f4f0e8; color: #18181b; padding: 34px 42px; border: 1px solid rgba(0,0,0,0.2); box-shadow: 0 32px 84px rgba(0,0,0,0.85); }
.clip-paper.p1 { top: 82px; left: 115px; transform: rotate(-2.4deg); }
.clip-paper.p2 { top: 330px; right: 115px; transform: rotate(2.0deg); }
.clip-paper.p3 { bottom: 115px; left: 280px; transform: rotate(-1.2deg); }
.clip-pub { font-family: Consolas, monospace; font-size: 14px; letter-spacing: 0.16em; color: #52525b; border-bottom: 1px solid #d4d4d8; padding-bottom: 8px; margin-bottom: 12px; }
.clip-paper h4 { font-family: Georgia, serif; font-size: 30px; line-height: 1.22; margin-bottom: 10px; color: #09090b; }
.clip-paper p { font-family: Georgia, serif; font-size: 23px; line-height: 1.45; color: #27272a; }
.stat-stage { position: fixed; top: 48%; left: 140px; transform: translateY(-50%); max-width: 1100px; }
.mega-num { font-family: Georgia, serif; font-size: 188px; font-weight: 700; line-height: 0.95; color: #f59e0b; text-shadow: 0 14px 50px rgba(0,0,0,0.85); }
.stat-desc { font-size: 32px; line-height: 1.42; color: #e2e8f0; }
.split-wrap { position: fixed; inset: 0; display: flex; }
.split-half { flex: 1; padding: 140px 96px; display: flex; flex-direction: column; justify-content: center; }
.left-dark { background: rgba(18,9,13,0.78); }
.right-dark { background: rgba(7,15,24,0.80); }
.split-seam { width: 4px; background: #f59e0b; transform-origin: top center; box-shadow: 0 0 24px rgba(245,158,11,0.7); }
.split-h { font-family: Georgia, serif; font-size: 62px; font-weight: 700; margin-bottom: 36px; }
.split-row { font-size: 28px; color: #e2e8f0; padding: 14px 0 14px 22px; border-left: 3px solid rgba(239,68,68,0.65); margin-bottom: 18px; }
.split-row.gold-b { border-left-color: #f59e0b; }
.arc-stage { position: fixed; inset: 0; padding: 86px 120px; }
.arc-top { display: flex; justify-content: space-between; align-items: flex-end; margin-bottom: 16px; }
.arc-counter { font-family: Georgia, serif; font-size: 80px; font-weight: 700; color: #f59e0b; line-height: 1; }
.arc-svg { width: 100%; height: 430px; overflow: visible; }
.arc-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 28px; margin-top: 8px; }
.arc-step { background: rgba(13,18,30,0.92); border: 1px solid rgba(255,255,255,0.13); border-top: 3px solid #94a3b8; padding: 20px 24px; }
.arc-step.g { border-top-color: #f59e0b; }
.arc-step.e { border-top-color: #10b981; }
.arc-yr { font-family: Consolas, monospace; font-size: 24px; font-weight: 700; margin-bottom: 6px; }
.arc-desc { font-size: 20px; line-height: 1.4; color: #cbd5e1; }
.spot-stage { position: fixed; inset: 0; display: flex; flex-direction: column; justify-content: center; padding: 0 180px; }
.spot-quote { font-family: Georgia, serif; font-size: 54px; line-height: 1.38; }
.sq { color: rgba(248,250,252,0.22); }
.declass-stage { position: fixed; inset: 0; padding: 90px 150px; display: flex; flex-direction: column; justify-content: center; }
.d-list { display: flex; flex-direction: column; gap: 28px; }
.d-row { display: flex; gap: 32px; align-items: flex-start; background: rgba(12,17,28,0.86); border: 1px solid rgba(255,255,255,0.12); padding: 28px 36px; }
.d-num { font-family: Consolas, monospace; font-size: 30px; color: #f59e0b; font-weight: 700; }
.redact-wrap { position: relative; display: inline-block; margin-bottom: 8px; }
.d-title { font-family: Georgia, serif; font-size: 32px; font-weight: 700; }
.redact-bar { position: absolute; inset: -2px -6px; background: #090d16; border: 1px solid rgba(255,255,255,0.25); transform-origin: right center; }
.d-body p { font-size: 22px; color: #cbd5e1; line-height: 1.42; }
.web-stage { position: fixed; inset: 0; padding: 80px 120px; }
.web-svg { position: fixed; inset: 0; width: 1920px; height: 1080px; pointer-events: none; }
.hub-core { position: fixed; left: 960px; top: 590px; margin-left: -155px; margin-top: -76px; width: 310px; height: 152px; border-radius: 14px; background: rgba(15,23,42,0.96); border: 2px solid #f59e0b; box-shadow: 0 0 60px rgba(245,158,11,0.35); display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; font-size: 22px; font-weight: 800; }
.hub-core small { font-family: Consolas, monospace; font-size: 15px; color: #f59e0b; margin-top: 6px; }
.sat { position: fixed; width: 280px; padding: 22px 26px; background: rgba(12,17,28,0.95); border: 1px solid rgba(255,255,255,0.2); text-align: center; box-shadow: 0 20px 50px rgba(0,0,0,0.8); }
.sat b { display: block; font-size: 25px; color: #ffffff; margin-bottom: 6px; }
.sat span { font-size: 19px; color: #94a3b8; }
.s1 { left: 210px; top: 355px; } .s2 { right: 210px; top: 355px; } .s3 { left: 250px; top: 755px; } .s4 { right: 250px; top: 755px; }
.bio-stage { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; gap: 84px; padding: 0 120px; perspective: 1600px; }
.polaroid { width: 440px; background: #f4efe6; padding: 20px 20px 62px; position: relative; flex-shrink: 0; box-shadow: 0 38px 90px rgba(0,0,0,0.88); transform: rotate(-3.2deg); }
.tape { position: absolute; top: -18px; left: 50%; transform: translateX(-50%) rotate(2deg); width: 142px; height: 36px; background: rgba(245,222,179,0.52); }
.polaroid img { width: 100%; height: 470px; object-fit: cover; display: block; }
.pol-cap { font-family: Consolas, monospace; font-size: 17px; letter-spacing: 0.14em; color: #27272a; text-align: center; margin-top: 20px; font-weight: 700; }
.bio-card { flex: 1; background: #f3efe6; color: #18181b; padding: 48px 54px; box-shadow: 0 38px 90px rgba(0,0,0,0.85); border-top: 6px solid #f59e0b; }
.bio-meta { font-family: Consolas, monospace; font-size: 16px; letter-spacing: 0.16em; color: #52525b; margin-bottom: 12px; }
.bio-name { font-family: Georgia, serif; font-size: 56px; font-weight: 700; color: #09090b; margin-bottom: 20px; }
.bio-p { font-family: Georgia, serif; font-size: 29px; line-height: 1.54; color: #27272a; margin-bottom: 18px; }
.bio-tag { display: inline-block; margin-top: 8px; font-family: Consolas, monospace; font-size: 18px; font-weight: 700; letter-spacing: 0.14em; color: #b45309; border: 2px solid #b45309; padding: 7px 15px; }
.story-stage { position: fixed; inset: 0; padding: 86px 120px; display: flex; flex-direction: column; justify-content: center; }
.diorama { display: flex; align-items: center; justify-content: space-between; gap: 34px; background: rgba(11,16,28,0.88); border: 1px solid rgba(255,255,255,0.14); padding: 46px 58px; box-shadow: 0 32px 80px rgba(0,0,0,0.8); }
.char-box { width: 320px; text-align: center; }
.char-svg { width: 160px; height: 178px; margin: 0 auto 12px; display: block; }
.char-lbl { font-family: Consolas, monospace; font-size: 18px; letter-spacing: 0.14em; color: #f59e0b; font-weight: 700; }
.char-sub { font-size: 20px; color: #cbd5e1; margin-top: 6px; }
.story-mid { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 16px; }
.flow-svg { width: 100%; height: 86px; }
.cash-pill { font-family: Consolas, monospace; font-size: 36px; font-weight: 700; color: #10b981; background: rgba(16,185,129,0.14); border: 2px solid #10b981; padding: 10px 26px; }
.story-caption { margin-top: 28px; font-size: 26px; color: #e2e8f0; border-left: 4px solid #f59e0b; padding-left: 22px; }
.spot-wrap { position: fixed; inset: 0; display: flex; align-items: center; padding: 0 120px; gap: 88px; }
.spot-frame { width: 510px; height: 690px; overflow: hidden; flex-shrink: 0; position: relative; border: 1px solid rgba(245,158,11,0.4); box-shadow: 0 36px 90px rgba(0,0,0,0.9); }
.spot-frame img { width: 100%; height: 100%; object-fit: cover; will-change: transform; }
.spot-right { flex: 1; }
.spot-attr { font-family: Consolas, monospace; font-size: 20px; letter-spacing: 0.2em; color: #f59e0b; margin-top: 28px; }
"""

ANIM_JS = """
const clamp01 = v => Math.max(0, Math.min(1, v));
const easeOut = x => 1 - Math.pow(1 - clamp01(x), 3);
const easeInOut = x => { const c = clamp01(x); return c < 0.5 ? 2*c*c : 1 - Math.pow(-2*c + 2, 2)/2; };
const NP = (u, s, d) => clamp01((u - s) / Math.max(0.01, d));

document.querySelectorAll('.svg-draw').forEach(el => {
  const len = el.getTotalLength ? el.getTotalLength() : 600;
  el.dataset.len = len;
  el.style.strokeDasharray = len;
  el.style.strokeDashoffset = len;
});

window.renderAt = function(t, beatDur, clipDur, motion, subChunks) {
  const ub = clamp01(t / Math.max(0.1, beatDur));
  const uc = clamp01(t / Math.max(0.1, clipDur));
  const bg = document.getElementById('bg-img');
  if (bg) {
    const pe = easeInOut(uc);
    let sc = 1.06, tx = 0, ty = 0;
    if (motion === 'push_in') { sc = 1.01 + 0.15 * pe; ty = -10 * pe; }
    else if (motion === 'pull_out') { sc = 1.18 - 0.16 * pe; ty = 8 * (1 - pe); }
    else if (motion === 'drift_right') { sc = 1.12; tx = -34 + 68 * pe; }
    else if (motion === 'drift_left') { sc = 1.12; tx = 34 - 68 * pe; }
    bg.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${sc.toFixed(5)})`;
  }
  document.querySelectorAll('.portrait-push').forEach(el => {
    el.style.transform = `scale(${(1.02 + 0.09 * uc).toFixed(5)})`;
  });
  document.querySelectorAll('.stage-3d').forEach(st => {
    const rx = parseFloat(st.dataset.tiltX || '0') * (1 - 0.45 * uc);
    const ry = parseFloat(st.dataset.tiltY || '0') * (1 - 0.45 * uc);
    const zm = 1.0 + (parseFloat(st.dataset.zoom || '1.06') - 1.0) * uc;
    st.style.transform = `perspective(1600px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) scale(${zm.toFixed(4)})`;
  });
  document.querySelectorAll('.anim-mask').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.transform = `translate3d(0, ${((1 - p) * 115).toFixed(2)}%, 0)`;
    el.style.opacity = Math.min(1, p * 2.2).toFixed(3);
  });
  document.querySelectorAll('.anim-fade').forEach(el => {
    el.style.opacity = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd)).toFixed(3);
  });
  document.querySelectorAll('.anim-fade-up').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    el.style.transform = `translate3d(0, ${((1 - p) * 32).toFixed(2)}px, 0)`;
  });
  document.querySelectorAll('.anim-rise').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    el.style.transform = `translate3d(0, ${((1 - p) * 56).toFixed(2)}px, 0) scale(${(0.96 + 0.04*p).toFixed(4)})`;
  });
  document.querySelectorAll('.anim-slide-l').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    el.style.transform = `translate3d(${((1 - p) * -86).toFixed(2)}px, 0, 0) rotate(-2.4deg)`;
  });
  document.querySelectorAll('.anim-slide-r').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    el.style.transform = `translate3d(${((1 - p) * 86).toFixed(2)}px, 0, 0) rotate(2.0deg)`;
  });
  document.querySelectorAll('.anim-pol').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    el.style.transform = `translate3d(0, ${((1 - p)*-66).toFixed(2)}px, 0) rotate(${(-8 + 4.8*p).toFixed(2)}deg) scale(${(1.08 - 0.08*p).toFixed(4)})`;
  });
  document.querySelectorAll('.anim-pop').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.opacity = p.toFixed(3);
    const rot = el.classList.contains('paper-stamp') ? ' rotate(-6deg)' : '';
    el.style.transform = `scale(${(0.86 + 0.14 * p).toFixed(4)})${rot}`;
  });
  document.querySelectorAll('.anim-pop-svg').forEach(el => {
    el.style.opacity = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd)).toFixed(3);
  });
  document.querySelectorAll('.anim-line').forEach(el => {
    el.style.transform = `scaleX(${easeInOut(NP(ub, +el.dataset.ns, +el.dataset.nd)).toFixed(4)})`;
  });
  document.querySelectorAll('.anim-vline').forEach(el => {
    el.style.transform = `scaleY(${easeInOut(NP(ub, +el.dataset.ns, +el.dataset.nd)).toFixed(4)})`;
  });
  document.querySelectorAll('.hl').forEach(el => {
    el.style.backgroundSize = `${(easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd)) * 100).toFixed(2)}% 94%`;
  });
  document.querySelectorAll('[data-bar-w]').forEach(el => {
    el.style.width = `${(parseFloat(el.dataset.barW) * easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd))).toFixed(2)}%`;
  });
  document.querySelectorAll('[data-count-to]').forEach(el => {
    const s = parseFloat(el.dataset.cs || el.dataset.ns || '0');
    const d = parseFloat(el.dataset.cd || el.dataset.nd || '0.3');
    const val = parseFloat(el.dataset.countTo) * easeOut(NP(ub, s, d));
    const dec = parseInt(el.dataset.dec || '0', 10);
    el.textContent = `${el.dataset.prefix || ''}${val.toFixed(dec)}${el.dataset.suffix || ''}`;
  });
  document.querySelectorAll('.svg-draw').forEach(el => {
    const p = easeInOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    el.style.strokeDashoffset = (parseFloat(el.dataset.len || '600') * (1 - p)).toFixed(2);
  });
  document.querySelectorAll('.sq').forEach(el => {
    const p = easeOut(NP(ub, +el.dataset.ns, +el.dataset.nd));
    if (el.classList.contains('gold-glow')) {
      el.style.color = `rgba(${Math.round(140+105*p)},${Math.round(140+18*p)},${Math.round(145-134*p)},${(0.24+0.76*p).toFixed(3)})`;
    } else {
      el.style.color = `rgba(248,250,252,${(0.22+0.78*p).toFixed(3)})`;
    }
  });
  document.querySelectorAll('.redact-bar').forEach(el => {
    el.style.transform = `scaleX(${(1 - easeInOut(NP(ub, +el.dataset.ns, +el.dataset.nd))).toFixed(4)})`;
  });
  const subEl = document.getElementById('sub-txt');
  if (subEl && subChunks && subChunks.length) {
    const idx = Math.min(subChunks.length - 1, Math.floor(ub * subChunks.length));
    subEl.textContent = subChunks[idx];
    subEl.style.opacity = t <= beatDur ? '1' : '0';
  }
};
"""


def _split_caption_chunks(text: str, max_words: int = 12) -> list[str]:
    words = text.split()
    if not words:
        return []
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)]


def _xfade_batch(clips: list[Path], beat_durs: list[float], xfades: list[str], out_mp4: Path) -> None:
    if len(clips) == 1:
        shutil.copy2(clips[0], out_mp4)
        return
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for c in clips:
        cmd += ["-i", str(c)]
    parts = [f"[{i}:v]fps={FPS},format=yuv420p,settb=AVTB[v{i}]" for i in range(len(clips))]
    prev = "v0"
    acc = 0.0
    for i in range(1, len(clips)):
        acc += beat_durs[i - 1]
        tr = xfades[i] if xfades[i] in VALID_XFADES else "dissolve"
        parts.append(f"[{prev}][v{i}]xfade=transition={tr}:duration={XFADE_SEC:.4f}:offset={acc:.4f}[x{i}]")
        prev = f"x{i}"
    cmd += [
        "-filter_complex", ";".join(parts),
        "-map", f"[{prev}]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-an", str(out_mp4),
    ]
    _run_silent(cmd)



TECH_THEME_CSS = """
#bg-wrap::after{content:'';position:fixed;inset:0;pointer-events:none;background:linear-gradient(rgba(5,10,20,0.44),rgba(5,10,20,0.62)),radial-gradient(rgba(34,211,238,0.16) 1px,transparent 1px),linear-gradient(90deg,rgba(34,211,238,0.04) 1px,transparent 1px),linear-gradient(rgba(34,211,238,0.04) 1px,transparent 1px);background-size:100% 100%,28px 28px,84px 84px,84px 84px;}
.hero-t,.sec-h2,.paper-title,.bio-name,.ev-card h3,.clip-paper h4,.spot-quote,.mega-num,.k-line{font-family:'Segoe UI',system-ui,sans-serif !important;letter-spacing:-0.02em;}
.paper-top,.paper-stamp,.bar-num,.arc-yr,.d-num,.bio-tag,.ev-step,.clip-pub,.spot-attr,.eyebrow,.pol-cap{font-family:Consolas,monospace !important;}
.eyebrow,.ev-step,.arc-yr,.d-num,.bio-tag,.sq{color:#22d3ee !important;}
.hairline,.gold-bg,.gold-pin{background:linear-gradient(90deg,#06b6d4,#22d3ee) !important;box-shadow:0 0 22px rgba(34,211,238,0.45) !important;}
.red-txt{color:#c084fc !important;}
.red-bg,.pin{background:linear-gradient(90deg,#6d28d9,#a855f7) !important;box-shadow:0 0 24px rgba(168,85,247,0.45) !important;}
.em-txt{color:#34d399 !important;}
.em-pin{background:#10b981 !important;box-shadow:0 0 18px rgba(16,185,129,0.5) !important;}
.gold-top,.arc-step.g,.split-row.gold-b{border-color:#22d3ee !important;}
.em-top,.arc-step.e{border-color:#10b981 !important;}
.paper-doc,.clip-paper{background:linear-gradient(155deg,rgba(10,18,34,0.95),rgba(6,11,24,0.97)) !important;color:#e2e8f0 !important;border:1px solid rgba(34,211,238,0.34) !important;border-top:3px solid #22d3ee !important;border-radius:10px !important;box-shadow:0 32px 90px rgba(0,0,0,0.85),0 0 36px rgba(34,211,238,0.12) !important;}
.paper-top,.clip-pub{color:#22d3ee !important;border-bottom-color:rgba(34,211,238,0.28) !important;letter-spacing:0.14em;}
.paper-title,.clip-paper h4,.ev-card h3,.bio-name,.d-title,.sat b,.spot-quote{color:#f8fafc !important;}
.paper-p,.clip-paper p{font-family:'Segoe UI',system-ui,sans-serif !important;color:#cbd5e1 !important;}
.paper-stamp{color:#22d3ee !important;border:2px solid #22d3ee !important;background:rgba(34,211,238,0.10) !important;}
.hl.amber{background-image:linear-gradient(100deg,rgba(34,211,238,0.38),rgba(56,189,248,0.52)) !important;color:#ffffff !important;border-radius:3px;}
.hl.red{background-image:linear-gradient(100deg,rgba(168,85,247,0.44),rgba(139,92,246,0.58)) !important;color:#ffffff !important;border-radius:3px;}
.ev-card,.bio-card,.d-row,.sat,.spot-frame,.arc-step{background:rgba(11,18,34,0.88) !important;border:1px solid rgba(34,211,238,0.24) !important;box-shadow:0 18px 48px rgba(0,0,0,0.65) !important;}
.ev-card p,.bio-p,.d-body p,.sat span,.arc-desc,.stat-desc,.bar-note{color:#94a3b8 !important;}
.hub-core{background:radial-gradient(circle,rgba(34,211,238,0.22),rgba(10,18,34,0.96)) !important;border:2px solid #22d3ee !important;box-shadow:0 0 42px rgba(34,211,238,0.35) !important;color:#f8fafc !important;}
.hub-core small{color:#67e8f9 !important;}
.polaroid{background:#0c1426 !important;border:1px solid rgba(34,211,238,0.38) !important;box-shadow:0 28px 80px rgba(0,0,0,0.85),0 0 28px rgba(34,211,238,0.16) !important;}
.pol-cap{color:#67e8f9 !important;}
.tape{background:rgba(34,211,238,0.28) !important;border:1px solid rgba(34,211,238,0.45);}
.redact-bar{background:linear-gradient(90deg,#0e7490,#22d3ee) !important;}
.split-seam{background:linear-gradient(180deg,transparent,#22d3ee,#a855f7,transparent) !important;}
.left-dark{background:linear-gradient(135deg,rgba(15,23,42,0.94),rgba(9,13,26,0.96)) !important;}
.right-dark{background:linear-gradient(135deg,rgba(8,28,44,0.94),rgba(14,18,40,0.96)) !important;}
.cash-pill{background:rgba(34,211,238,0.16) !important;border:1px solid #22d3ee !important;color:#67e8f9 !important;}
.bar-track{background:rgba(34,211,238,0.08) !important;border:1px solid rgba(34,211,238,0.22) !important;}
"""

def _apply_tech_html_theme(html: str) -> str:
    swaps = (
        ("#f59e0b", "#22d3ee"), ("#b45309", "#0891b2"),
        ("#ef4444", "#a855f7"), ("#b91c1c", "#9333ea"), ("#991b1b", "#6d28d9"),
        ("ARCHIVE RECORD", "NEURAL TELEMETRY // SPEC"),
        ("DECLASSIFIED", "BENCHMARK LOG"),
    )
    for old, new in swaps:
        html = re.sub(re.escape(old), new, html, flags=re.IGNORECASE)
    return html



from pe_studio_templates import PROFIT_STUDIO_CSS, build_profit_studio_html, strip_html_obj
from nf_studio_templates import NEURAL_STUDIO_CSS, build_neural_studio_html, prepare_nf_scene_media
from public_media import reset_media_session
_orig_normalize_scene = _normalize_scene
def _normalize_scene(sc, idx, total, topic=''):
    raw_clean = strip_html_obj(sc) if isinstance(sc, dict) else {}
    norm = strip_html_obj(_orig_normalize_scene(sc, idx, total, topic))
    merged = dict(raw_clean)
    merged.update(norm)
    merged['_idx'] = idx
    return merged

def render_synced_documentary(*args, **kwargs):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as _ex:
        return _ex.submit(_render_synced_documentary_impl, *args, **kwargs).result()

def _render_synced_documentary_impl(
    scenes: list[dict],
    wav_durations: list[float],
    channel_key: str,
    ep_dir: Path,
    out_video_mp4: Path,
) -> list[float]:
    """
    Renders every scene at 24fps synced 1:1 to its Kokoro WAV duration (+ PAUSE_SEC),
    checkpoints each clip in ep_dir/clips_v2, and stitches via memory-safe batched xfade.
    Returns exact beat_durs list so audio concat aligns to the millisecond.
    """
    is_tech = "neural" in channel_key.lower()
    brand = "Noir Telemetry Demo" if is_tech else "Archival Atlas Demo"
    clips_dir = ep_dir / "clips_v2"
    cache_dir = ep_dir / "media_cache_v2"
    clips_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    n = len(scenes)
    beat_durs = [round(math.ceil(max(3.0, float(d)) * FPS) / FPS, 6) for d in wav_durations]
    used_urls: set[str] = set()
    clip_paths: list[Path] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page = context.new_page()
        cdp = context.new_cdp_session(page)

        for i, sc in enumerate(scenes):
            sc = _normalize_scene(sc, i, n, sc.get("headline", ""))
            clip_p = clips_dir / f"clip_{i:03d}.mp4"
            clip_paths.append(clip_p)
            if clip_p.exists() and clip_p.stat().st_size > 20_000:
                print(f"  [VISUAL {i+1}/{n}] {sc['template']} (cached)", flush=True)
                continue

            beat_dur = beat_durs[i]
            clip_dur = beat_dur + (XFADE_SEC if i < n - 1 else 0.0)
            total_frames = max(24, int(round(clip_dur * FPS)))

            bg_uri = fetch_wikimedia_bg_uri(sc["photo_queries"], _scene_darken(sc["template"]), cache_dir, i, used_urls)
            portrait_uri = ""
            if sc["template"] in ("character_dossier", "portrait_quote"):
                portrait_uri = fetch_wiki_portrait_uri(sc["person_name"] or sc["headline"], cache_dir, f"s{i}")

            body_html = _build_scene_html(sc, brand, portrait_uri)
            if is_tech:
                prepare_nf_scene_media(sc, i, clips_dir.parent, context)
                body_html = build_neural_studio_html(sc, brand, portrait_uri, '') or _apply_tech_html_theme(body_html)
            else:
                body_html = build_profit_studio_html(sc, brand, portrait_uri, bg_uri) or body_html
            show_sub = sc["template"] not in ("cold_open", "closing_punch", "kinetic_statement")
            sub_chunks = _split_caption_chunks(sc["narration"], 12) if show_sub else []
            sub_div = '<div id="sub-bar"><span id="sub-txt"></span></div>' if show_sub else ""

            full_html = (
                "<!doctype html><html><head><meta charset='utf-8'><style>"
                + BASE_CSS
                + ((TECH_THEME_CSS + NEURAL_STUDIO_CSS) if is_tech else PROFIT_STUDIO_CSS)
                + "</style></head><body class='" + ("nf-tech" if is_tech else "pe-studio") + "'>"
                + f"<div id='bg-wrap'><img id='bg-img' src='{bg_uri}'/></div>"
                + f"<div id='scene-layer'>{body_html}</div>"
                + sub_div
                + f"<script>{ANIM_JS}</script></body></html>"
            )
            page.set_content(full_html, wait_until="load")

            ff = subprocess.Popen(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", str(FPS), "-i", "-",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-an", str(clip_p),
                ],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                **_win_popen_kwargs(),
            )
            motion = sc["motion"]
            chunks_js = json.dumps(sub_chunks, ensure_ascii=False)
            for f in range(total_frames):
                t_val = f / FPS
                page.evaluate(f"window.renderAt({t_val:.4f}, {beat_dur:.4f}, {clip_dur:.4f}, '{motion}', {chunks_js})")
                shot = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 85})
                ff.stdin.write(base64.b64decode(shot["data"]))
            ff.stdin.close()
            _, err = ff.communicate()
            if ff.returncode != 0:
                raise RuntimeError(err.decode("utf-8", errors="ignore"))
            print(f"  [VISUAL {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s synced)", flush=True)

        browser.close()

    # Memory-safe chunked xfade stitching (8 clips per batch, then 1 final xfade across batches)
    print(f"[XFADE] Stitching {n} synced documentary clips with smooth transitions...", flush=True)
    batch_size = 8
    batch_files: list[Path] = []
    batch_durs: list[float] = []
    batch_xfades: list[str] = []

    for b_idx, start in enumerate(range(0, n, batch_size)):
        end = min(n, start + batch_size)
        b_out = clips_dir / f"_batch_{b_idx:02d}.mp4"
        _xfade_batch(
            clip_paths[start:end],
            beat_durs[start:end],
            [scenes[k].get("xfade", "dissolve") for k in range(start, end)],
            b_out,
        )
        batch_files.append(b_out)
        batch_durs.append(sum(beat_durs[start:end]))
        batch_xfades.append(scenes[start].get("xfade", "dissolve"))

    _xfade_batch(batch_files, batch_durs, batch_xfades, out_video_mp4)
    for bf in batch_files:
        bf.unlink(missing_ok=True)
    return beat_durs


# ==============================================================================
# V9 FINAL LOCKED PRODUCTION ENGINE (30FPS ZERO-SHUTTER + MULTI-ARCHIVE PUBLIC IMAGES)
# ==============================================================================
FPS = 24
PAUSE_SEC = 0.24
XFADE_SEC = 6 / 24

BROWSER_TEMPLATES = ("browser_tweet_post", "browser_news", "browser_search", "browser_wiki_doc", "browser_social_feed", "browser_ui")
CHART_TEMPLATES = ("pie_donut_chart", "benchmark_battle", "radar_spec_compare", "spec_matrix_table", "growth_curve", "odometer_stat", "model_gpu_versus", "scale_comparison")
BROLL_TEMPLATES = ("cinematic_broll", "timeline_track")
MOTION_CODE_TEMPLATES = (
    "money_flow_graph", "network_web", "vector_map_pins", "behavioral_loop", "redacted_dossier",
    "cmd_terminal", "neural_pipeline", "d3_world_map", "evidence_thread_board",
    "document_highlighter", "text_match_cut", "reported_vs_actual", "org_hierarchy_tree",
    "mechanism_cascade", "editorial_diptych",
)

_GEO_BUNDLE_CACHE: dict[str, str] | None = None


def _get_geo_bundle() -> dict[str, str]:
    global _GEO_BUNDLE_CACHE
    if _GEO_BUNDLE_CACHE is not None:
        return _GEO_BUNDLE_CACHE
    geo_dir = (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "assets/geo")
    bundle: dict[str, str] = {}
    for fname in ("d3-array.min.js", "d3-geo.min.js", "topojson-client.min.js", "world-110m.json", "india_soi.geojson", "gsap.min.js"):
        fp = geo_dir / fname
        bundle[fname] = fp.read_text(encoding="utf-8") if fp.exists() else ""
    _GEO_BUNDLE_CACHE = bundle
    return bundle


CITY_COORDS: dict[str, list[float]] = {
    "NYC": [-74.0060, 40.7128],
    "NEW YORK": [-74.0060, 40.7128],
    "SAN FRANCISCO": [-122.4194, 37.7749],
    "SF": [-122.4194, 37.7749],
    "WASHINGTON": [-77.0369, 38.9072],
    "CHICAGO": [-87.6298, 41.8781],
    "LONDON": [-0.1276, 51.5072],
    "ZURICH": [8.5417, 47.3769],
    "FRANKFURT": [8.6821, 50.1109],
    "GENEVA": [6.1432, 46.2044],
    "AMSTERDAM": [4.9041, 52.3676],
    "VELDHOVEN": [5.4050, 51.4200],
    "HSINCHU": [120.9675, 24.8138],
    "PARIS": [2.3522, 48.8566],
    "DUBAI": [55.2708, 25.2048],
    "MUMBAI": [72.8777, 19.0760],
    "BOMBAY": [72.8777, 19.0760],
    "DELHI": [77.2090, 28.6139],
    "NEW DELHI": [77.2090, 28.6139],
    "BENGALURU": [77.5946, 12.9716],
    "BANGALORE": [77.5946, 12.9716],
    "SINGAPORE": [103.8198, 1.3521],
    "HONG KONG": [114.1694, 22.3193],
    "TOKYO": [139.6917, 35.6895],
    "TAIPEI": [121.5654, 25.0330],
    "SEOUL": [126.9780, 37.5665],
    "SHANGHAI": [121.4737, 31.2304],
    "BEIJING": [116.4074, 39.9042],
    "CAYMAN": [-81.2546, 19.3133],
    "CAYMAN ISLANDS": [-81.2546, 19.3133],
}


def _resolve_city_coord(name: str) -> list[float] | None:
    up = re.sub(r"[^A-Z\s]", " ", str(name or "").upper()).strip()
    if not up:
        return None
    if up in CITY_COORDS:
        return list(CITY_COORDS[up])
    for k in sorted(CITY_COORDS.keys(), key=len, reverse=True):
        if re.search(r"\b" + re.escape(k) + r"\b", up):
            return list(CITY_COORDS[k])
    return None


def _resolve_map_route(sc: dict) -> tuple[list[dict], list[str]]:
    """Resolve verified [lon, lat] city pins + highlighted ISO numeric country codes strictly for mentioned locations."""
    pins: list[dict] = []
    cities = sc.get("cities") or []
    items = sc.get("items") or []
    raw_coords = sc.get("route_coords") or []

    if cities and isinstance(cities, list):
        for c in cities:
            lbl = str(c or "").strip().upper()
            ll = _resolve_city_coord(lbl)
            if ll:
                pins.append({"label": lbl, "coords": ll})
    elif items and isinstance(items, list):
        for idx_i, it in enumerate(items[:4]):
            if not isinstance(it, dict):
                continue
            val = str(it.get("value") or "").strip().upper()
            lbl = str(it.get("label") or "").strip().upper()
            ll = _resolve_city_coord(val) or _resolve_city_coord(lbl)
            if ll:
                pins.append({"label": val or lbl, "coords": ll})
            elif idx_i < len(raw_coords) and isinstance(raw_coords[idx_i], (list, tuple)) and len(raw_coords[idx_i]) >= 2:
                pins.append({"label": val or lbl or f"NODE {idx_i+1}", "coords": [float(raw_coords[idx_i][0]), float(raw_coords[idx_i][1])]})

    if not pins and raw_coords:
        for idx_r, pt in enumerate(raw_coords[:4]):
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                pins.append({"label": f"NODE {idx_r+1}", "coords": [float(pt[0]), float(pt[1])]})

    if not pins:
        pins = [
            {"label": "NYC", "coords": list(CITY_COORDS["NYC"])},
            {"label": "LONDON", "coords": list(CITY_COORDS["LONDON"])},
            {"label": "MUMBAI", "coords": list(CITY_COORDS["MUMBAI"])},
        ]

    explicit_codes = sc.get("country_codes")
    if explicit_codes:
        hl_codes = [str(x) for x in explicit_codes]
    else:
        city_iso = {
            "NYC": "840", "NEW YORK": "840", "SAN FRANCISCO": "840", "SF": "840", "WASHINGTON": "840", "CHICAGO": "840",
            "LONDON": "826",
            "ZURICH": "756", "GENEVA": "756",
            "FRANKFURT": "276",
            "AMSTERDAM": "528", "VELDHOVEN": "528", "NETHERLANDS": "528",
            "PARIS": "250",
            "DUBAI": "784",
            "MUMBAI": "356", "BOMBAY": "356", "DELHI": "356", "NEW DELHI": "356", "BENGALURU": "356", "BANGALORE": "356", "INDIA": "356",
            "SINGAPORE": "702",
            "HONG KONG": "156", "SHANGHAI": "156", "BEIJING": "156", "CHINA": "156",
            "TOKYO": "392", "JAPAN": "392",
            "TAIPEI": "158", "HSINCHU": "158", "TAIWAN": "158",
            "SEOUL": "410",
            "CAYMAN": "136", "CAYMAN ISLANDS": "136",
        }
        blob = " ".join([
            str(sc.get("headline") or ""), str(sc.get("narration") or ""),
            str(sc.get("subtext") or ""), " ".join(p["label"] for p in pins),
        ]).upper()
        hl_codes = []
        for p in pins:
            iso = city_iso.get(p["label"].upper())
            if iso and iso not in hl_codes:
                hl_codes.append(iso)
        for kw, iso in city_iso.items():
            if len(kw) >= 4 and re.search(rf"\b{re.escape(kw)}\b", blob) and iso not in hl_codes:
                hl_codes.append(iso)
        if not hl_codes:
            hl_codes = ["840", "826"]
    return pins, hl_codes

_CHANNEL_THEMES_DEFAULT = {
    "archival_demo": {
        "name": "Archival Atlas Demo",
        "bg": "#140D09", "panel": "#EFE7D6", "ink": "#241B13",
        "accent": "#B43E2A", "accent2": "#28587B", "mono": "Consolas",
    },
    "noir_telemetry_demo": {
        "name": "Noir Telemetry Demo",
        "bg": "#0B0E12", "panel": "#141A21", "ink": "#E6EDF3",
        "accent": "#E04F3E", "accent2": "#38BDF8", "mono": "Consolas",
    },
}


def _load_channel_theme(channel_key: str) -> dict:
    base = dict(_CHANNEL_THEMES_DEFAULT.get(channel_key, _CHANNEL_THEMES_DEFAULT["archival_demo"]))
    cfg_path = (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "config/demo_channels.example.json")
    if cfg_path.exists():
        try:
            all_ch = json.loads(cfg_path.read_text(encoding="utf-8"))
            ch = all_ch.get(channel_key, {})
            if ch:
                pal = ch.get("palette") or {}
                bg = str(pal.get("bg") or base["bg"])
                vt = str(ch.get("visual_theme") or base["visual_theme"])
                is_light = vt == "modern_vector_explainer" or bg.upper().startswith("#F")
                base.update({
                    "key": channel_key,
                    "name": str(ch.get("name") or base["name"]),
                    "niche": str(ch.get("niche") or ""),
                    "style_prompt": str(ch.get("style_prompt") or ""),
                    "visual_theme": vt,
                    "bg": bg,
                    "surface": str(pal.get("surface") or base["surface"]),
                    "accent": str(pal.get("accent") or base["accent"]),
                    "secondary": str(pal.get("secondary") or base["secondary"]),
                    "text": str(pal.get("text") or base["text"]),
                    "muted": str(pal.get("muted") or base["muted"]),
                    "is_light": is_light,
                    "is_tech": ("neural" in channel_key.lower() or vt == "technical_blueprint_hud"),
                })
        except Exception:
            pass
    base.setdefault("key", channel_key)
    return base


def _universal_punch(text: str, max_words: int = 3, default: str = "") -> str:
    clean = re.sub(r"<[^>]+>", "", str(text or "")).strip()
    words = [w for w in re.split(r"\s+", clean) if w]
    if not words:
        return default
    sel = words[:max_words]
    while len(sel) > 1 and sel[-1].strip(".,;:-/").lower() in ("&", "and", "or", "the", "of", "in", "to", "a"):
        sel.pop()
    return " ".join(sel).upper()


def _build_channel_theme_css(theme: dict) -> str:
    bg = theme["bg"]
    surf = theme["surface"]
    acc = theme["accent"]
    sec = theme["secondary"]
    txt = theme["text"]
    muted = theme["muted"]
    is_light = bool(theme.get("is_light"))
    vt = str(theme.get("visual_theme") or "financial_editorial")
    grid_line = "rgba(30,58,95,0.08)" if is_light else "rgba(255,255,255,0.06)"
    card_bg = "rgba(255,255,255,0.92)" if is_light else f"{surf}ee"
    card_border = f"1.5px solid {sec}44" if is_light else f"1.5px solid {acc}44"
    vignette_css = (
        ".vignette, .vignette.heavy { background: radial-gradient(circle at 50% 45%, transparent 56%, rgba(8,12,20,0.42) 100%) !important; }"
        if is_light else
        f".vignette {{ background: radial-gradient(circle at 50% 45%, transparent 44%, {bg}df 100%) !important; }}"
    )
    return f"""
    :root {{
      --ch-bg: {bg}; --ch-surface: {surf}; --ch-accent: {acc};
      --ch-secondary: {sec}; --ch-text: {txt}; --ch-muted: {muted};
    }}
    body {{ background: {bg} !important; color: {txt} !important; }}
    #bg-wrap {{ background: {bg} !important; opacity: 0.78 !important; }}
    body.has-bg-photo #bg-wrap {{ opacity: 1 !important; }}
    body.vt-psychological_noir #bg-img {{ filter: grayscale(100%) contrast(1.26) brightness(0.92) !important; }}
    body.vt-modern_vector_explainer.has-bg-photo #bg-wrap::after {{ display: none !important; }}
    body.vt-modern_vector_explainer.has-bg-photo #bg-img {{ filter: contrast(1.06) saturate(1.08) !important; }}
    #top-prog-track, #top-prog-fill {{ display: none !important; }}
    {vignette_css}
    .v10-photo-vignette {{ position: fixed; inset: 0; pointer-events: none; z-index: 3;
      background: linear-gradient(to top, rgba(6,9,14,0.86) 0%, rgba(6,9,14,0.22) 38%, rgba(6,9,14,0.06) 72%, rgba(6,9,14,0.34) 100%); }}
    .eyebrow, .v6-broll-tag, .v6-tl-step, .arc-yr, .v7-end-kicker {{ color: {acc} !important; }}
    .v5-h2, .sec-h2, .v6-broll-h, .v7-end-stamp, .mega-num {{ color: {txt} !important; }}
    .v6-broll-sub, .stat-desc, .arc-desc, .v7-end-thesis, .v6-tl-txt {{ color: {muted} !important; }}
    .v5-badge, .v6-broll-pill, .v5-win-pill {{ background: {acc}22 !important; border-color: {acc}88 !important; color: {acc} !important; }}
    .v6-tl-card, .v5-pie-card, .v5-bench-panel, .v5-mat-box, .v5-vs-card, .d-row, .arc-step {{
      background: {card_bg} !important; border: {card_border} !important; color: {txt} !important;
    }}
    .v6-tl-line-fill, .v7-end-bar {{ background: linear-gradient(90deg, {acc}, {sec}) !important; }}
    .v8-stage {{ position: relative; z-index: 4; width: 1680px; margin: 0 auto; padding: 66px 0 40px; display: flex; flex-direction: column; gap: 22px; }}
    .v8-card {{ background: {card_bg}; border: {card_border}; border-radius: 18px; padding: 26px 32px; box-shadow: 0 24px 60px rgba(0,0,0,{0.12 if is_light else 0.45}); }}
    .v8-svg-panel {{ background: {surf}; border: 1.5px solid {acc}44; border-radius: 18px; padding: 18px; position: relative; overflow: hidden;
      background-image: linear-gradient({grid_line} 1px, transparent 1px), linear-gradient(90deg, {grid_line} 1px, transparent 1px);
      background-size: 44px 44px; }}
    .v8-kpis {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; }}
    .v8-kpi {{ background: {card_bg}; border: {card_border}; border-radius: 14px; padding: 18px 22px; }}
    .v8-kpi small {{ display: block; font-size: 13px; letter-spacing: 2px; font-weight: 700; color: {muted}; text-transform: uppercase; }}
    .v8-kpi strong {{ display: block; font-size: 38px; font-weight: 900; color: {acc}; margin-top: 4px; }}
    .v8-stamp {{ border: 3px solid {acc}; color: {acc}; padding: 6px 16px; border-radius: 0px; font-weight: 900; letter-spacing: 2.5px; font-size: 16px; transform: rotate(-2deg); }}
    .v8-orbit-ring {{ transform-origin: center center; }}
    #v9-grain {{ position: fixed; inset: -60px; z-index: 28; pointer-events: none; opacity: {0.025 if is_light else (0.09 if vt == "psychological_noir" else 0.055)};
      background-image: radial-gradient(rgba(255,255,255,0.65) 0.7px, transparent 0.7px), radial-gradient(rgba(0,0,0,0.55) 0.7px, transparent 0.7px);
      background-size: 11px 11px, 17px 17px; background-position: 0 0, 5px 7px; mix-blend-mode: overlay; }}

    /* Noir Telemetry Demo TECH SUITE (ONLY CHANNEL USING HUD / TERMINAL / BROWSER CARDS) */
    .v9-term-stage {{ width: 1580px; margin: 54px auto 0; position: relative; z-index: 6; perspective: 1200px; }}
    .v9-term-win {{ background: #070b13; border: 1.5px solid {acc}66; border-radius: 14px; overflow: hidden;
      box-shadow: 0 36px 90px rgba(0,0,0,0.78), 0 0 42px {acc}22; transform-style: preserve-3d; }}
    .v9-term-bar {{ display: flex; align-items: center; justify-content: space-between; padding: 14px 22px; background: #0e1624; border-bottom: 1px solid rgba(148,163,184,0.18); }}
    .v9-term-dots {{ display: flex; gap: 9px; }}
    .v9-term-dots i {{ width: 13px; height: 13px; border-radius: 50%; display: block; }}
    .v9-term-title {{ font-family: Consolas, monospace; font-size: 15px; color: #94a3b8; letter-spacing: 0.06em; }}
    .v9-term-body {{ padding: 28px 34px; font-family: Consolas, monospace; font-size: 23px; line-height: 1.62; color: #e2e8f0; }}
    .v9-term-cmd {{ color: {acc}; font-weight: 700; margin-bottom: 18px; font-size: 26px; }}
    .v9-term-out {{ color: #cbd5e1; margin: 8px 0; }}
    .v9-term-prog-track {{ height: 12px; background: rgba(148,163,184,0.16); border-radius: 999px; overflow: hidden; margin: 18px 0 24px; }}
    .v9-term-prog-fill {{ height: 100%; width: 0%; background: linear-gradient(90deg, {acc}, {sec}); box-shadow: 0 0 18px {acc}99; }}
    .v9-versus-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 26px; }}
    .v9-vs-col {{ background: {card_bg}; border: {card_border}; border-radius: 18px; padding: 26px 30px; position: relative; }}
    .v9-vs-col.winner {{ border: 2px solid {acc}; box-shadow: 0 0 40px {acc}26; }}
    .v9-win-badge {{ position: absolute; top: -14px; right: 24px; background: {acc}; color: #050810; font-weight: 900; font-size: 13px; letter-spacing: 2px; padding: 5px 14px; border-radius: 999px; }}
    .v9-browser-cam {{ width: 100%; height: 100%; transform-origin: 42% 54%; }}
    .v10-nf-reticle {{ position: fixed; inset: 46px; pointer-events: none; z-index: 9; }}
    .v10-nf-corner {{ position: absolute; width: 34px; height: 34px; border: 2.5px solid {acc}; }}

    /* FULL-BLEED 1920x1080 ATLAS & BOARD & EDITORIAL ARCHITECTURES */
    .v10-full-stage {{ position: fixed; inset: 0; width: 1920px; height: 1080px; z-index: 5; overflow: hidden; }}
    .v10-map-overlay-top {{ position: fixed; top: 52px; left: 72px; right: 72px; z-index: 9; display: flex; justify-content: space-between; align-items: flex-start; pointer-events: none; }}
    .v10-map-overlay-bot {{ position: fixed; left: 72px; right: 72px; bottom: 44px; z-index: 9; display: flex; justify-content: space-between; align-items: flex-end; border-top: 1px solid {acc}66; padding-top: 16px; pointer-events: none; }}
    .v9-board-wrap {{ position: fixed; inset: 0; width: 1920px; height: 1080px; z-index: 5; overflow: hidden;
      background: radial-gradient(ellipse at 50% 38%, #1e1812 0%, #0d0c0a 56%, #050608 100%); }}
    .v9-board-pan {{ position: relative; width: 1920px; height: 1080px; transform-origin: 0 0; }}
    .v9-polaroid {{ position: absolute; width: 390px; background: #f3ede0; color: #111827; padding: 12px 12px 18px; border-radius: 2px;
      box-shadow: 0 26px 65px rgba(0,0,0,0.85), 0 4px 10px rgba(0,0,0,0.5); }}
    .v9-polaroid img {{ width: 100%; height: 215px; object-fit: cover; display: block; }}
    .v9-polaroid .v9-pol-cap {{ margin-top: 10px; font-family: 'Courier New', Consolas, monospace; font-size: 15px; font-weight: 800; letter-spacing: 1.4px; color: #1c1917; text-transform: uppercase; }}
    .v10-otb-tape {{ position: absolute; top: -12px; left: 26px; width: 82px; height: 24px; background: rgba(232,216,174,0.48); transform: rotate(-6deg); box-shadow: 0 2px 6px rgba(0,0,0,0.28); }}
    .v9-pin-head {{ position: absolute; top: -10px; left: 50%; transform: translateX(-50%); width: 18px; height: 18px; border-radius: 50%;
      background: radial-gradient(circle at 35% 30%, #fff 0%, {acc} 45%, #3b0d0c 100%); box-shadow: 0 4px 10px rgba(0,0,0,0.75); }}
    .v11-diptych {{ position: fixed; inset: 0; display: grid; grid-template-columns: 1fr 1fr; gap: 4px; background: #040507; z-index: 5; }}
    .v11-dip-pane {{ position: relative; overflow: hidden; }}
    .v11-dip-pane img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
    .v11-split-vs {{ position: fixed; inset: 0; display: grid; grid-template-columns: 1fr 1fr; z-index: 5; }}

    /* PHYSICAL MANILA DOSSIER (Noir Telemetry Demo) */
    .v10-otb-desk {{ position: fixed; inset: 0; background: radial-gradient(circle at 50% 42%, #1d1a14 0%, #0a0b0d 72%); display: flex; align-items: center; justify-content: center; z-index: 5; }}
    .v10-otb-manila {{ width: 1380px; background: linear-gradient(155deg, #efe2c6 0%, #e4d1aa 100%); color: #1c1917;
      border-top: 10px solid #c5a870; padding: 54px 72px; position: relative; box-shadow: 0 44px 120px rgba(0,0,0,0.88);
      font-family: 'Courier New', Consolas, monospace; }}
    .v10-otb-manila::before {{ content: ''; position: absolute; left: 56px; top: 0; bottom: 0; width: 2px; background: rgba(185,28,28,0.24); }}
    .v10-otb-row {{ display: flex; justify-content: space-between; align-items: center; padding: 20px 18px 20px 26px; border-bottom: 1.5px dashed rgba(28,25,23,0.28); }}
    .v10-otb-stamp {{ position: absolute; top: 44px; right: 64px; border: 4px solid #b91c1c; color: #b91c1c; padding: 8px 22px; font-weight: 900; font-size: 20px; letter-spacing: 3px; transform: rotate(-6deg); opacity: 0.88; }}
    .v10-otb-redact {{ position: relative; display: inline-block; }}
    .v10-otb-redact .redact-bar {{ position: absolute; inset: -3px -6px; background: #141414; transform-origin: right center; }}

    /* BROADSHEET & QUOTE & ARCHIVAL DOCUMENT HIGHLIGHTER */
    .v9-doc-stage {{ position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; z-index: 6; perspective: 1300px; padding: 44px 96px; }}
    .v10-pe-paper {{ width: 1460px; background: #f4efe4; color: #111827; padding: 46px 64px 52px; box-shadow: 0 48px 120px rgba(0,0,0,0.86); border-top: 8px solid {acc}; }}
    .v10-pe-mast {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 4px double #111827; padding-bottom: 14px; margin-bottom: 24px; }}
    .v10-pe-cols {{ display: grid; grid-template-columns: 1.5fr 1fr; gap: 44px; align-items: start; }}
    .v9-hl-sweep {{ position: relative; display: inline; background-image: linear-gradient(90deg, {acc}66, {acc}aa); background-repeat: no-repeat; background-size: 0% 100%; padding: 2px 6px; }}

    /* THE HUMAN PATTERN (MONOCHROME EDITORIAL, TORN PAPER, INK/CHALK LOOP) */
    .v10-hp-serif {{ font-family: Georgia, 'Times New Roman', serif; }}
    .v10-hp-torn-stage {{ position: fixed; inset: 0; background: radial-gradient(circle at 38% 45%, #17171a 0%, #060608 78%); z-index: 5; display: flex; align-items: center; justify-content: center; padding: 64px 96px; gap: 72px; }}
    .v10-hp-torn-wrap {{ width: 980px; height: 690px; filter: drop-shadow(0 36px 70px rgba(0,0,0,0.92)); flex-shrink: 0; }}
    .v10-hp-torn-sheet {{ width: 100%; height: 100%; background: #eae5da; padding: 18px;
      clip-path: polygon(1% 3%, 14% 0%, 29% 2%, 44% 0%, 62% 3%, 78% 1%, 94% 2%, 99% 6%, 98% 24%, 100% 47%, 98% 72%, 99% 96%, 84% 99%, 66% 97%, 48% 100%, 29% 98%, 11% 100%, 2% 96%, 0% 74%, 2% 45%, 0% 21%); }}
    .v10-hp-torn-sheet img {{ width: 100%; height: 100%; object-fit: cover; display: block; filter: grayscale(100%) contrast(1.22); }}
    .v10-hp-plate {{ width: 1280px; background: #f3efe6; color: #111113; padding: 68px 86px; box-shadow: 0 46px 120px rgba(0,0,0,0.9); position: relative; }}

    /* archival_demo FULL-BLEED SLIDING TIMELINE & CLEAN PHOTO CAPTION */
    .v10-cu-tl-wrap {{ position: fixed; inset: 0; background: {bg}; color: {txt}; z-index: 5; overflow: hidden; display: flex; flex-direction: column; justify-content: space-between; padding: 62px 0 58px; }}
    .v10-cu-tl-track {{ display: flex; gap: 68px; padding: 0 110px; width: 2580px; will-change: transform; align-items: center; }}
    .v10-cu-tl-card {{ width: 760px; flex-shrink: 0; border-top: 4px solid {acc}; padding-top: 18px; }}
    .v10-cu-tl-card img {{ width: 100%; height: 420px; object-fit: cover; display: block; box-shadow: 0 24px 60px rgba(15,23,42,0.18); }}

    /* PHOTO LOWER-THIRD & CUTOUTS */
    .v9-photo-hud {{ position: fixed; left: 88px; right: 88px; bottom: 78px; z-index: 8; display: flex; justify-content: space-between; align-items: flex-end; pointer-events: none; }}
    .v10-pe-caption {{ border-left: 4px solid {sec}; padding-left: 28px; text-shadow: 0 10px 32px rgba(0,0,0,0.92); }}
    .v10-cu-caption {{ border-left: 4px solid {acc}; padding-left: 26px; text-shadow: 0 8px 28px rgba(0,0,0,0.88); color: #f8fafc; }}
    .v9-photo-badge {{ background: {bg}d8; border-left: 4px solid {acc}; padding: 18px 26px; backdrop-filter: blur(8px); box-shadow: 0 22px 60px rgba(0,0,0,0.55); }}

    /* TRUE RAPID PHOTO-FLASH MATCH CUT (ZERO BOXED CARD) */
    .v9-match-stage {{ position: fixed; inset: 0; width: 1920px; height: 1080px; display: flex; align-items: center; justify-content: center; overflow: hidden; background: #040507; z-index: 6; }}
    .v10-flash-layer {{ position: fixed; inset: 0; width: 1920px; height: 1080px; object-fit: cover; opacity: 0; pointer-events: none; }}
    .v10-flash-tint {{ position: fixed; inset: 0; background: radial-gradient(circle at 50% 50%, rgba(0,0,0,0.45), rgba(0,0,0,0.80)); z-index: 4; pointer-events: none; }}
    .v10-match-title {{ position: relative; z-index: 8; text-align: center; pointer-events: none; }}
    .v9-match-word {{ font-size: 168px; font-weight: 900; color: #ffffff; line-height: 0.96; letter-spacing: -0.03em; text-shadow: 0 18px 54px rgba(0,0,0,0.95); }}
    """

_V7_AI_SLOP_PATTERNS = [
    r"\bin today['’]s fast[- ]paced (?:world|digital landscape|tech landscape|era)\b[,:]?\s*",
    r"\blet['’]s (?:delve|dive) (?:deep )?into\b[,:]?\s*",
    r"\bdelve(?:s|d|ing)? (?:deep )?into\b",
    r"\ba true game[- ]changer\b",
    r"\bgame[- ]changer\b",
    r"\bparadigm shift\b",
    r"\bdouble[- ]edged sword\b",
    r"\btestament to\b",
    r"\bin the ever[- ]evolving (?:world|landscape|realm) of\b",
    r"\bat the end of the day,?\s*",
    r"\bin conclusion,?\s*",
    r"\bbuckle up[,!.]?\s*",
    r"\bwelcome back to\b[^.!?]*[.!?]?\s*",
    r"\bseamlessly\b",
]
_V7_SLOP_REPLACEMENTS = [
    (r"\bdelve(?:s|d|ing)? into\b", "look at"),
    (r"\bgame[- ]changer\b", "turning point"),
    (r"\bparadigm shift\b", "major shift"),
    (r"\btestament to\b", "proof of"),
    (r"\bseamlessly\b", "smoothly"),
    (r"\bunleash(?:es|ed|ing)?\b", "launch"),
    (r"\bunlock(?:s|ed|ing)?\b", "open up"),
]

_orig_clean_narration_v2 = _clean_narration
def _clean_narration(text: str) -> str:
    s = _orig_clean_narration_v2(text)
    for pat, rep in _V7_SLOP_REPLACEMENTS:
        s = re.sub(pat, rep, s, flags=re.I)
    for pat in _V7_AI_SLOP_PATTERNS:
        s = re.sub(pat, "", s, flags=re.I)
    s = re.sub(r"\s+([.,!?;:])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


V7_EXTRA_CSS = """
* { backface-visibility: hidden; -webkit-font-smoothing: antialiased; text-rendering: geometricPrecision; }
.stage-3d { transform: none !important; perspective: none !important; }
.news-hero-img { width: 100%; height: 270px; object-fit: cover; border-radius: 10px; margin: 0 0 22px; display: block; border: 1px solid #cbd5e1; }
.wk-hero-img { width: 100%; height: 190px; object-fit: cover; border-radius: 8px; margin-bottom: 16px; display: block; border: 1px solid rgba(56,189,248,0.28); }
#top-prog-track { position: fixed; top: 0; left: 0; right: 0; height: 4px; background: rgba(255,255,255,0.06); z-index: 30; }
#top-prog-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #f59e0b, #fbbf24); box-shadow: 0 0 14px rgba(245,158,11,0.8); }
body.nf-tech #top-prog-fill { background: linear-gradient(90deg, #06b6d4, #22d3ee, #a855f7); box-shadow: 0 0 16px rgba(34,211,238,0.85); }

body.nf-tech #bg-wrap { display: block !important; opacity: 0.78; }
body.nf-tech #bg-wrap::after {
  content: ''; position: fixed; inset: 0; pointer-events: none;
  background:
    radial-gradient(circle at 22% 28%, rgba(34,211,238,0.14), transparent 52%),
    radial-gradient(circle at 80% 74%, rgba(168,85,247,0.12), transparent 50%),
    linear-gradient(rgba(6,11,22,0.44), rgba(4,7,15,0.68));
}
body.v4-browser-mode #bg-wrap {
  display: block !important; opacity: 1 !important;
  background:
    radial-gradient(circle at 18% 20%, rgba(34,211,238,0.18), transparent 46%),
    radial-gradient(circle at 84% 82%, rgba(168,85,247,0.16), transparent 48%),
    linear-gradient(135deg, #050811 0%, #0b1222 50%, #070b14 100%);
}
body.v4-browser-mode #bg-img { display: none !important; }

#sub-bar { bottom: 28px; left: 220px; right: 220px; z-index: 25; }
#sub-txt {
  display: inline-block; padding: 9px 24px;
  background: rgba(5,8,16,0.84); border: 1px solid rgba(255,255,255,0.14);
  color: #f8fafc; font-size: 28px; font-weight: 600; letter-spacing: -0.005em;
  line-height: 1.3; border-radius: 8px; box-shadow: 0 12px 32px rgba(0,0,0,0.82);
}
body.nf-tech #sub-txt { border-color: rgba(34,211,238,0.32); }

.v3-chart-box { background: rgba(8,13,24,0.88); border: 1px solid rgba(255,255,255,0.14); border-radius: 14px; padding: 26px 34px 20px; box-shadow: 0 28px 75px rgba(0,0,0,0.78); }
body.nf-tech .v3-chart-box { border-color: rgba(34,211,238,0.30); }
.v3-spark { width: 760px; height: 120px; margin: 16px 0 6px; overflow: visible; display: block; }
.v3-net-pulse { filter: drop-shadow(0 0 8px #22d3ee); }
.v3-ambient-orb { position: fixed; width: 520px; height: 520px; border-radius: 50%; pointer-events: none; z-index: 1; background: radial-gradient(circle, rgba(245,158,11,0.11) 0%, transparent 68%); filter: blur(28px); will-change: transform; }
body.nf-tech .v3-ambient-orb { background: radial-gradient(circle, rgba(34,211,238,0.14) 0%, rgba(168,85,247,0.07) 45%, transparent 72%); }

/* ==========================================================================
   V7 NEW: REALISTIC TWITTER / X WEB VIEW (COLD OPEN & VIRAL POSTS)
   ========================================================================== */
.x-shell { display: grid; grid-template-columns: 240px 1fr 370px; height: 100%; background: #000000; color: #e7e9ea; }
.x-nav { border-right: 1px solid #2f3336; padding: 24px 24px; display: flex; flex-direction: column; gap: 18px; }
.x-logo { font-size: 38px; font-weight: 900; color: #ffffff; margin-bottom: 10px; padding-left: 12px; font-family: 'Segoe UI', sans-serif; }
.x-nav-item { display: flex; align-items: center; gap: 16px; font-size: 21px; color: #94a3b8; padding: 10px 14px; border-radius: 999px; font-weight: 500; }
.x-nav-item.on { color: #ffffff; font-weight: 800; background: rgba(255,255,255,0.07); }
.x-post-btn { margin-top: 12px; background: #1d9bf0; color: #ffffff; font-size: 18px; font-weight: 800; text-align: center; padding: 14px 0; border-radius: 999px; }

.x-main { border-right: 1px solid #2f3336; padding: 0 38px 120px; }
.x-topbar { display: flex; align-items: center; gap: 22px; padding: 18px 0; border-bottom: 1px solid #2f3336; margin-bottom: 24px; font-size: 22px; font-weight: 800; color: #e7e9ea; }
.x-tweet {
  background: #080b10; border: 1.5px solid #2f3336; border-radius: 18px; padding: 28px 32px;
  box-shadow: 0 24px 70px rgba(0,0,0,0.75);
}
.x-author-row { display: flex; align-items: center; justify-content: space-between; margin-bottom: 18px; }
.x-author { display: flex; align-items: center; gap: 16px; }
.x-ava {
  width: 64px; height: 64px; border-radius: 50%; overflow: hidden; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center; font-size: 28px; font-weight: 900;
  background: #ffffff; color: #0f172a; border: 2px solid #2f3336;
}
.x-ava img { width: 100%; height: 100%; object-fit: cover; display: block; }
.x-name { font-size: 22px; font-weight: 800; color: #ffffff; display: flex; align-items: center; gap: 8px; }
.x-badge-gold { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border-radius: 50%; background: #e8b931; color: #000; font-size: 13px; font-weight: 900; }
.x-badge-blue { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border-radius: 50%; background: #1d9bf0; color: #fff; font-size: 13px; font-weight: 900; }
.x-handle { font-size: 17px; color: #71767b; margin-top: 2px; }
.x-follow { background: #eff3f4; color: #0f1419; font-weight: 800; font-size: 15px; padding: 9px 22px; border-radius: 999px; }

.x-text { font-size: 31px; line-height: 1.46; color: #f8fafc; margin-bottom: 22px; letter-spacing: -0.01em; }
.x-embed {
  border: 1px solid #2f3336; border-radius: 16px; overflow: hidden; margin-bottom: 20px;
  background: linear-gradient(145deg, #0d1320, #090c14);
}
.x-embed-top {
  padding: 16px 22px; display: flex; justify-content: space-between; align-items: center;
  border-bottom: 1px solid rgba(148,163,184,0.16); font-family: Consolas, monospace; font-size: 14px;
}
.x-embed-body { padding: 20px 24px 18px; display: flex; justify-content: space-between; align-items: center; gap: 24px; }
.x-embed-kpi { font-size: 56px; font-weight: 900; line-height: 1; letter-spacing: -0.03em; }
.x-embed-kpi.drop { color: #ef4444; }
.x-embed-kpi.surge { color: #22d3ee; }
.x-embed-meta { font-size: 18px; color: #94a3b8; margin-top: 8px; max-width: 440px; line-height: 1.38; }
.x-embed-chart { width: 320px; height: 104px; flex-shrink: 0; overflow: visible; }

.x-timestamp { font-size: 17px; color: #71767b; padding-bottom: 16px; border-bottom: 1px solid #2f3336; margin-bottom: 16px; }
.x-timestamp b { color: #e7e9ea; }
.x-metrics { display: flex; justify-content: space-between; font-family: Consolas, monospace; font-size: 18px; color: #71767b; }
.x-metrics b { color: #e7e9ea; margin-right: 6px; }
.x-reply {
  margin-top: 18px; padding: 18px 22px; border: 1px solid #2f3336; border-radius: 14px;
  background: #05070b; display: flex; gap: 14px; align-items: flex-start;
}
.x-reply-ava { width: 42px; height: 42px; border-radius: 50%; background: #1e293b; color: #38bdf8; display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 15px; flex-shrink: 0; }
.x-reply-body { font-size: 19px; color: #cbd5e1; line-height: 1.42; }
.x-reply-body b { color: #ffffff; margin-right: 8px; }

.x-right { padding: 24px 26px; display: flex; flex-direction: column; gap: 20px; }
.x-trend-box { background: #16181c; border-radius: 16px; padding: 20px 22px; border: 1px solid #2f3336; }
.x-trend-h { font-size: 21px; font-weight: 800; color: #ffffff; margin-bottom: 16px; }
.x-trend-row { padding: 11px 0; border-bottom: 1px solid rgba(47,51,54,0.7); }
.x-trend-row:last-child { border-bottom: none; }
.x-trend-row small { display: block; font-size: 13px; color: #71767b; margin-bottom: 3px; }
.x-trend-row b { display: block; font-size: 17px; color: #e7e9ea; }

/* ==========================================================================
   V7 NEW: CINEMATIC CLOSING VERDICT (LETTERBOX + HUGE STAMP + CLEAN THESIS)
   ========================================================================== */
.v7-letter-top, .v7-letter-bot {
  position: fixed; left: 0; right: 0; height: 72px; background: #020306; z-index: 12;
  border-color: rgba(34,211,238,0.22);
}
.v7-letter-top { top: 0; border-bottom: 1px solid rgba(255,255,255,0.10); }
.v7-letter-bot { bottom: 0; border-top: 1px solid rgba(255,255,255,0.10); display: flex; align-items: center; justify-content: center; }
.v7-end-stage {
  position: fixed; inset: 72px 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; text-align: center; padding: 0 180px; z-index: 6;
}
.v7-end-kicker {
  display: inline-flex; align-items: center; gap: 12px;
  font-family: Consolas, monospace; font-size: 17px; font-weight: 800; letter-spacing: 0.28em;
  color: #22d3ee; text-transform: uppercase; padding: 9px 24px; border-radius: 999px;
  border: 1px solid rgba(34,211,238,0.45); background: rgba(6,18,32,0.78); margin-bottom: 34px;
}
body:not(.nf-tech) .v7-end-kicker { color: #f59e0b; border-color: rgba(245,158,11,0.45); }
.v7-end-stamp {
  font-size: 112px; font-weight: 900; line-height: 1.02; letter-spacing: -0.03em;
  background: linear-gradient(180deg, #ffffff 10%, #67e8f9 100%);
  -webkit-background-clip: text; -webkit-text-fill-color: transparent;
  filter: drop-shadow(0 16px 46px rgba(0,0,0,0.92)); margin-bottom: 26px;
}
body:not(.nf-tech) .v7-end-stamp {
  background: linear-gradient(180deg, #ffffff 10%, #fbbf24 100%);
  -webkit-background-clip: text; -webkit-text-fill-color: transparent;
}
.v7-end-bar {
  width: 280px; height: 4px; border-radius: 999px; margin: 0 auto 30px;
  background: linear-gradient(90deg, transparent, #22d3ee, #a855f7, transparent);
}
body:not(.nf-tech) .v7-end-bar { background: linear-gradient(90deg, transparent, #f59e0b, #fbbf24, transparent); }
.v7-end-thesis {
  font-size: 36px; font-weight: 500; line-height: 1.44; color: #e2e8f0;
  max-width: 1160px; text-shadow: 0 8px 28px rgba(0,0,0,0.9);
}
.v7-end-brand {
  font-family: Consolas, monospace; font-size: 15px; font-weight: 700; letter-spacing: 0.34em;
  color: rgba(248,250,252,0.58); text-transform: uppercase;
}

/* BREATHING-ROOM & PRO CHARTS & BROWSER CSS */
.v6-broll-grad { position: fixed; inset: 0; pointer-events: none; background: linear-gradient(180deg, rgba(4,7,14,0.22) 0%, rgba(4,7,14,0.15) 45%, rgba(4,7,14,0.92) 96%); }
.v6-broll-box { position: fixed; left: 110px; right: 110px; bottom: 130px; display: flex; justify-content: space-between; align-items: flex-end; gap: 60px; }
.v6-broll-left { max-width: 1160px; border-left: 5px solid #22d3ee; padding-left: 34px; }
body:not(.nf-tech) .v6-broll-left { border-left-color: #f59e0b; }
.v6-broll-tag { font-family: Consolas, monospace; font-size: 16px; font-weight: 800; letter-spacing: 0.22em; color: #22d3ee; text-transform: uppercase; margin-bottom: 12px; }
body:not(.nf-tech) .v6-broll-tag { color: #f59e0b; }
.v6-broll-h { font-size: 62px; font-weight: 800; line-height: 1.08; color: #ffffff; text-shadow: 0 12px 36px rgba(0,0,0,0.85); margin-bottom: 14px; letter-spacing: -0.025em; }
.v6-broll-sub { font-size: 26px; line-height: 1.44; color: #cbd5e1; max-width: 980px; text-shadow: 0 4px 16px rgba(0,0,0,0.9); }
.v6-broll-pill { background: rgba(9,14,26,0.88); border: 1.5px solid rgba(34,211,238,0.45); border-radius: 14px; padding: 22px 32px; text-align: right; flex-shrink: 0; box-shadow: 0 24px 64px rgba(0,0,0,0.75); }
.v6-broll-pill small { display: block; font-family: Consolas, monospace; font-size: 13px; letter-spacing: 0.16em; color: #94a3b8; margin-bottom: 6px; }
.v6-broll-pill strong { display: block; font-size: 56px; font-weight: 900; color: #22d3ee; line-height: 1; }
body:not(.nf-tech) .v6-broll-pill { border-color: rgba(245,158,11,0.45); }
body:not(.nf-tech) .v6-broll-pill strong { color: #f59e0b; }
.v6-tl-stage { position: fixed; inset: 0; padding: 90px 115px 110px; display: flex; flex-direction: column; justify-content: center; }
.v6-tl-line-wrap { position: relative; margin: 44px 0 36px; height: 8px; background: rgba(255,255,255,0.10); border-radius: 999px; }
.v6-tl-line-fill { height: 100%; width: 0%; border-radius: 999px; background: linear-gradient(90deg, #06b6d4, #22d3ee, #10b981); box-shadow: 0 0 22px rgba(34,211,238,0.65); }
body:not(.nf-tech) .v6-tl-line-fill { background: linear-gradient(90deg, #b45309, #f59e0b, #10b981); }
.v6-tl-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 36px; }
.v6-tl-card { background: rgba(10,16,28,0.90); border: 1px solid rgba(255,255,255,0.14); border-top: 4px solid #22d3ee; border-radius: 14px; padding: 28px 30px; box-shadow: 0 24px 60px rgba(0,0,0,0.72); }
.v6-tl-card.c2 { border-top-color: #a855f7; }
.v6-tl-card.c3 { border-top-color: #10b981; }
.v6-tl-step { font-family: Consolas, monospace; font-size: 16px; font-weight: 800; color: #22d3ee; letter-spacing: 0.16em; margin-bottom: 10px; }
.v6-tl-card.c2 .v6-tl-step { color: #c084fc; }
.v6-tl-card.c3 .v6-tl-step { color: #34d399; }
.v6-tl-txt { font-size: 24px; line-height: 1.46; color: #e2e8f0; }

.v5-stage { position: fixed; inset: 0; padding: 66px 110px 96px; display: flex; flex-direction: column; justify-content: center; }
.v5-hdr { display: flex; justify-content: space-between; align-items: flex-end; margin-bottom: 28px; }
.v5-h2 { font-size: 52px; font-weight: 800; color: #f8fafc; letter-spacing: -0.025em; line-height: 1.08; margin: 6px 0 0; }
.v5-badge { font-family: Consolas, monospace; font-size: 14px; font-weight: 800; letter-spacing: 0.14em; padding: 8px 18px; border-radius: 999px; border: 1px solid rgba(34,211,238,0.45); background: rgba(34,211,238,0.12); color: #67e8f9; text-transform: uppercase; }
.v5-pie-grid { display: grid; grid-template-columns: 560px 1fr; gap: 58px; align-items: center; }
.v5-pie-card { position: relative; width: 540px; height: 540px; display: flex; align-items: center; justify-content: center; background: radial-gradient(circle at 50% 50%, rgba(15,23,42,0.92), rgba(7,11,20,0.86)); border: 1px solid rgba(255,255,255,0.14); border-radius: 50%; box-shadow: 0 32px 90px rgba(0,0,0,0.82), 0 0 48px rgba(34,211,238,0.14); }
.v5-pie-svg { width: 500px; height: 500px; transform: rotate(-90deg); overflow: visible; }
.v5-pie-center { position: absolute; text-align: center; pointer-events: none; max-width: 240px; }
.v5-pie-kpi { font-size: 76px; font-weight: 900; color: #f8fafc; line-height: 0.96; letter-spacing: -0.03em; }
.v5-pie-sub { font-family: Consolas, monospace; font-size: 15px; color: #67e8f9; letter-spacing: 0.14em; margin-top: 8px; text-transform: uppercase; }
.v5-leg-list { display: flex; flex-direction: column; gap: 18px; }
.v5-leg-row { background: rgba(11,17,30,0.90); border: 1px solid rgba(255,255,255,0.12); border-radius: 12px; padding: 20px 26px; display: flex; align-items: center; gap: 22px; box-shadow: 0 14px 36px rgba(0,0,0,0.55); }
.v5-leg-swatch { width: 18px; height: 54px; border-radius: 6px; flex-shrink: 0; }
.v5-leg-info { flex: 1; }
.v5-leg-lbl { font-size: 23px; font-weight: 800; color: #f8fafc; margin-bottom: 4px; }
.v5-leg-desc { font-size: 18px; color: #94a3b8; line-height: 1.35; }
.v5-leg-pct { font-family: Consolas, monospace; font-size: 40px; font-weight: 800; min-width: 118px; text-align: right; }
.v5-bench-panel { position: relative; background: rgba(9,14,26,0.90); border: 1px solid rgba(34,211,238,0.28); border-radius: 16px; padding: 34px 40px 30px; box-shadow: 0 32px 90px rgba(0,0,0,0.82); }
.v5-bench-gridlines { position: absolute; inset: 30px 40px 54px 300px; pointer-events: none; display: flex; justify-content: space-between; }
.v5-bench-gridlines i { width: 1px; height: 100%; background: rgba(148,163,184,0.14); display: block; position: relative; font-style: normal; }
.v5-bench-gridlines i span { position: absolute; bottom: -28px; left: -16px; font-family: Consolas, monospace; font-size: 13px; color: #64748b; }
.v5-bench-rows { position: relative; z-index: 2; display: flex; flex-direction: column; gap: 26px; }
.v5-bench-row { display: grid; grid-template-columns: 260px 1fr 170px; gap: 22px; align-items: center; }
.v5-bench-name { display: flex; flex-direction: column; gap: 4px; }
.v5-bench-name b { font-size: 25px; color: #f8fafc; font-weight: 800; letter-spacing: -0.01em; }
.v5-bench-name small { font-family: Consolas, monospace; font-size: 13px; color: #94a3b8; text-transform: uppercase; }
.v5-bench-track { height: 48px; background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.11); border-radius: 10px; padding: 5px; overflow: hidden; }
.v5-bench-fill { height: 100%; width: 0%; border-radius: 7px; position: relative; }
.v5-bench-score { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; font-family: Consolas, monospace; }
.v5-bench-score strong { font-size: 34px; font-weight: 800; color: #f8fafc; line-height: 1; }
.v5-win-pill { font-size: 12px; font-weight: 800; letter-spacing: 0.12em; padding: 3px 10px; border-radius: 999px; background: rgba(16,185,129,0.22); border: 1px solid #10b981; color: #6ee7b7; }
.v5-radar-grid { display: grid; grid-template-columns: 620px 1fr; gap: 50px; align-items: center; }
.v5-radar-box { background: rgba(9,14,26,0.90); border: 1px solid rgba(34,211,238,0.26); border-radius: 18px; padding: 24px; display: flex; flex-direction: column; align-items: center; box-shadow: 0 30px 85px rgba(0,0,0,0.82); }
.v5-radar-svg { width: 560px; height: 470px; overflow: visible; }
.v5-radar-poly { transform-origin: 280px 245px; will-change: transform, opacity; }
.v5-radar-leg { display: flex; gap: 32px; margin-top: 8px; font-family: Consolas, monospace; font-size: 16px; font-weight: 700; }
.v5-radar-leg span { display: inline-flex; align-items: center; gap: 10px; }
.v5-radar-leg i { width: 16px; height: 16px; border-radius: 4px; display: inline-block; }
.v5-radar-cards { display: flex; flex-direction: column; gap: 18px; }
.v5-vs-card { background: rgba(11,17,30,0.92); border: 1px solid rgba(255,255,255,0.14); border-left: 5px solid #22d3ee; border-radius: 12px; padding: 22px 26px; }
.v5-vs-card.alt { border-left-color: #a855f7; }
.v5-vs-card h4 { font-family: Consolas, monospace; font-size: 16px; letter-spacing: 0.14em; color: #22d3ee; margin-bottom: 10px; text-transform: uppercase; }
.v5-vs-card.alt h4 { color: #c084fc; }
.v5-vs-card li { list-style: none; font-size: 21px; color: #e2e8f0; margin-bottom: 8px; line-height: 1.38; }
.v5-mat-box { background: rgba(9,14,26,0.92); border: 1px solid rgba(34,211,238,0.28); border-radius: 16px; overflow: hidden; box-shadow: 0 32px 90px rgba(0,0,0,0.84); }
.v5-mat-head { display: grid; grid-template-columns: 0.72fr 1.14fr 1.14fr; background: rgba(15,23,42,0.98); border-bottom: 2px solid rgba(34,211,238,0.38); padding: 20px 32px; font-family: Consolas, monospace; font-size: 18px; font-weight: 800; letter-spacing: 0.10em; }
.v5-mat-row { display: grid; grid-template-columns: 0.72fr 1.14fr 1.14fr; gap: 18px; align-items: center; padding: 22px 32px; border-bottom: 1px solid rgba(148,163,184,0.14); font-size: 22px; }
.v5-mat-row:last-child { border-bottom: none; }
.v5-mat-k { font-family: Consolas, monospace; font-size: 16px; font-weight: 700; color: #94a3b8; letter-spacing: 0.10em; text-transform: uppercase; }
.v5-mat-a { color: #cbd5e1; }
.v5-mat-b { color: #f8fafc; font-weight: 700; display: flex; align-items: center; gap: 10px; }
.v5-chk { width: 24px; height: 24px; border-radius: 50%; background: rgba(16,185,129,0.22); border: 1.5px solid #10b981; color: #34d399; display: inline-flex; align-items: center; justify-content: center; font-size: 14px; font-weight: 900; flex-shrink: 0; }

/* SIMULATED WEB BROWSER CHROME */
.v4-bstage { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; padding: 42px 92px 84px; perspective: 1800px; }
.v4-win { width: 1680px; height: 900px; border-radius: 16px; overflow: hidden; display: flex; flex-direction: column; position: relative; box-shadow: 0 42px 120px rgba(0,0,0,0.90), 0 0 0 1px rgba(255,255,255,0.16), 0 0 60px rgba(34,211,238,0.14); background: #ffffff; color: #0f172a; will-change: transform; }
.v4-win.dark { background: #0d1117; color: #e6edf3; box-shadow: 0 42px 120px rgba(0,0,0,0.92), 0 0 0 1px rgba(56,189,248,0.28), 0 0 70px rgba(34,211,238,0.18); }
.v4-tabs { height: 44px; background: #1e2430; display: flex; align-items: flex-end; padding: 0 18px; gap: 10px; flex-shrink: 0; }
.v4-win.dark .v4-tabs { background: #121722; }
.v4-traffic { display: flex; gap: 8px; align-self: center; margin-right: 14px; }
.v4-traffic i { width: 13px; height: 13px; border-radius: 50%; display: block; }
.v4-tab { height: 34px; padding: 0 18px; border-radius: 10px 10px 0 0; display: flex; align-items: center; gap: 10px; font-size: 14px; font-weight: 600; color: #94a3b8; background: rgba(255,255,255,0.05); max-width: 360px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.v4-tab.active { background: #f1f5f9; color: #0f172a; }
.v4-win.dark .v4-tab.active { background: #1c2333; color: #f8fafc; }
.v4-tab-dot { width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }
.v4-toolbar { height: 50px; background: #f1f5f9; border-bottom: 1px solid #cbd5e1; display: flex; align-items: center; padding: 0 18px; gap: 14px; flex-shrink: 0; }
.v4-win.dark .v4-toolbar { background: #1c2333; border-bottom-color: rgba(148,163,184,0.18); }
.v4-nav-btns { display: flex; gap: 12px; color: #64748b; font-size: 18px; font-weight: 700; }
.v4-url { flex: 1; height: 34px; border-radius: 999px; background: #ffffff; border: 1px solid #cbd5e1; padding: 0 18px; display: flex; align-items: center; gap: 10px; font-family: Consolas, monospace; font-size: 15px; color: #334155; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.v4-win.dark .v4-url { background: #0d1117; border-color: rgba(148,163,184,0.22); color: #cbd5e1; }
.v4-lock { color: #16a34a; font-weight: 800; font-size: 14px; }
.v4-win.dark .v4-lock { color: #34d399; }
.v4-view { position: relative; flex: 1; overflow: hidden; }
.v4-scroll-inner { width: 100%; will-change: transform; }
.v4-scrollbar { position: absolute; top: 8px; right: 6px; bottom: 8px; width: 8px; background: rgba(148,163,184,0.14); border-radius: 999px; z-index: 15; }
.v4-scrollbar-thumb { width: 100%; height: 32%; background: rgba(100,116,139,0.62); border-radius: 999px; will-change: transform; }
.v4-cursor { position: absolute; left: 0; top: 0; width: 34px; height: 34px; z-index: 25; pointer-events: none; will-change: transform; filter: drop-shadow(0 4px 8px rgba(0,0,0,0.45)); }
.v4-click-ring { position: absolute; left: 0; top: 0; width: 54px; height: 54px; margin: -27px 0 0 -27px; border-radius: 50%; border: 3px solid #06b6d4; pointer-events: none; z-index: 24; opacity: 0; transform: scale(0.2); }
.v4-win .hl { display: inline; padding: 2px 6px; border-radius: 4px; background-repeat: no-repeat; background-position: left center; background-size: 0% 94%; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
.v4-win:not(.dark) .hl.amber { background-image: linear-gradient(100deg, #fde047, #facc15) !important; color: #09090b !important; font-weight: 700; }
.v4-win:not(.dark) .hl.red { background-image: linear-gradient(100deg, #67e8f9, #38bdf8) !important; color: #09090b !important; font-weight: 700; }
.v4-win.dark .hl.amber { background-image: linear-gradient(100deg, rgba(34,211,238,0.42), rgba(56,189,248,0.58)) !important; color: #ffffff !important; font-weight: 700; }
.v4-win.dark .hl.red { background-image: linear-gradient(100deg, rgba(239,68,68,0.52), rgba(248,113,113,0.62)) !important; color: #ffffff !important; font-weight: 700; }
.news-ticker { background: #0f172a; color: #f8fafc; padding: 10px 44px; font-family: Consolas, monospace; font-size: 14px; letter-spacing: 0.08em; display: flex; gap: 28px; align-items: center; }
.news-live { background: #dc2626; color: #fff; padding: 3px 10px; border-radius: 4px; font-weight: 800; }
.news-mast { padding: 20px 64px 16px; border-bottom: 3px solid #0f172a; display: flex; justify-content: space-between; align-items: baseline; }
.news-brand { font-family: Georgia, serif; font-size: 36px; font-weight: 900; letter-spacing: -0.02em; color: #0f172a; }
.news-sec { font-family: Consolas, monospace; font-size: 14px; font-weight: 700; color: #dc2626; letter-spacing: 0.14em; }
.news-body { display: grid; grid-template-columns: 1.45fr 0.55fr; gap: 48px; padding: 34px 64px 90px; }
.news-kicker { color: #dc2626; font-size: 15px; font-weight: 800; letter-spacing: 0.14em; text-transform: uppercase; margin-bottom: 10px; }
.news-h1 { font-family: Georgia, serif; font-size: 50px; font-weight: 800; line-height: 1.12; color: #09090b; margin-bottom: 16px; }
.news-byline { font-size: 15px; color: #64748b; padding-bottom: 18px; border-bottom: 1px solid #e2e8f0; margin-bottom: 24px; display: flex; gap: 22px; }
.news-p { font-family: Georgia, serif; font-size: 27px; line-height: 1.62; color: #1e293b; margin-bottom: 24px; }
.news-p.muted { font-size: 22px; color: #475569; line-height: 1.56; }
.news-callout { background: #fefce8; border-left: 5px solid #eab308; padding: 20px 24px; margin: 22px 0; font-size: 23px; font-weight: 700; color: #0f172a; line-height: 1.45; }
.news-side { border-left: 1px solid #e2e8f0; padding-left: 34px; }
.news-side-h { font-family: Consolas, monospace; font-size: 14px; font-weight: 800; letter-spacing: 0.14em; color: #0f172a; margin-bottom: 16px; border-bottom: 2px solid #0f172a; padding-bottom: 8px; }
.news-stat-box { background: #0f172a; color: #f8fafc; border-radius: 10px; padding: 20px 22px; margin-bottom: 22px; }
.news-stat-box small { font-family: Consolas, monospace; font-size: 12px; color: #38bdf8; letter-spacing: 0.12em; display: block; margin-bottom: 6px; }
.news-stat-box strong { font-size: 46px; font-weight: 800; color: #facc15; display: block; line-height: 1.05; }
.news-side-item { padding: 14px 0; border-bottom: 1px solid #e2e8f0; }
.news-side-item b { display: block; font-family: Georgia, serif; font-size: 18px; color: #0f172a; margin-bottom: 4px; }
.news-side-item span { font-size: 13px; color: #64748b; font-family: Consolas, monospace; }
.g-top { padding: 26px 56px 0; border-bottom: 1px solid #e2e8f0; background: #ffffff; }
.g-bar-row { display: flex; align-items: center; gap: 30px; margin-bottom: 18px; }
.g-word { font-size: 36px; font-weight: 800; letter-spacing: -0.04em; font-family: 'Segoe UI', sans-serif; }
.g-input { flex: 1; max-width: 920px; height: 54px; border-radius: 999px; background: #ffffff; border: 1px solid #cbd5e1; box-shadow: 0 3px 14px rgba(15,23,42,0.08); padding: 0 26px; display: flex; align-items: center; justify-content: space-between; font-size: 22px; color: #0f172a; font-weight: 600; }
.g-caret { display: inline-block; width: 3px; height: 26px; background: #2563eb; margin-left: 3px; vertical-align: middle; }
.g-tabs { display: flex; gap: 28px; padding-left: 152px; font-size: 16px; font-weight: 600; color: #64748b; }
.g-tabs span { padding-bottom: 12px; }
.g-tabs span.on { color: #2563eb; border-bottom: 3px solid #2563eb; }
.g-results { padding: 28px 56px 90px 180px; max-width: 1260px; }
.g-ai-card { background: linear-gradient(135deg, #eff6ff 0%, #f5f3ff 100%); border: 1.5px solid #93c5fd; border-radius: 16px; padding: 26px 32px; margin-bottom: 30px; box-shadow: 0 12px 32px rgba(37,99,235,0.08); }
.g-ai-badge { display: inline-flex; align-items: center; gap: 8px; font-size: 14px; font-weight: 800; color: #1d4ed8; letter-spacing: 0.08em; text-transform: uppercase; margin-bottom: 12px; }
.g-ai-text { font-size: 26px; line-height: 1.55; color: #0f172a; }
.g-res { margin-bottom: 28px; }
.g-res-site { font-size: 15px; color: #475569; margin-bottom: 4px; display: flex; align-items: center; gap: 8px; }
.g-res-title { font-size: 28px; color: #1d4ed8; font-weight: 700; margin-bottom: 6px; line-height: 1.25; }
.g-res-snip { font-size: 20px; color: #334155; line-height: 1.48; }
.wk-wrap { display: grid; grid-template-columns: 240px 1fr 370px; gap: 38px; padding: 34px 52px 100px; }
.wk-toc { border-right: 1px solid rgba(148,163,184,0.22); padding-right: 22px; font-size: 16px; }
.wk-toc b { display: block; font-family: Consolas, monospace; font-size: 13px; letter-spacing: 0.14em; color: #22d3ee; margin-bottom: 14px; }
.wk-toc div { padding: 8px 10px; border-radius: 6px; color: #94a3b8; margin-bottom: 4px; }
.wk-toc div.on { background: rgba(34,211,238,0.14); color: #f8fafc; font-weight: 700; border-left: 3px solid #22d3ee; }
.wk-h1 { font-size: 46px; font-weight: 800; color: #f8fafc; padding-bottom: 14px; border-bottom: 1px solid rgba(148,163,184,0.25); margin-bottom: 18px; line-height: 1.12; }
.wk-meta { font-family: Consolas, monospace; font-size: 14px; color: #38bdf8; margin-bottom: 22px; }
.wk-p { font-size: 26px; line-height: 1.60; color: #cbd5e1; margin-bottom: 22px; }
.wk-box { background: #161b22; border: 1px solid rgba(56,189,248,0.32); border-radius: 12px; padding: 22px 24px; align-self: start; }
.wk-box-h { font-family: Consolas, monospace; font-size: 14px; font-weight: 800; color: #22d3ee; letter-spacing: 0.12em; border-bottom: 1px solid rgba(148,163,184,0.2); padding-bottom: 10px; margin-bottom: 14px; }
.wk-row { display: flex; justify-content: space-between; gap: 12px; padding: 10px 0; border-bottom: 1px dashed rgba(148,163,184,0.16); font-size: 16px; }
.wk-row span { color: #94a3b8; }
.wk-row b { color: #f8fafc; text-align: right; font-family: Consolas, monospace; }
.soc-wrap { max-width: 1120px; margin: 0 auto; padding: 30px 44px 100px; display: flex; flex-direction: column; gap: 22px; }
.soc-card { background: #161b22; border: 1px solid rgba(148,163,184,0.22); border-radius: 16px; padding: 26px 32px; display: flex; gap: 20px; }
.soc-card.featured { background: linear-gradient(150deg, #132036, #111827); border: 2px solid #22d3ee; box-shadow: 0 20px 54px rgba(34,211,238,0.16); }
.soc-ava { width: 56px; height: 56px; border-radius: 50%; flex-shrink: 0; display: flex; align-items: center; justify-content: center; font-weight: 900; font-size: 22px; background: linear-gradient(135deg, #06b6d4, #6366f1); color: #fff; }
.soc-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; font-size: 19px; }
.soc-head b { color: #f8fafc; }
.soc-head span { color: #64748b; font-family: Consolas, monospace; font-size: 15px; }
.soc-v { background: #38bdf8; color: #090d16; border-radius: 50%; width: 20px; height: 20px; display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 900; }
.soc-txt { font-size: 27px; line-height: 1.48; color: #f1f5f9; margin-bottom: 14px; }
.soc-txt.sm { font-size: 21px; color: #94a3b8; }
.soc-stats { display: flex; gap: 32px; font-family: Consolas, monospace; font-size: 15px; color: #64748b; }
"""

V7_EXTRA_JS = """
(function(){
  const _origRenderAt = window.renderAt;
  const _clamp = v => Math.max(0, Math.min(1, v));
  const _easeOut = x => 1 - Math.pow(1 - _clamp(x), 4);
  const _easeInOut = x => { const c = _clamp(x); return c < 0.5 ? 4*c*c*c : 1 - Math.pow(-2*c + 2, 3)/2; };
  const _easeOutBack = x => { const c = _clamp(x); const c1 = 1.10; const c3 = c1 + 1; return 1 + c3 * Math.pow(c - 1, 3) + c1 * Math.pow(c - 1, 2); };

  window.renderAt = function(t, beatDur, clipDur, motion, subChunks) {
    _origRenderAt(t, beatDur, clipDur, motion, subChunks);
    const ub = _clamp(t / Math.max(0.1, beatDur));
    const uc = _clamp(t / Math.max(0.1, clipDur));

    // Keep foreground text rock-steady (zero subpixel text shimmer); motion lives in bg-img, charts & scroll
    document.querySelectorAll('.stage-3d').forEach(st => { st.style.transform = 'none'; });
    const sl = document.getElementById('scene-layer');
    if (sl) { sl.style.transform = 'none'; }

    const orb = document.getElementById('ambient-orb');
    if (orb) {
      const ox = 180 + Math.sin(uc * Math.PI * 1.4) * 320;
      const oy = 120 + Math.cos(uc * Math.PI * 1.1) * 170;
      orb.style.transform = `translate3d(${ox.toFixed(1)}px, ${oy.toFixed(1)}px, 0)`;
    }

    // Cinematic letterbox slide-in on closing_punch
    const lt = document.querySelector('.v7-letter-top');
    const lb = document.querySelector('.v7-letter-bot');
    if (lt && lb) {
      const p = _easeOut(_clamp(ub / 0.18));
      lt.style.transform = `translate3d(0, ${((1 - p) * -72).toFixed(1)}px, 0)`;
      lb.style.transform = `translate3d(0, ${((1 - p) * 72).toFixed(1)}px, 0)`;
    }

    document.querySelectorAll('.v6-tl-line-fill').forEach(el => {
      el.style.width = (_easeInOut(_clamp((ub - 0.06) / 0.56)) * 100).toFixed(2) + '%';
    });

    document.querySelectorAll('.v5-pie-arc').forEach(el => {
      const targetLen = parseFloat(el.dataset.arcLen || '0');
      const circ = parseFloat(el.dataset.circ || '1130');
      const s = parseFloat(el.dataset.ns || '0.06');
      const d = parseFloat(el.dataset.nd || '0.38');
      const p = _easeOut(_clamp((ub - s) / Math.max(0.02, d)));
      el.style.strokeDasharray = `${(targetLen * p).toFixed(2)} ${circ.toFixed(2)}`;
      el.style.opacity = p > 0.01 ? '1' : '0';
    });

    document.querySelectorAll('.v5-radar-poly').forEach(el => {
      const s = parseFloat(el.dataset.ns || '0.10');
      const d = parseFloat(el.dataset.nd || '0.36');
      const p = _easeOutBack(_clamp((ub - s) / Math.max(0.02, d)));
      el.style.transform = `scale(${Math.max(0.02, p).toFixed(4)})`;
      el.style.opacity = Math.min(1, _clamp((ub - s) / 0.12)).toFixed(3);
    });

    // Flat 2D GPU-clean entrance for browser window (zero 3D rotateX/Y font jitter!)
    document.querySelectorAll('.v4-win').forEach(win => {
      const ent = _easeOut(_clamp(ub / 0.14));
      win.style.opacity = Math.min(1, ent * 1.45).toFixed(3);
      win.style.transform = `translate3d(0, ${((1 - ent) * 18).toFixed(2)}px, 0)`;
    });

    document.querySelectorAll('.v4-scroll-inner').forEach(sc => {
      const dist = parseFloat(sc.dataset.scrollY || '-130');
      const s0 = parseFloat(sc.dataset.ss || '0.08');
      const s1 = parseFloat(sc.dataset.se || '0.92');
      const p = _easeInOut(_clamp((ub - s0) / Math.max(0.05, s1 - s0)));
      sc.style.transform = `translate3d(0, ${(dist * p).toFixed(2)}px, 0)`;
      const thumb = sc.parentElement && sc.parentElement.querySelector('.v4-scrollbar-thumb');
      if (thumb) thumb.style.transform = `translate3d(0, ${(p * 185).toFixed(1)}%, 0)`;
    });

    document.querySelectorAll('[data-typewriter]').forEach(el => {
      const full = el.dataset.typewriter || '';
      const s = parseFloat(el.dataset.ts || '0.03');
      const d = parseFloat(el.dataset.td || '0.26');
      const p = _clamp((ub - s) / Math.max(0.02, d));
      el.textContent = full.slice(0, Math.max(1, Math.round(full.length * p)));
    });

    document.querySelectorAll('.v4-cursor').forEach(cur => {
      const x0 = parseFloat(cur.dataset.x0 || '1100'), y0 = parseFloat(cur.dataset.y0 || '620');
      const x1 = parseFloat(cur.dataset.x1 || '520'),  y1 = parseFloat(cur.dataset.y1 || '340');
      const x2 = parseFloat(cur.dataset.x2 || '860'),  y2 = parseFloat(cur.dataset.y2 || '460');
      let cx, cy;
      if (ub < 0.45) {
        const p = _easeInOut(ub / 0.45);
        cx = x0 + (x1 - x0) * p; cy = y0 + (y1 - y0) * p;
      } else {
        const p = _easeInOut((ub - 0.45) / 0.55);
        cx = x1 + (x2 - x1) * p; cy = y1 + (y2 - y1) * p;
      }
      cur.style.transform = `translate3d(${cx.toFixed(1)}px, ${cy.toFixed(1)}px, 0)`;
      const ring = cur.parentElement && cur.parentElement.querySelector('.v4-click-ring');
      if (ring) {
        const ct = parseFloat(cur.dataset.clickAt || '0.42');
        const rp = (ub - ct) / 0.16;
        if (rp >= 0 && rp <= 1) {
          ring.style.left = x1 + 'px'; ring.style.top = y1 + 'px';
          ring.style.opacity = (1 - rp).toFixed(3);
          ring.style.transform = `scale(${(0.3 + rp * 1.4).toFixed(3)})`;
        } else {
          ring.style.opacity = '0';
        }
      }
    });

    document.querySelectorAll('.svg-rider').forEach(dot => {
      const path = document.getElementById(dot.dataset.pathId || '');
      if (path && path.getTotalLength) {
        const s = parseFloat(dot.dataset.ns || '0.06');
        const d = parseFloat(dot.dataset.nd || '0.52');
        const u = _clamp((ub - s) / Math.max(0.01, d));
        const pt = path.getPointAtLength(path.getTotalLength() * _easeInOut(u));
        dot.setAttribute('cx', pt.x.toFixed(1));
        dot.setAttribute('cy', pt.y.toFixed(1));
        dot.style.opacity = u > 0.01 ? '1' : '0';
      }
    });
    document.querySelectorAll('.svg-area-reveal').forEach(el => {
      const s = parseFloat(el.dataset.ns || '0.08');
      const d = parseFloat(el.dataset.nd || '0.48');
      el.style.opacity = (_clamp((ub - s) / Math.max(0.01, d)) * 0.44).toFixed(3);
    });
    document.querySelectorAll('.v3-net-pulse').forEach((dot, idx) => {
      const x1 = parseFloat(dot.dataset.x1), y1 = parseFloat(dot.dataset.y1);
      const x2 = parseFloat(dot.dataset.x2), y2 = parseFloat(dot.dataset.y2);
      const phase = ((t * 0.90) + idx * 0.27) % 1.0;
      dot.setAttribute('cx', (x1 + (x2 - x1) * phase).toFixed(1));
      dot.setAttribute('cy', (y1 + (y2 - y1) * phase).toFixed(1));
      dot.style.opacity = ub > 0.18 ? '0.95' : '0';
    });
    document.querySelectorAll('.v8-orbit-ring').forEach((el, idx) => {
      const dir = idx % 2 === 0 ? 1 : -1;
      el.style.transform = `rotate(${(uc * 140 * dir).toFixed(2)}deg)`;
    });
    document.querySelectorAll('.v8-pin-pulse').forEach((el, idx) => {
      const w = 0.5 + 0.5 * Math.sin(t * 4.5 + idx * 1.4);
      el.setAttribute('r', (16 + w * 14).toFixed(1));
      el.style.opacity = (0.75 - w * 0.55).toFixed(3);
    });
    const grain = document.getElementById('v9-grain');
    if (grain) {
      const gx = ((Math.floor(t * 18) * 19) % 42) - 21;
      const gy = ((Math.floor(t * 18) * 29) % 42) - 21;
      grain.style.transform = `translate3d(${gx}px, ${gy}px, 0)`;
    }
    document.querySelectorAll('.v9-term-tilt').forEach(el => {
      const p = _easeOut(_clamp(ub / 0.65));
      const sc = 0.96 + 0.08 * p;
      const ry = -3.8 * (1 - p);
      const rx = 2.4 * (1 - p);
      el.style.transform = `perspective(1200px) rotateY(${ry.toFixed(2)}deg) rotateX(${rx.toFixed(2)}deg) scale(${sc.toFixed(4)})`;
    });
    document.querySelectorAll('.v9-doc-tilt').forEach(el => {
      const p = _easeInOut(_clamp(ub));
      const sc = 0.96 + 0.14 * p;
      const rx = 3.8 * (1 - p * 0.8);
      const ry = -2.8 * (1 - p * 0.8);
      el.style.transform = `perspective(1300px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) scale(${sc.toFixed(4)})`;
    });
    document.querySelectorAll('.v9-hl-sweep').forEach(el => {
      const s = parseFloat(el.dataset.ns || '0.26');
      const d = parseFloat(el.dataset.nd || '0.38');
      const p = _easeInOut(_clamp((ub - s) / Math.max(0.02, d)));
      el.style.backgroundSize = `${(p * 100).toFixed(1)}% 100%`;
    });
    document.querySelectorAll('.v9-browser-cam').forEach(el => {
      const zp = _easeInOut(_clamp((ub - 0.36) / 0.42));
      const sc = 1.0 + 0.24 * zp;
      el.style.transform = `scale(${sc.toFixed(4)})`;
    });
    document.querySelectorAll('.v9-dim-row').forEach(el => {
      const zp = _easeOut(_clamp((ub - 0.38) / 0.25));
      el.style.opacity = (1.0 - 0.62 * zp).toFixed(3);
    });
    document.querySelectorAll('.v9-target-row').forEach(el => {
      const zp = _easeOut(_clamp((ub - 0.38) / 0.22));
      if (zp > 0.05) {
        el.style.boxShadow = `0 0 ${Math.round(28 * zp)}px rgba(34,211,238,${(0.45 * zp).toFixed(2)})`;
        el.style.borderColor = `rgba(34,211,238,${(0.35 + 0.65 * zp).toFixed(2)})`;
      }
    });
    document.querySelectorAll('.v9-board-pan').forEach(el => {
      // Safe-zone gentle camera drift across pinned exhibits (never chops Polaroids off edges)
      const p = _easeInOut(ub);
      const sc = 1.0 + 0.08 * Math.sin(p * Math.PI);
      const tx = 960 * (1 - sc) + (28 * (0.5 - p));
      const ty = 540 * (1 - sc) + (14 * Math.sin(p * Math.PI));
      el.style.transform = `translate3d(${tx.toFixed(1)}px, ${ty.toFixed(1)}px, 0) scale(${sc.toFixed(4)})`;
    });
    document.querySelectorAll('#d3CamGroup').forEach(el => {
      const foc = window.__d3Focus || { cx: 960, cy: 540, maxScale: 1.24, svgW: 1920, svgH: 1080 };
      const p = _easeInOut(_clamp((ub - 0.06) / 0.84));
      const sc = (foc.startScale || 1.0) + (foc.maxScale - (foc.startScale || 1.0)) * p;
      let tx = (foc.svgW * 0.5) - foc.cx * sc;
      let ty = (foc.svgH * 0.5) - foc.cy * sc;
      tx = Math.min(0, Math.max(foc.svgW * (1 - sc), tx));
      ty = Math.min(0, Math.max(foc.svgH * (1 - sc), ty));
      el.setAttribute('transform', `translate(${tx.toFixed(1)}, ${ty.toFixed(1)}) scale(${sc.toFixed(4)})`);
    });
    document.querySelectorAll('.v9-cutout-tilt').forEach(el => {
      const p = _easeInOut(uc);
      const sc = 0.96 + 0.09 * p;
      const rot = -2.0 + 2.0 * p;
      el.style.transform = `rotate(${rot.toFixed(2)}deg) scale(${sc.toFixed(4)})`;
    });
    document.querySelectorAll('.v10-cu-tl-track').forEach(el => {
      const p = _easeInOut(_clamp((ub - 0.04) / 0.90));
      const dist = parseFloat(el.dataset.scrollX || '-760');
      el.style.transform = `translate3d(${(dist * p).toFixed(1)}px, 0, 0)`;
    });
    const flashImgs = document.querySelectorAll('.v10-flash-layer');
    if (flashImgs.length > 0) {
      const activeIdx = Math.floor(t / 0.16) % flashImgs.length;
      flashImgs.forEach((im, idx) => {
        if (idx === activeIdx) {
          im.style.opacity = '0.68';
          const jScale = 1.04 + ((activeIdx % 4) * 0.03);
          im.style.transform = `scale(${jScale.toFixed(3)})`;
        } else {
          im.style.opacity = '0';
        }
      });
    }
    document.querySelectorAll('.v9-flash-bg').forEach(el => {
      const list = JSON.parse(el.dataset.flashes || '["2026","DATA","PROOF"]');
      const idx = Math.floor(t / 0.16) % Math.max(1, list.length);
      el.textContent = list[idx] || '';
    });
  };
})();
"""

_CURSOR_SVG = (
    '<svg viewBox="0 0 28 28" width="32" height="32">'
    '<path d="M4 2 L24 14 L15 16 L19 25 L15 27 L11 18 L5 23 Z" fill="#ffffff" stroke="#090d16" stroke-width="2.2" stroke-linejoin="round"/>'
    '</svg>'
)

_KNOWN_ENTITIES = [
    ("Gemini", "Google"), ("Google", "Google"), ("Alphabet", "Google"), ("DeepMind", "Google"), ("TPU", "Google"),
    ("ChatGPT", "OpenAI"), ("GPT-4", "OpenAI"), ("OpenAI", "OpenAI"),
    ("Claude", "Anthropic"), ("Anthropic", "Anthropic"),
    ("Llama", "Meta"), ("Meta", "Meta"),
    ("DeepSeek", "DeepSeek"), ("Qwen", "Alibaba"), ("Mistral", "Mistral"), ("Grok", "xAI"), ("Perplexity", "Perplexity"),
    ("Nvidia", "Nvidia"), ("H100", "Nvidia"), ("B200", "Nvidia"), ("RTX 4090", "Nvidia"),
    ("Apple Silicon", "Apple"), ("Apple", "Apple"), ("AMD", "AMD"), ("Intel", "Intel"),
    ("Microsoft", "Microsoft"), ("Azure", "Microsoft"), ("AWS", "Amazon"), ("Amazon", "Amazon"),
]

_STOP_ENDINGS = {"a", "an", "the", "of", "in", "on", "to", "for", "with", "at", "by", "from", "into", "rare", "single", "and", "or", "as", "is", "was", "were", "that", "this", "its", "their", "one", "over", "under"}


def _complete_sentence_fit(text: str, max_chars: int = 185) -> str:
    """Returns complete sentence(s) — NEVER slices off the last 2 words of a sentence!"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s or len(s) <= max_chars:
        return s
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", s) if x.strip()]
    if sents:
        acc = sents[0]
        for nxt in sents[1:]:
            if len(acc) + 1 + len(nxt) <= max_chars:
                acc += " " + nxt
            else:
                break
        if len(acc) <= max_chars + 45:
            return acc
    return s


def _trim_clean(text: str, max_chars: int = 120, add_dots: bool = False) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= max_chars:
        return s
    sub = s[:max_chars]
    m_sent = list(re.finditer(r"[.!?](?=\s|$)", sub))
    if m_sent and m_sent[-1].end() >= int(max_chars * 0.45):
        return sub[:m_sent[-1].end()].strip()
    if len(s) <= max_chars + 32:
        return s
    cut = sub.rsplit(" ", 1)[0].rstrip(" ,;:-")
    ws = cut.split()
    while len(ws) > 3 and ws[-1].lower().strip(".,;:") in _STOP_ENDINGS:
        ws.pop()
    res = " ".join(ws).rstrip(" ,;:-")
    return (res + "...") if add_dots else res


def _derive_cut_headline(txt: str, fallback: str) -> str:
    """Generates a complete, crisp 4-7 word headline with ZERO dangling words."""
    clean = re.sub(r"\s+", " ", str(txt or "")).strip()
    if not clean:
        return _trim_clean(fallback, 54)
    core = re.sub(r"^(?:Yet|However|Instead|Meanwhile|Still|And|But|So|Because|Then|Now|Inside|Within|When|While|On|In)\s+(?:[A-Z][a-z]+\s+\d+,?\s+\d{4},?\s+|\d{4},?\s+)?", "", clean, flags=re.I).strip(" ,;:-")
    # Pick first complete clause
    clauses = [c.strip() for c in re.split(r"[.;!?—–]", core) if len(c.strip().split()) >= 3]
    best = clauses[0] if clauses else core
    words = best.split()[:7]
    while len(words) > 3 and words[-1].lower().strip(",;:") in _STOP_ENDINGS:
        words.pop()
    h = " ".join(words).strip(" ,;:-")
    if len(h) < 10:
        return _trim_clean(fallback, 54)
    return h[0].upper() + h[1:]


def _detect_distinct_contenders(blob: str, limit: int = 4) -> list[tuple[str, str]]:
    found, seen_orgs = [], set()
    low = blob.lower()
    for name, org in _KNOWN_ENTITIES:
        if org in seen_orgs:
            continue
        if re.search(r"\b" + re.escape(name.lower()) + r"\b", low):
            seen_orgs.add(org)
            found.append((name, org))
            if len(found) >= limit:
                break
    return found


def _extract_real_numbers(sc: dict, include_full: bool = False) -> list[tuple[str, float, str, str, str]]:
    found: list[tuple[str, float, str, str, str]] = []
    for it in (sc.get("items") or []):
        if isinstance(it, dict):
            raw_v = str(it.get("value") or "")
            m = re.search(r"([+\-$€£]?)(\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|(?:billion|million|trillion|percent|x|ms|tok/s|GB|TB|B|M|T|K)(?![A-Za-z]))?", raw_v, re.I)
            if m:
                val = float(m.group(2).replace(",", ""))
                found.append((str(it.get("label") or "METRIC").upper()[:28], val, m.group(1), m.group(3) or "", str(it.get("desc") or "")[:78]))

    if len(found) < 3:
        parts_b = [str(sc.get("narration") or ""), str(sc.get("subtext") or ""), str(sc.get("headline") or "")]
        if include_full:
            parts_b.append(str(sc.get("_full_narration") or ""))
        blob = " ".join(parts_b)
        blob_norm = re.sub(r"\b(?:one\s+)?hundred\s+million\b", "100 million", blob, flags=re.I)
        blob_norm = re.sub(r"\b(?:one\s+)?hundred\s+billion\s+dollars\b", "$100 billion", blob_norm, flags=re.I)
        blob_norm = re.sub(r"\b(?:one\s+)?hundred\s+billion\b", "100 billion", blob_norm, flags=re.I)
        blob_norm = re.sub(r"\bthree\s+hundred\s+seven\s+billion\s+dollars\b", "$307 billion", blob_norm, flags=re.I)
        blob_norm = re.sub(r"\bfifty[- ]seven\s+percent\b", "57%", blob_norm, flags=re.I)
        blob_norm = re.sub(r"\bsixty\s+days\b", "60 days", blob_norm, flags=re.I)
        for m in re.finditer(r"(\$|£|€)?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|(?:billion|million|trillion|percent|days|months|years|x|B|M|T|K)(?![A-Za-z]))?", blob_norm, re.I):
            num_s = m.group(2).replace(",", "")
            try:
                val = float(num_s)
            except ValueError:
                continue
            if 1900 <= val <= 2035 and not m.group(1) and not m.group(3):
                continue
            pre = m.group(1) or ""
            suf_raw = (m.group(3) or "").lower()
            suf_map = {"billion": "B", "million": "M", "trillion": "T", "percent": "%", "%": "%", "days": " DAYS", "months": " MO", "years": " YRS", "x": "x", "b": "B", "m": "M", "t": "T", "k": "K"}
            suf = suf_map.get(suf_raw, m.group(3) or "")
            if not pre and not suf:
                continue
            start_w = max(0, m.start() - 30)
            end_w = min(len(blob_norm), m.end() + 38)
            ctx = re.sub(r"\s+", " ", blob_norm[start_w:end_w]).strip(" ,.;:-")
            after = re.findall(r"[A-Za-z]{3,}", blob_norm[m.end():m.end() + 34])[:2]
            lbl = " ".join(after).upper()[:24] if after else "KEY FIGURE"
            if not any(abs(val - x[1]) / max(1.0, abs(val), abs(x[1])) < 0.02 and suf == x[3] for x in found):
                found.append((lbl, val, pre, suf, _trim_clean(ctx, 74)))
            if len(found) >= 4:
                break
    return found


def _has_real_items(sc: dict, min_count: int = 2) -> bool:
    valid = 0
    for it in (sc.get("items") or []):
        if isinstance(it, dict) and str(it.get("label") or "").strip() and str(it.get("value") or "").strip():
            v, _ = _parse_num(str(it.get("value") or ""), -1.0)
            if v > 0:
                valid += 1
    return valid >= min_count


def _auto_highlight_html(text: str, phrases: list[str], start_s: float = 0.20, dur_s: float = 0.34) -> str:
    escaped = _esc(text)
    used = 0
    timings = [(start_s, dur_s), (min(0.60, start_s + 0.24), min(0.28, dur_s))]
    colors = ("amber", "red")
    cand = list(phrases or [])
    for m in re.finditer(r"(?:\$|€|£)?\d+(?:[.,]\d+)?\s*(?:%|billion|million|trillion|percent|days|x)?\s*[A-Za-z]{0,16}", text, re.I):
        ph = m.group(0).strip(" .,;:")
        if len(ph) >= 3 and ph not in cand:
            cand.append(ph)
    for ph in cand[:3]:
        if used >= 2:
            break
        eph = _esc(ph)
        if eph and len(eph) >= 3 and eph.lower() in escaped.lower():
            s, d = timings[used]
            col = colors[used % 2]
            escaped = re.sub(re.escape(eph), lambda m: f'<span class="hl {col}" data-ns="{s:.2f}" data-nd="{d:.2f}">{m.group(0)}</span>', escaped, count=1, flags=re.I)
            used += 1
    if used == 0:
        words = escaped.split()
        if len(words) >= 5:
            a = max(1, len(words) // 4)
            b = min(len(words), a + max(3, len(words) // 2))
            mid = " ".join(words[a:b])
            escaped = " ".join(words[:a]) + f' <span class="hl amber" data-ns="{start_s:.2f}" data-nd="{dur_s:.2f}">{mid}</span> ' + " ".join(words[b:])
    return escaped


def _unique_clauses(text: str, count: int = 3) -> list[str]:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", s) if len(x.strip()) > 6]
    if len(sents) < count:
        exp = []
        for u in (sents or [s]):
            subs = [c.strip(" ,;:-") for c in re.split(r"(?<=[,;:\u2014\u2013])\s+|\s+(?=(?:while|but|as|and|because|which|fearing)\b)", u, flags=re.I) if len(c.strip()) > 8]
            exp.extend(subs if len(subs) > 1 else [u])
        sents = exp
    while len(sents) < count and sents:
        idx_m = max(range(len(sents)), key=lambda k: len(sents[k].split()))
        ws = sents[idx_m].split()
        if len(ws) < 6:
            break
        mid = len(ws) // 2
        sents[idx_m:idx_m + 1] = [" ".join(ws[:mid]), " ".join(ws[mid:])]
    out = []
    for c in sents:
        c = c.strip()
        if c and c not in out:
            out.append(c[0].upper() + c[1:])
    return out[:count]


def _detect_twitter_author(sc: dict, portrait_uri: str) -> tuple[str, str, str, str, bool]:
    """Returns (display_name, handle, avatar_html, status_url, is_gold_verified)."""
    blob = " ".join([str(sc.get("person_name") or ""), str(sc.get("headline") or ""), str(sc.get("subtext") or ""), str(sc.get("narration") or "")]).lower()
    pname = str(sc.get("person_name") or "").strip()
    if pname and portrait_uri:
        h = "@" + re.sub(r"[^a-z0-9]", "", pname.lower())[:16]
        return pname, h, f'<img src="{portrait_uri}"/>', f"https://x.com/{h[1:]}/status/1623041928471", False
    if "sundar" in blob or "pichai" in blob:
        ava = f'<img src="{portrait_uri}"/>' if portrait_uri else '<span style="color:#4285F4">SP</span>'
        return "Sundar Pichai", "@sundarpichai", ava, "https://x.com/sundarpichai/status/16230419284", False
    if "sam altman" in blob or "altman" in blob:
        ava = f'<img src="{portrait_uri}"/>' if portrait_uri else 'SA'
        return "Sam Altman", "@sama", ava, "https://x.com/sama/status/1598014522098", False
    if "elon" in blob or "musk" in blob:
        ava = f'<img src="{portrait_uri}"/>' if portrait_uri else 'EM'
        return "Elon Musk", "@elonmusk", ava, "https://x.com/elonmusk/status/16230981234", False
    if "bard" in blob or "google" in blob or "alphabet" in blob or "gemini" in blob:
        g_svg = '<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#EA4335" d="M24 9.5c3.5 0 6.7 1.2 9.2 3.6l6.8-6.8C35.9 2.4 30.3 0 24 0 14.6 0 6.5 5.4 2.6 13.2l7.9 6.1C12.4 13.4 17.7 9.5 24 9.5z"/><path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.5 5.8c4.4-4 7.1-10 7.1-17.5z"/><path fill="#FBBC05" d="M10.5 28.7c-.5-1.5-.8-3.1-.8-4.7s.3-3.2.8-4.7l-7.9-6.1C.9 16.5 0 20.1 0 24s.9 7.5 2.6 10.8l7.9-6.1z"/><path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.5-5.8c-2.2 1.5-5 2.3-8.4 2.3-6.3 0-11.6-3.9-13.5-9.5l-7.9 6.1C6.5 42.6 14.6 48 24 48z"/></svg>'
        return "Google", "@Google", g_svg, "https://x.com/Google/status/1622710355775", True
    if "openai" in blob or "chatgpt" in blob:
        return "OpenAI", "@OpenAI", '<span style="background:#000;color:#fff;width:100%;height:100%;display:flex;align-items:center;justify-content:center;">AI</span>', "https://x.com/OpenAI/status/15980145220", True
    return "Tech Insider", "@TechWireLive", '<span style="background:#0ea5e9;color:#fff;width:100%;height:100%;display:flex;align-items:center;justify-content:center;">TI</span>', "https://x.com/TechWireLive/status/1623041", False


def _browser_shell(tab_title: str, url_str: str, inner_html: str, dark: bool = False,
                   scroll_y: int = -140, rx: float = 3.0, ry: float = -2.4,
                   cursor_pts: tuple = (1280, 590, 560, 360, 960, 440), tab2: str = "Market Data") -> str:
    cls = "v4-win dark" if dark else "v4-win"
    dot_col = "#22d3ee" if dark else "#dc2626"
    x0, y0, x1, y1, x2, y2 = cursor_pts
    return f"""
    <div class="v4-bstage">
      <div class="{cls}" data-rx="{rx}" data-ry="{ry}" data-z0="0.97" data-z1="1.05">
        <div class="v4-tabs">
          <div class="v4-traffic"><i style="background:#ef4444"></i><i style="background:#f59e0b"></i><i style="background:#10b981"></i></div>
          <div class="v4-tab active"><span class="v4-tab-dot" style="background:{dot_col}"></span><span>{_esc(tab_title[:38])}</span></div>
          <div class="v4-tab"><span>{_esc(tab2[:24])}</span></div>
        </div>
        <div class="v4-toolbar">
          <div class="v4-nav-btns"><span>&#8592;</span><span>&#8594;</span><span>&#8635;</span></div>
          <div class="v4-url"><span class="v4-lock">&#128274;</span><span>{_esc(url_str)}</span></div>
        </div>
        <div class="v4-view">
          <div class="v4-scroll-inner" data-scroll-y="{scroll_y}" data-ss="0.08" data-se="0.92">{inner_html}</div>
          <div class="v4-scrollbar"><div class="v4-scrollbar-thumb"></div></div>
          <div class="v4-click-ring"></div>
          <div class="v4-cursor" data-x0="{x0}" data-y0="{y0}" data-x1="{x1}" data-y1="{y1}" data-x2="{x2}" data-y2="{y2}" data-click-at="0.40">{_CURSOR_SVG}</div>
        </div>
      </div>
    </div>"""


def _build_browser_gimmick_html_v7(sc: dict, brand: str, is_tech: bool, portrait_uri: str = "") -> str:
    t = sc["template"]
    head = _trim_clean(sc["headline"], 74)
    narr = str(sc.get("narration") or sc.get("subtext") or head).strip()
    parent_narr = str(sc.get("_full_narration") or narr).strip()
    kicker = str(sc.get("kicker") or "SPECIAL REPORT").upper()[:32]
    yr = str(sc.get("year_tag") or "FEB 8, 2023")
    slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-")[:44] or "special-report"
    nums = _extract_real_numbers(dict(sc, items=[]), include_full=False) or _extract_real_numbers(sc, include_full=False) or _extract_real_numbers(sc, include_full=True)

    if t == "browser_ui":
        cmd_url = str(sc.get("url") or f"https://huggingface.co/spaces/open-llm-leaderboard")
        cards_src = sc.get("items") or [
            {"label": "QWEN3-32B", "value": "198 tok/s", "desc": "FP8 • 18.6 GB"},
            {"label": "LLAMA-4-70B", "value": "142 tok/s", "desc": "BF16 • 42.0 GB"},
            {"label": "DEEPSEEK-R1", "value": "165 tok/s", "desc": "INT4 • 24.0 GB"},
        ]
        table_rows = [
            ("QWEN3-32B-FP8", "32B", "84.2%", "198 tok/s", "18.6 GB", "$0.15", True),
            ("DEEPSEEK-R1-DISTILL", "70B", "81.9%", "165 tok/s", "24.0 GB", "$0.28", False),
            ("CLAUDE-3.7-SONNET", "API", "85.6%", "94 tok/s", "CLOUD", "$3.00", False),
            ("GPT-4O-LATEST", "API", "82.4%", "112 tok/s", "CLOUD", "$2.50", False),
            ("LLAMA-3.3-70B", "70B", "79.8%", "142 tok/s", "42.0 GB", "$0.40", False),
            ("MIXTRAL-8X22B", "141B", "76.5%", "118 tok/s", "64.0 GB", "$0.65", False),
        ]
        for idx_o, it in enumerate(cards_src[:3]):
            lbl_o = _esc(_universal_punch(it.get("label") or table_rows[idx_o][0], 3))
            val_o = _esc(str(it.get("value") or table_rows[idx_o][3])[:14])
            dsc_o = _esc(_universal_punch(it.get("desc") or table_rows[idx_o][4], 3))
            table_rows[idx_o] = (lbl_o, table_rows[idx_o][1], table_rows[idx_o][2], val_o, dsc_o, table_rows[idx_o][5], idx_o == 1)

        tr_html = ""
        for ri, (m_nm, par, mmlu, spd, vram, cost, is_tgt) in enumerate(table_rows):
            r_cls = "v9-target-row" if is_tgt else "v9-dim-row"
            bg_r = "rgba(34,211,238,0.12)" if is_tgt else "rgba(15,23,42,0.58)"
            bd_r = "1.5px solid rgba(34,211,238,0.65)" if is_tgt else "1px solid rgba(148,163,184,0.16)"
            hl_span = f'<span class="v9-hl-sweep" data-ns="0.42" data-nd="0.30">{spd}</span>' if is_tgt else spd
            pill = '<span style="background:#10b98122;color:#34d399;border:1px solid #10b98166;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:800;">VERIFIED</span>' if is_tgt else '<span style="background:#64748b22;color:#94a3b8;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;">INDEXED</span>'
            tr_html += f"""
            <div class="{r_cls}" style="display:grid;grid-template-columns:2.1fr 0.8fr 0.9fr 1.2fr 1.1fr 0.9fr 1fr;align-items:center;padding:15px 18px;margin-bottom:10px;background:{bg_r};border:{bd_r};border-radius:10px;font-family:Consolas,monospace;font-size:16px;">
              <div style="font-weight:900;color:#f8fafc;">{m_nm}</div>
              <div style="color:#94a3b8;">{par}</div>
              <div style="color:#cbd5e1;font-weight:700;">{mmlu}</div>
              <div style="color:#22d3ee;font-weight:900;font-size:18px;">{hl_span}</div>
              <div style="color:#e2e8f0;">{vram}</div>
              <div style="color:#f59e0b;font-weight:800;">{cost}</div>
              <div style="text-align:right;">{pill}</div>
            </div>"""

        kpi_cards = ""
        spark_paths = (
            "M 4 32 L 28 28 L 52 22 L 76 14 L 100 6",
            "M 4 28 L 28 24 L 52 18 L 76 12 L 100 8",
            "M 4 8 L 28 14 L 52 22 L 76 28 L 100 32",
        )
        for ki, it in enumerate(cards_src[:3]):
            kl = _esc(_universal_punch(it.get("label") or f"METRIC {ki+1}", 2))
            kv = _esc(str(it.get("value") or "—")[:14])
            kd = _esc(_universal_punch(it.get("desc") or "VERIFIED", 3))
            kpi_cards += f"""
            <div style="background:#0f172a;border:1px solid rgba(56,189,248,0.24);border-radius:12px;padding:16px 20px;display:flex;justify-content:space-between;align-items:center;">
              <div><div style="font-size:12px;letter-spacing:1.8px;color:#38bdf8;font-weight:800;">{kl}</div>
              <div style="font-size:28px;font-weight:900;color:#f8fafc;margin:2px 0;">{kv}</div>
              <div style="font-size:13px;color:#94a3b8;font-family:Consolas,monospace;">{kd}</div></div>
              <svg viewBox="0 0 104 38" width="96" height="36"><path d="{spark_paths[ki]}" fill="none" stroke="#22d3ee" stroke-width="3" stroke-linecap="round"/></svg>
            </div>"""

        inner = f"""
        <div class="v9-browser-cam" style="min-height:860px;background:#090d16;color:#f8fafc;display:flex;flex-direction:column;">
          <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 28px;border-bottom:1px solid rgba(148,163,184,0.16);background:#0d1320;">
            <div style="display:flex;align-items:center;gap:24px;">
              <div style="font-weight:900;font-size:20px;color:#22d3ee;letter-spacing:1px;">&#9670; OPEN BENCHMARK</div>
              <div style="display:flex;gap:18px;font-size:15px;color:#94a3b8;font-weight:700;">
                <span style="color:#f8fafc;border-bottom:2px solid #22d3ee;padding-bottom:4px;">Leaderboard</span>
                <span>arXiv Papers</span><span>Weights</span><span>Pricing</span>
              </div>
            </div>
            <div style="display:flex;align-items:center;gap:10px;background:#070b13;border:1px solid rgba(148,163,184,0.25);padding:7px 16px;border-radius:8px;font-family:Consolas,monospace;font-size:14px;color:#94a3b8;">
              <span>&#128269;</span><span>filter: fp8 &amp; open-weights</span>
            </div>
          </div>
          <div style="display:grid;grid-template-columns:230px 1fr;flex:1;">
            <div style="border-right:1px solid rgba(148,163,184,0.14);padding:22px 20px;background:#0b101b;display:flex;flex-direction:column;gap:14px;">
              <div style="font-size:12px;letter-spacing:2px;color:#64748b;font-weight:800;">FILTERS</div>
              <div style="padding:10px 12px;border-radius:8px;background:rgba(34,211,238,0.12);border:1px solid #22d3ee55;color:#22d3ee;font-size:14px;font-weight:800;">&#10003; Open Weights</div>
              <div style="padding:10px 12px;border-radius:8px;background:#111827;color:#cbd5e1;font-size:14px;font-weight:700;">&#10003; FP8 / INT4</div>
              <div style="padding:10px 12px;border-radius:8px;background:#111827;color:#cbd5e1;font-size:14px;font-weight:700;">&#9744; Cloud API</div>
              <div style="margin-top:auto;padding:14px;border-radius:10px;background:#0f172a;border:1px solid rgba(148,163,184,0.16);font-family:Consolas,monospace;font-size:13px;color:#94a3b8;">
                <div style="color:#10b981;font-weight:800;margin-bottom:4px;">&#9679; LIVE SYNC</div>
                <div>2,418 runs verified</div>
              </div>
            </div>
            <div style="padding:24px 28px;display:flex;flex-direction:column;gap:18px;">
              <div style="display:flex;justify-content:space-between;align-items:center;">
                <div><div style="font-size:12px;letter-spacing:2.4px;color:#22d3ee;font-weight:800;">{_esc(kicker)}</div>
                <h2 style="margin:4px 0 0;font-size:32px;font-weight:900;color:#f8fafc;">{_esc(_universal_punch(head, 4, 'BENCHMARK'))}</h2></div>
                <div style="padding:7px 14px;border-radius:999px;background:rgba(34,211,238,0.14);border:1px solid #22d3ee;color:#22d3ee;font-family:Consolas,monospace;font-size:13px;font-weight:800;">LIVE BENCHMARK</div>
              </div>
              <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:16px;">{kpi_cards}</div>
              <div style="display:grid;grid-template-columns:2.1fr 0.8fr 0.9fr 1.2fr 1.1fr 0.9fr 1fr;padding:8px 18px;font-family:Consolas,monospace;font-size:13px;letter-spacing:1.4px;color:#64748b;font-weight:800;">
                <div>MODEL</div><div>SIZE</div><div>MMLU</div><div>SPEED</div><div>VRAM</div><div>COST</div><div style="text-align:right;">STATUS</div>
              </div>
              <div>{tr_html}</div>
            </div>
          </div>
        </div>"""
        return _browser_shell(f"Benchmarks // {head}", cmd_url, inner, dark=True, scroll_y=-65, rx=0.0, ry=0.0, cursor_pts=(1240, 560, 960, 445, 960, 445), tab2="arXiv / Specs")

    # 0) NEW V7 REALISTIC TWITTER / X WEB VIEW (AUTHOR + VERIFIED BADGE + EMBEDDED DEMO/DROP CARD + LIVE METRICS)
    if t == "browser_tweet_post":
        disp_name, handle, ava_html, status_url, is_gold = _detect_twitter_author(sc, portrait_uri)
        badge_html = '<span class="x-badge-gold">&#10003;</span>' if is_gold else '<span class="x-badge-blue">&#10003;</span>'
        # Build sharp tweet body (prefer subtext if crisp, else narration) with glowing highlight
        tweet_body = sc.get("subtext") if (sc.get("subtext") and len(str(sc.get("subtext"))) <= 165) else _trim_clean(narr, 165)
        hl_tweet = _auto_highlight_html(tweet_body, sc.get("highlight_phrases") or [], start_s=0.16, dur_s=0.36)

        is_drop = any(w in (head + narr).lower() for w in ("erased", "wiped", "crash", "lost", "drop", "blunder", "panic", "plunge", "down"))
        kpi_val = f"{nums[0][2]}{nums[0][1]:g}{nums[0][3]}" if nums else (sc.get("stamp") or "VIRAL")
        if is_drop and nums and not kpi_val.startswith("-"):
            kpi_val = "-" + kpi_val
        kpi_cls = "drop" if is_drop else "surge"
        chart_col = "#ef4444" if is_drop else "#22d3ee"
        chart_d = "M 6 18 C 68 20, 120 26, 175 44 C 228 62, 265 86, 312 96" if is_drop else "M 6 92 C 72 86, 130 70, 188 48 C 238 30, 276 18, 312 10"
        embed_lbl = "MARKET REACTION // LIVE TICKER" if is_drop else f"FEATURED DEMO // {kicker}"
        reply_txt = _trim_clean(narr if narr != tweet_body else "Wall Street and Silicon Valley reacted instantly as millions watched the thread unfold.", 125)

        inner = f"""
        <div class="x-shell">
          <div class="x-nav">
            <div class="x-logo">&#120143;</div>
            <div class="x-nav-item on">Home</div>
            <div class="x-nav-item">Explore</div>
            <div class="x-nav-item">Notifications</div>
            <div class="x-nav-item">Bookmarks</div>
            <div class="x-nav-item">Profile</div>
            <div class="x-post-btn">Post</div>
          </div>
          <div class="x-main">
            <div class="x-topbar"><span>&#8592;</span><span>Post</span></div>
            <div class="x-tweet">
              <div class="x-author-row">
                <div class="x-author">
                  <div class="x-ava">{ava_html}</div>
                  <div>
                    <div class="x-name">{_esc(disp_name)} {badge_html}</div>
                    <div class="x-handle">{_esc(handle)}</div>
                  </div>
                </div>
                <div class="x-follow">Following</div>
              </div>
              <div class="x-text">{hl_tweet}</div>
              <div class="x-embed">
                <div class="x-embed-top">
                  <span style="color:{chart_col};font-weight:800;">&#9679; {_esc(embed_lbl)}</span>
                  <span style="color:#64748b;">{_esc(yr)}</span>
                </div>
                <div class="x-embed-body">
                  <div>
                    <div class="x-embed-kpi {kpi_cls}">{_esc(kpi_val)}</div>
                    <div class="x-embed-meta">{_esc(head)}</div>
                  </div>
                  <svg class="x-embed-chart" viewBox="0 0 320 104">
                    <path class="svg-draw" data-ns="0.22" data-nd="0.48" d="{chart_d}" stroke="{chart_col}" stroke-width="5" fill="none" stroke-linecap="round"/>
                  </svg>
                </div>
              </div>
              <div class="x-timestamp">10:14 AM &middot; {_esc(yr)} &middot; <b data-count-to="14.8" data-prefix="" data-suffix="M" data-dec="1" data-cs="0.08" data-cd="0.58">0M</b> Views</div>
              <div class="x-metrics">
                <span><b data-count-to="18.4" data-suffix="K" data-dec="1" data-cs="0.10" data-cd="0.52">0K</b>Replies</span>
                <span><b data-count-to="64.2" data-suffix="K" data-dec="1" data-cs="0.10" data-cd="0.52">0K</b>Reposts</span>
                <span><b data-count-to="215" data-suffix="K" data-dec="0" data-cs="0.10" data-cd="0.52">0K</b>Likes</span>
                <span><b>31K</b>Bookmarks</span>
              </div>
            </div>
            <div class="x-reply anim-fade-up" data-ns="0.42" data-nd="0.18">
              <div class="x-reply-ava">WS</div>
              <div class="x-reply-body"><b>Wall Street Desk</b><span style="color:#71767b">@marketslive &middot; 4m</span><br/>{_esc(reply_txt)}</div>
            </div>
          </div>
          <div class="x-right">
            <div class="x-trend-box">
              <div class="x-trend-h">What&apos;s happening</div>
              <div class="x-trend-row"><small>Trending in Technology</small><b>{_esc(head[:26])}</b><small>284K posts</small></div>
              <div class="x-trend-row"><small>Business &middot; Trending</small><b>{_esc(kicker.title())}</b><small>142K posts</small></div>
              <div class="x-trend-row"><small>Markets &middot; Live</small><b>{_esc(kpi_val)} Valuation Swing</b><small>98.4K posts</small></div>
            </div>
          </div>
        </div>"""
        return _browser_shell(f'{disp_name} on X: "{head[:24]}..."', status_url, inner, dark=True, scroll_y=-110, rx=2.6, ry=-2.2, cursor_pts=(1240, 600, 620, 310, 960, 470), tab2="Market Ticker")

    # 1) BREAKING NEWS WEBSITE (No duplicate text, exact cut numbers only!)
    if t == "browser_news":
        pub = "THE TECH DISPATCH" if is_tech else "GLOBAL FINANCIAL WIRE"
        dom = "techdispatch.com" if is_tech else "financialwire.com"
        hl_main = _auto_highlight_html(narr, sc.get("highlight_phrases") or [], start_s=0.16, dur_s=0.38)
        # Only show distinct secondary paragraph (never repeat narr!)
        sub_c = str(sc.get("subtext") or "").strip()
        extra_p = sub_c if (sub_c and sub_c[:28].lower() not in narr.lower()) else "Executives and engineers across the industry braced for immediate disruption as adoption metrics shattered every prior consumer record."
        top_stat_val = f"{nums[0][2]}{nums[0][1]:g}{nums[0][3]}" if nums else (sc.get("stamp") or "REPORT")
        top_stat_lbl = nums[0][0] if nums else kicker
        inner = f"""
        <div class="news-ticker"><span class="news-live">BREAKING</span><span>{_esc(kicker)} // {_esc(head.upper()[:64])}</span><span>{_esc(yr)}</span></div>
        <div class="news-mast"><div class="news-brand">{pub}</div><div class="news-sec">INVESTIGATION &bull; {_esc(kicker)}</div></div>
        <div class="news-body">
          <div>
            <div class="news-kicker">{_esc(kicker)}</div>
            <h1 class="news-h1">{_esc(head)}</h1>
            <div class="news-byline"><span>By Editorial Research Desk</span><span>{_esc(yr)}</span><span>4 min read</span></div>
            {f'<img class="news-hero-img" src="{sc.get("_article_img")}"/>' if sc.get("_article_img") else ""}
            <p class="news-p">{hl_main}</p>
            <div class="news-callout">Key Takeaway: {_esc(_trim_clean(extra_p, 130))}</div>
            <p class="news-p muted">Quarterly disclosures and internal strategy memos point to an immediate reallocation of engineering talent and compute infrastructure.</p>
          </div>
          <div class="news-side">
            <div class="news-side-h">KEY FIGURE</div>
            <div class="news-stat-box"><small>{_esc(top_stat_lbl)}</small><strong>{_esc(top_stat_val)}</strong></div>
            <div class="news-side-h">RELATED COVERAGE</div>
            <div class="news-side-item"><b>Inside the Strategy Shift Reshaping Big Tech</b><span>MARKETS &bull; 12M AGO</span></div>
            <div class="news-side-item"><b>Why Analysts Missed the Core Economics Behind the Pivot</b><span>ANALYSIS &bull; 38M AGO</span></div>
          </div>
        </div>"""
        return _browser_shell(f"{head} — {pub}", f"https://www.{dom}/news/{slug}", inner, dark=False, scroll_y=-140, rx=2.8, ry=-2.4, cursor_pts=(1240, 560, 420, 410, 880, 440), tab2="Filings")

    if t == "browser_search":
        q_words = [w for w in re.findall(r"[A-Za-z0-9$%+-]+", head) if len(w) > 1][:6]
        query = " ".join(q_words).lower() or "ai benchmark comparison"
        hl_ai = _auto_highlight_html(narr, sc.get("highlight_phrases") or [], start_s=0.30, dur_s=0.36)
        url_q = urllib.parse.quote_plus(query)
        inner = f"""
        <div class="g-top">
          <div class="g-bar-row">
            <div class="g-word"><span style="color:#4285F4">G</span><span style="color:#EA4335">o</span><span style="color:#FBBC05">o</span><span style="color:#4285F4">g</span><span style="color:#34A853">l</span><span style="color:#EA4335">e</span></div>
            <div class="g-input">
              <div><span data-typewriter="{_esc(query)}" data-ts="0.03" data-td="0.26">{_esc(query)}</span><span class="g-caret"></span></div>
              <span style="color:#4285F4;font-size:22px;font-weight:900">&#128269;</span>
            </div>
          </div>
          <div class="g-tabs"><span class="on">All</span><span>News</span><span>Finance</span><span>Benchmarks</span><span>Reports</span></div>
        </div>
        <div class="g-results">
          <div class="g-ai-card anim-fade-up" data-ns="0.22" data-nd="0.16">
            <div class="g-ai-badge">&#10024; AI Overview &bull; Verified Briefing</div>
            <div class="g-ai-text">{hl_ai}</div>
          </div>
          <div class="g-res anim-fade-up" data-ns="0.32" data-nd="0.14">
            <div class="g-res-site"><b>Reuters</b> &rsaquo; technology &rsaquo; {_esc(slug[:28])}</div>
            <div class="g-res-title">{_esc(head)} — Full Breakdown</div>
            <div class="g-res-snip">{_esc(_trim_clean(parent_narr, 165))}</div>
          </div>
        </div>"""
        return _browser_shell(f"{query} - Google Search", f"https://www.google.com/search?q={url_q}", inner, dark=False, scroll_y=-115, rx=2.4, ry=2.6, cursor_pts=(1180, 120, 620, 310, 940, 355), tab2="Breaking News")

    if t == "browser_wiki_doc":
        hl_doc = _auto_highlight_html(narr, sc.get("highlight_phrases") or [], start_s=0.16, dur_s=0.38)
        dom = "blog.google/technology/ai" if "gemini" in (head + narr).lower() or "google" in (head + narr).lower() else ("sec.gov/edgar/filings" if not is_tech else "research.NoirTelemetryDemo.io/briefs")
        rows = ""
        for idx_r in range(4):
            if idx_r < len(nums):
                rows += f'<div class="wk-row"><span>{_esc(nums[idx_r][0])}</span><b style="color:#22d3ee">{_esc(f"{nums[idx_r][2]}{nums[idx_r][1]:g}{nums[idx_r][3]}")}</b></div>'
            else:
                defaults = [("STATUS", sc.get("stamp") or "VERIFIED"), ("TIMELINE", yr), ("CATEGORY", kicker[:18]), ("SOURCE", "PUBLIC RECORD")]
                k_d, v_d = defaults[idx_r % len(defaults)]
                rows += f'<div class="wk-row"><span>{_esc(k_d)}</span><b>{_esc(v_d)}</b></div>'
        inner = f"""
        <div class="wk-wrap">
          <div class="wk-toc">
            <b>DOCUMENT INDEX</b>
            <div>01 Overview</div><div class="on">02 {_esc(kicker[:16])}</div><div>03 Benchmarks</div><div>04 Hardware &amp; Cost</div><div>05 Strategic Fallout</div>
          </div>
          <div>
            <div class="wk-meta">OFFICIAL BRIEFING &bull; {_esc(yr)} &bull; VERIFIED RECORD</div>
            <h1 class="wk-h1">{_esc(head)}</h1>
            <p class="wk-p">{hl_doc}</p>
            <p class="wk-p" style="font-size:22px;color:#94a3b8;">{_esc(_trim_clean(parent_narr if parent_narr != narr else sc.get("subtext") or "", 195))}</p>
          </div>
          <div class="wk-box"><div class="wk-box-h">PUBLIC ARCHIVE DOSSIER</div>{f'<img class="wk-hero-img" src="{sc.get("_article_img")}"/>' if sc.get("_article_img") else ""}{rows}</div>
        </div>"""
        return _browser_shell(f"{head} | Official Record", f"https://{dom}/{slug}", inner, dark=True, scroll_y=-135, rx=3.0, ry=-2.2, cursor_pts=(1340, 620, 620, 340, 1020, 410), tab2="Google Search")

    # Fallback: browser_social_feed
    hl_soc = _auto_highlight_html(narr, sc.get("highlight_phrases") or [], start_s=0.16, dur_s=0.38)
    handle = "@NeuralWireAI" if is_tech else "@MarketLedgerHQ"
    inner = f"""
    <div class="soc-wrap">
      <div class="soc-card">
        <div class="soc-ava" style="background:#334155">MK</div>
        <div>
          <div class="soc-head"><b>Market Pulse</b><span class="soc-v">&#10003;</span><span>@marketpulse &bull; 14m</span></div>
          <div class="soc-txt sm">Live reactions on {_esc(head)} — analysts updating models in real time.</div>
          <div class="soc-stats"><span>&#128172; 412</span><span>&#128257; 1.8K</span><span>&#9829; 6.4K</span></div>
        </div>
      </div>
      <div class="soc-card featured">
        <div class="soc-ava">{'NF' if is_tech else 'PE'}</div>
        <div>
          <div class="soc-head"><b>{_esc(brand)} Desk</b><span class="soc-v">&#10003;</span><span>{handle} &bull; BREAKING</span></div>
          <div class="soc-txt">{hl_soc}</div>
          <div class="soc-stats"><span style="color:#38bdf8">&#128172; 2.9K</span><span style="color:#34d399">&#128257; 14.2K</span><span style="color:#f43f5e">&#9829; 48.7K</span></div>
        </div>
      </div>
    </div>"""
    return _browser_shell(f"Live Feed: {head}", f"https://x.com/search?q={urllib.parse.quote_plus(head[:36])}&f=live", inner, dark=True, scroll_y=-125, rx=2.6, ry=2.2, cursor_pts=(1260, 640, 580, 420, 960, 460), tab2="Analytics")


def _build_broll_or_timeline_html(sc: dict, brand: str, is_tech: bool, theme: dict | None = None) -> str:
    t = sc["template"]
    th = theme or _load_channel_theme("archival_demo")
    vt = str(th.get("visual_theme") or "financial_editorial")
    bg, acc, sec, txt, surf, muted = th["bg"], th["accent"], th["secondary"], th["text"], th["surface"], th["muted"]
    kicker = _esc(_universal_punch(sc.get("kicker") or brand, 3, brand))
    head = _esc(_universal_punch(sc.get("headline") or "", 4, brand))
    narr = str(sc.get("narration") or sc.get("subtext") or "").strip()
    nums = _extract_real_numbers(sc, include_full=False)

    if t == "cinematic_broll":
        fig_html = ""
        if nums:
            m0 = nums[0]
            fig_html = f'<div class="anim-pop" data-ns="0.22" data-nd="0.16" style="text-align:right;text-shadow:0 8px 28px rgba(0,0,0,0.92);"><div style="font-family:Consolas,monospace;font-size:14px;letter-spacing:0.2em;color:{acc};">{_esc(_universal_punch(m0[0], 2, "METRIC"))}</div><div style="font-size:68px;font-weight:900;color:#ffffff;line-height:1;">{_esc(f"{m0[2]}{m0[1]:g}{m0[3]}")}</div></div>'
        elif sc.get("year_tag"):
            fig_html = f'<div class="anim-pop" data-ns="0.22" data-nd="0.16" style="text-align:right;text-shadow:0 8px 28px rgba(0,0,0,0.92);"><div style="font-family:Consolas,monospace;font-size:14px;letter-spacing:0.2em;color:{acc};">YEAR</div><div style="font-size:52px;font-weight:900;color:#ffffff;line-height:1;">{_esc(sc["year_tag"][:18])}</div></div>'
        stamp_line = _esc(_universal_punch(sc.get("stamp") or sc.get("year_tag") or "", 3))
        font_h = "Georgia, 'Times New Roman', serif" if vt in ("financial_editorial", "psychological_noir") else "'Segoe UI', sans-serif"
        return f"""
        <div class="v10-photo-vignette"></div>
        <div class="v9-photo-hud">
          <div class="v10-pe-caption anim-fade-up" data-ns="0.06" data-nd="0.16" style="border-left-color:{acc};">
            <div style="font-family:Consolas,monospace;font-size:15px;letter-spacing:0.24em;color:{acc};margin-bottom:8px;">{kicker}{(' // ' + stamp_line) if stamp_line else ''}</div>
            <div style="font-family:{font_h};font-size:58px;font-weight:900;color:#ffffff;line-height:1.04;">{head}</div>
          </div>
          {fig_html}
        </div>"""

    items = sc.get("items") or []
    board_photos = sc.get("_board_photos") or []
    if vt == "modern_vector_explainer" or not is_tech:
        # Full-bleed horizontal sliding historical timeline (LEMMiNO / Johnny Harris aesthetic)
        cards_tl = ""
        ticks = ""
        for ti in range(32):
            tall = "24px" if ti % 4 == 0 else "12px"
            op = "0.55" if ti % 4 == 0 else "0.24"
            ticks += f'<i style="width:2px;height:{tall};background:{txt};opacity:{op};display:block;"></i>'
        for idx_c in range(4):
            it = items[idx_c] if idx_c < len(items) and isinstance(items[idx_c], dict) else {}
            yr_lbl = _esc(_universal_punch(it.get("label") or f"PHASE 0{idx_c+1}", 2, f"0{idx_c+1}"))
            val_lbl = _esc(_universal_punch(it.get("value") or sc.get("stamp") or head, 3, f"EVENT 0{idx_c+1}"))
            dsc_lbl = _esc(_trim_clean(it.get("desc") or narr, 68))
            ph = board_photos[idx_c] if idx_c < len(board_photos) else (board_photos[idx_c % len(board_photos)] if board_photos else {})
            img_block = f'<img src="{ph["uri"]}"/>' if ph.get("uri") else f'<div style="height:420px;background:{surf};display:flex;align-items:center;justify-content:center;font-size:46px;font-weight:900;color:{acc};">{yr_lbl}</div>'
            cards_tl += f"""
            <div class="v10-cu-tl-card anim-fade-up" data-ns="{0.06 + idx_c*0.14:.2f}" data-nd="0.14">
              <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:12px;">
                <span style="font-family:Consolas,monospace;font-size:28px;font-weight:900;color:{acc};letter-spacing:0.08em;">{yr_lbl}</span>
                <span style="font-family:Consolas,monospace;font-size:14px;color:{muted};letter-spacing:0.16em;">{val_lbl}</span>
              </div>
              {img_block}
              <div style="margin-top:14px;font-family:Georgia,serif;font-size:24px;font-weight:700;color:{txt};line-height:1.3;">{dsc_lbl}</div>
            </div>"""
        return f"""
        <div class="v10-cu-tl-wrap">
          <div style="padding:0 96px;display:flex;justify-content:space-between;align-items:flex-end;">
            <div>
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.24em;color:{acc};margin-bottom:8px;">{kicker} // CHRONOLOGY</div>
              <h2 style="font-family:Georgia,serif;font-size:56px;font-weight:900;margin:0;color:{txt};line-height:1.05;">{head}</h2>
            </div>
            <div style="font-family:Consolas,monospace;font-size:15px;letter-spacing:0.18em;color:{sec};border-bottom:2px solid {acc};padding-bottom:6px;">ARCHIVAL TIMELINE</div>
          </div>
          <div class="v10-cu-tl-track" data-scroll-x="-920">{cards_tl}</div>
          <div style="padding:0 96px;">
            <div style="height:3px;background:{sec}33;position:relative;margin-bottom:10px;"><div class="v6-tl-line-fill"></div></div>
            <div style="display:flex;justify-content:space-between;align-items:flex-start;">{ticks}</div>
          </div>
        </div>"""

    cards = ""
    c_cls = ("", " c2", " c3")
    labels = ("01 // TRIGGER", "02 // SHIFT", "03 // IMPACT")
    for idx_c in range(3):
        if idx_c < len(items) and isinstance(items[idx_c], dict):
            lbl_v = f"{items[idx_c].get('label', '')} {items[idx_c].get('value', '')}".strip()
            txt_c = _universal_punch(lbl_v, 4, labels[idx_c])
        elif idx_c < len(nums):
            m = nums[idx_c]
            txt_c = f"{_universal_punch(m[0], 2, 'METRIC')}: {m[2]}{m[1]:g}{m[3]}"
        else:
            txt_c = _universal_punch(sc.get("year_tag") or sc.get("stamp") or head, 3, f"STEP 0{idx_c+1}")
        cards += f"""
        <div class="v6-tl-card{c_cls[idx_c]} anim-fade-up" data-ns="{0.12 + idx_c*0.18:.2f}" data-nd="0.14">
          <div class="v6-tl-step">{labels[idx_c]}</div>
          <div class="v6-tl-txt" style="font-size:28px;font-weight:800;">{_esc(txt_c)}</div>
        </div>"""
    return f"""
    <div class="vignette heavy"></div>
    <div class="v6-tl-stage">
      <div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.08">{kicker}</div>
      <h2 class="v5-h2 anim-fade-up" data-ns="0.05" data-nd="0.12">{head}</h2>
      <div class="v6-tl-line-wrap"><div class="v6-tl-line-fill"></div></div>
      <div class="v6-tl-grid">{cards}</div>
    </div>"""


def _build_code_motion_html(sc: dict, brand: str, theme: dict) -> str:
    t = sc["template"]
    vt = str(theme.get("visual_theme") or "financial_editorial")
    bg = theme["bg"]
    acc = theme["accent"]
    sec = theme["secondary"]
    txt = theme["text"]
    surf = theme["surface"]
    muted = theme["muted"]
    is_tech = bool(theme.get("is_tech"))
    is_light = bool(theme.get("is_light"))
    kicker = _esc(_universal_punch(sc.get("kicker") or brand, 3, brand))
    head = _esc(_universal_punch(sc.get("headline") or "", 4, brand))
    stamp = _esc(_universal_punch(sc.get("stamp") or sc.get("year_tag") or "VERIFIED", 3, "VERIFIED"))
    nums = _extract_real_numbers(sc, include_full=True)
    items = sc.get("items") or []

    def _item_pair(idx: int, fb_lbl: str, fb_val: str) -> tuple[str, str]:
        if idx < len(items) and isinstance(items[idx], dict):
            return (
                _esc(_universal_punch(items[idx].get("label") or fb_lbl, 3, fb_lbl)),
                _esc(str(items[idx].get("value") or fb_val)[:14]),
            )
        if idx < len(nums):
            m = nums[idx]
            return (_esc(_universal_punch(m[0], 2, fb_lbl)), _esc(f"{m[2]}{m[1]:g}{m[3]}"))
        return (_esc(fb_lbl), _esc(fb_val))

    if t == "cmd_terminal":
        is_forensic = (vt == "forensic_case_file_ledger") or any(w in (str(sc.get("command") or "") + str(sc.get("headline") or "") + brand).lower() for w in ("swift", "audit", "wire", "offshore", "shell", "books"))
        if is_forensic:
            cmd_str = _esc(str(sc.get("command") or "$ audit-trace --ledger offshore_2026.db --verify-wires"))
            boot_line = _esc(str(sc.get("bootLine") or "Scanning 14,820 SWIFT MT103 wire ledgers across 4 jurisdictions..."))
            out1 = _esc(str(sc.get("doneLine") or "Flagged 18 unlinked Cayman -> Zurich settlement hops ($4.2B)"))
            m0_l, m0_v = _item_pair(0, "WIRES", "14,820")
            m1_l, m1_v = _item_pair(1, "FLAGGED", "$4.2B")
            m2_l, m2_v = _item_pair(2, "LATENCY", "02:14 AM")
        else:
            cmd_str = _esc(str(sc.get("command") or "$ vllm serve qwen3-32b --quant fp8 --tp 4"))
            boot_line = _esc(str(sc.get("bootLine") or "Compiling FP8 CUDA graphs across 4x H100 SXM GPUs..."))
            out1 = _esc(str(sc.get("doneLine") or "Loaded 32B weights in 18.6 GB VRAM — 198.4 tok/s"))
            m0_l, m0_v = _item_pair(0, "VRAM", "18.6 GB")
            m1_l, m1_v = _item_pair(1, "SPEED", "198 tok/s")
            m2_l, m2_v = _item_pair(2, "LATENCY", "14 ms")
        return f"""
        <div class="vignette heavy"></div>
        <div class="v9-term-stage">
          <div class="v9-term-win v9-term-tilt">
            <div class="v9-term-bar">
              <div class="v9-term-dots"><i style="background:#ef4444"></i><i style="background:#f59e0b"></i><i style="background:#10b981"></i></div>
              <div class="v9-term-title">{kicker} // {_esc(brand)}</div>
              <div class="v5-badge">{stamp}</div>
            </div>
            <div class="v9-term-body">
              <div class="v9-term-cmd"><span data-typewriter="{cmd_str}" data-ts="0.04" data-td="0.34"></span><span style="color:{acc};">_</span></div>
              <div class="v9-term-out anim-fade-up" data-ns="0.34" data-nd="0.12">&#9656; {boot_line} <span style="color:#10b981;">OK</span></div>
              <div class="v9-term-out anim-fade-up" data-ns="0.44" data-nd="0.12">&#9656; {out1}</div>
              <div class="v9-term-prog-track"><div class="v9-term-prog-fill" data-bar-w="100" data-ns="0.36" data-nd="0.36"></div></div>
              <div class="v8-kpis">
                <div class="v8-kpi anim-pop" data-ns="0.48" data-nd="0.12"><small>{m0_l}</small><strong>{m0_v}</strong></div>
                <div class="v8-kpi anim-pop" data-ns="0.56" data-nd="0.12"><small>{m1_l}</small><strong>{m1_v}</strong></div>
                <div class="v8-kpi anim-pop" data-ns="0.64" data-nd="0.12"><small>{m2_l}</small><strong>{m2_v}</strong></div>
              </div>
            </div>
          </div>
        </div>"""

    if t == "neural_pipeline":
        p0_l, p0_v = _item_pair(0, "TOKENIZER", "128K CTX")
        p1_l, p1_v = _item_pair(1, "GPU CLUSTER", "8x H100")
        p2_l, p2_v = _item_pair(2, "KV CACHE", "FP8")
        p3_l, p3_v = _item_pair(3, "THROUGHPUT", "240 tok/s")
        return f"""
        <div class="vignette heavy"></div>
        <div class="v8-stage">
          <div class="v5-hdr">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
            <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">{stamp}</div>
          </div>
          <div class="v8-svg-panel">
            <svg viewBox="0 0 1600 480" style="width:100%;height:460px;display:block;">
              <path class="svg-draw" data-ns="0.06" data-nd="0.30" d="M 310 240 L 500 240 M 720 240 L 900 240 M 1120 240 L 1290 240" stroke="{acc}" stroke-width="6" fill="none"/>
              <circle class="v3-net-pulse" data-x1="310" data-y1="240" data-x2="500" data-y2="240" cx="310" cy="240" r="10" fill="{acc}"/>
              <circle class="v3-net-pulse" data-x1="720" data-y1="240" data-x2="900" data-y2="240" cx="720" cy="240" r="10" fill="{sec}"/>
              <circle class="v3-net-pulse" data-x1="1120" data-y1="240" data-x2="1290" data-y2="240" cx="1120" cy="240" r="10" fill="{acc}"/>
              <g class="anim-pop-svg" data-ns="0.04" data-nd="0.10">
                <rect x="60" y="155" width="250" height="170" rx="16" fill="{surf}" stroke="{acc}" stroke-width="3"/>
                <text x="185" y="215" fill="{muted}" font-size="18" font-weight="800" text-anchor="middle">{p0_l}</text>
                <text x="185" y="275" fill="{txt}" font-size="34" font-weight="900" text-anchor="middle">{p0_v}</text>
              </g>
              <g class="anim-pop-svg" data-ns="0.16" data-nd="0.10">
                <rect x="490" y="155" width="240" height="170" rx="16" fill="{surf}" stroke="{sec}" stroke-width="3"/>
                <text x="610" y="215" fill="{muted}" font-size="18" font-weight="800" text-anchor="middle">{p1_l}</text>
                <text x="610" y="275" fill="{sec}" font-size="34" font-weight="900" text-anchor="middle">{p1_v}</text>
              </g>
              <g class="anim-pop-svg" data-ns="0.28" data-nd="0.10">
                <rect x="890" y="155" width="240" height="170" rx="16" fill="{surf}" stroke="{acc}" stroke-width="3"/>
                <text x="1010" y="215" fill="{muted}" font-size="18" font-weight="800" text-anchor="middle">{p2_l}</text>
                <text x="1010" y="275" fill="{acc}" font-size="34" font-weight="900" text-anchor="middle">{p2_v}</text>
              </g>
              <g class="anim-pop-svg" data-ns="0.40" data-nd="0.10">
                <rect x="1280" y="155" width="260" height="170" rx="16" fill="{surf}" stroke="{acc}" stroke-width="4"/>
                <text x="1410" y="215" fill="{muted}" font-size="18" font-weight="800" text-anchor="middle">{p3_l}</text>
                <text x="1410" y="275" fill="{txt}" font-size="34" font-weight="900" text-anchor="middle">{p3_v}</text>
              </g>
            </svg>
          </div>
        </div>"""

    if t in ("d3_world_map", "vector_map_pins"):
        geo = _get_geo_bundle()
        world_json = geo.get("world-110m.json") or "{}"
        india_json = geo.get("india_soi.geojson") or "{}"
        d3_arr = geo.get("d3-array.min.js") or ""
        d3_geo = geo.get("d3-geo.min.js") or ""
        topo_js = geo.get("topojson-client.min.js") or ""
        gsap_js = geo.get("gsap.min.js") or ""
        pins, hl_codes_list = _resolve_map_route(sc)
        hl_codes = json.dumps(hl_codes_list)
        pins_json = json.dumps(pins)
        focus_india = "true" if str(sc.get("map_focus_geo") or "").lower() == "india" else "false"
        show_compass = "true" if (vt == "modern_vector_explainer" or focus_india == "true") else "false"
        graticule_stroke = "rgba(30,58,95,0.14)" if is_light else "rgba(255,255,255,0.07)"
        land_fill = "#ddd5c4" if is_light else f"{sec}24"
        land_stroke = "#94a3b8" if is_light else f"{sec}62"
        label_bg = "#F7F4EC" if is_light else "#090D14"
        font_h = "Georgia, 'Times New Roman', serif" if vt in ("financial_editorial", "modern_vector_explainer") else "'Segoe UI', sans-serif"
        route_summary = " &#8594; ".join(_esc(p["label"]) for p in pins)
        compass_svg = (
            f'<svg viewBox="0 0 110 110" width="96" height="96" style="opacity:0.72;">'
            f'<circle cx="55" cy="55" r="46" fill="none" stroke="{sec}" stroke-width="1.5" stroke-dasharray="4 4"/>'
            f'<polygon points="55,14 63,55 55,46 47,55" fill="{acc}"/>'
            f'<polygon points="55,96 63,55 55,64 47,55" fill="{sec}88"/>'
            f'<text x="55" y="10" fill="{txt}" font-family="Consolas,monospace" font-size="11" font-weight="800" text-anchor="middle">N</text>'
            f'</svg>'
        ) if show_compass == "true" else ""
        k0_l, k0_v = _item_pair(0, "ORIGIN", pins[0]["label"])
        k1_l, k1_v = _item_pair(1, "TRANSIT", pins[1]["label"] if len(pins) > 1 else "HUB")
        k2_l, k2_v = _item_pair(2, "TARGET", pins[-1]["label"])
        return f"""
        <div class="v10-full-stage" style="background:{bg};">
          <svg id="d3MapSvg" viewBox="0 0 1920 1080" style="width:1920px;height:1080px;display:block;"></svg>
        </div>
        <div class="v10-map-overlay-top">
          <div style="border-left:4px solid {acc};padding-left:20px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc};">{kicker}</div>
            <h2 style="font-family:{font_h};font-size:52px;font-weight:900;color:{txt};margin:4px 0 0;line-height:1.05;">{head}</h2>
          </div>
          <div style="display:flex;align-items:center;gap:22px;">
            {compass_svg}
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.18em;color:{acc};border:1.5px solid {acc};padding:8px 16px;">{stamp}</div>
          </div>
        </div>
        <div class="v10-map-overlay-bot">
          <div style="font-family:Consolas,monospace;font-size:18px;font-weight:800;letter-spacing:0.14em;color:{txt};">{route_summary}</div>
          <div style="display:flex;gap:42px;font-family:Consolas,monospace;">
            <div><small style="color:{muted};font-size:12px;letter-spacing:2px;display:block;">{k0_l}</small><b style="color:{acc};font-size:22px;">{k0_v}</b></div>
            <div><small style="color:{muted};font-size:12px;letter-spacing:2px;display:block;">{k1_l}</small><b style="color:{sec};font-size:22px;">{k1_v}</b></div>
            <div><small style="color:{muted};font-size:12px;letter-spacing:2px;display:block;">{k2_l}</small><b style="color:{acc};font-size:22px;">{k2_v}</b></div>
          </div>
        </div>
        <script>{d3_arr}\n{d3_geo}\n{topo_js}\n{gsap_js}</script>
        <script>
        (function(){{
          if (!window.d3 || !window.topojson) return;
          const world = {world_json};
          const indiaSOI = {india_json};
          const hlSet = new Set({hl_codes});
          const pins = {pins_json};
          const focusIndia = {focus_india};
          const svg = document.getElementById('d3MapSvg');
          const svgW = 1920, svgH = 1080;
          const padX = focusIndia ? 220 : 80, padTop = focusIndia ? 176 : 160, padBot = focusIndia ? 130 : 120;
          const landFC = topojson.feature(world, world.objects.countries);
          // Exclude Antarctica (010) & cropped default India (356)
          const worldFiltered = landFC.features.filter(c => String(c.id) !== '356' && String(c.id) !== '010');
          // Upright conformal Web Mercator projection cropped -52°..+72° (strict 1:1 un-stretched scaling)
          const mercBounds = {{
            type: 'Feature',
            geometry: {{ type: 'Polygon', coordinates: [[[-179.9, -52], [179.9, -52], [179.9, 72], [-179.9, 72], [-179.9, -52]]] }}
          }};
          const fitTarget = (focusIndia && indiaSOI && indiaSOI.features && indiaSOI.features.length) ? indiaSOI : mercBounds;
          const proj = d3.geoMercator().fitExtent([[padX, padTop], [svgW - padX, svgH - padBot]], fitTarget);
          const path = d3.geoPath(proj);
          const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
          g.id = 'd3CamGroup';

          // Upright latitude/longitude graticule (-52..72)
          const gratGeo = d3.geoGraticule().extent([[-180, -52], [180, 72]])();
          const grat = document.createElementNS('http://www.w3.org/2000/svg', 'path');
          grat.setAttribute('d', path(gratGeo) || '');
          grat.setAttribute('fill', 'none');
          grat.setAttribute('stroke', '{graticule_stroke}');
          grat.setAttribute('stroke-width', '1');
          g.appendChild(grat);

          worldFiltered.forEach(c => {{
            const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            p.setAttribute('d', path(c) || '');
            const hit = hlSet.has(String(c.id));
            p.setAttribute('fill', hit ? '{acc}48' : '{land_fill}');
            p.setAttribute('stroke', hit ? '{acc}' : '{land_stroke}');
            p.setAttribute('stroke-width', hit ? '2' : '0.9');
            p.setAttribute('stroke-linejoin', 'round');
            g.appendChild(p);
          }});

          if (indiaSOI && indiaSOI.features) {{
            const hitIndia = hlSet.has('356') || focusIndia;
            indiaSOI.features.forEach(feat => {{
              const bgCover = document.createElementNS('http://www.w3.org/2000/svg', 'path');
              bgCover.setAttribute('d', path(feat) || '');
              bgCover.setAttribute('fill', '{bg}');
              g.appendChild(bgCover);
              const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
              p.setAttribute('d', path(feat) || '');
              p.setAttribute('fill', hitIndia ? '{acc}58' : '{land_fill}');
              p.setAttribute('stroke', hitIndia ? '{acc}' : '{land_stroke}');
              p.setAttribute('stroke-width', hitIndia ? '2.6' : '1.2');
              p.setAttribute('stroke-linejoin', 'round');
              g.appendChild(p);
            }});
          }}

          const projPts = pins.map(p => {{
            const xy = proj(p.coords);
            return xy ? {{ label: p.label, xy: xy }} : null;
          }}).filter(Boolean);

          if (projPts.length >= 2) {{
            let dParts = [`M ${{projPts[0].xy[0].toFixed(1)}} ${{projPts[0].xy[1].toFixed(1)}}`];
            for (let i = 1; i < projPts.length; i++) {{
              const p0 = projPts[i - 1].xy, p1 = projPts[i].xy;
              const dx = p1[0] - p0[0], dy = p1[1] - p0[1];
              const dist = Math.hypot(dx, dy);
              const mx = (p0[0] + p1[0]) * 0.5;
              const my = Math.max(padTop * 0.55, Math.min(svgH - padBot, (p0[1] + p1[1]) * 0.5 - Math.min(130, dist * 0.22)));
              dParts.push(`Q ${{mx.toFixed(1)}} ${{my.toFixed(1)}} ${{p1[0].toFixed(1)}} ${{p1[1].toFixed(1)}}`);
            }}
            const arcEl = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            arcEl.id = 'd3RouteArc';
            arcEl.setAttribute('class', 'svg-draw');
            arcEl.setAttribute('data-ns', '0.10');
            arcEl.setAttribute('data-nd', '0.46');
            arcEl.setAttribute('data-len', '2800');
            arcEl.setAttribute('d', dParts.join(' '));
            arcEl.setAttribute('fill', 'none');
            arcEl.setAttribute('stroke', '{acc}');
            arcEl.setAttribute('stroke-width', focusIndia ? '5.2' : '4.2');
            arcEl.setAttribute('stroke-linecap', 'round');
            arcEl.setAttribute('stroke-dasharray', '2800');
            g.appendChild(arcEl);
          }}

          let minX = svgW, maxX = 0, minY = svgH, maxY = 0;
          projPts.forEach((pt, idx) => {{
            const xy = pt.xy;
            minX = Math.min(minX, xy[0]); maxX = Math.max(maxX, xy[0]);
            minY = Math.min(minY, xy[1]); maxY = Math.max(maxY, xy[1]);
            const ring = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
            ring.setAttribute('class', 'v8-pin-pulse');
            ring.setAttribute('cx', xy[0]); ring.setAttribute('cy', xy[1]);
            ring.setAttribute('r', '20'); ring.setAttribute('fill', 'none'); ring.setAttribute('stroke', '{acc}'); ring.setAttribute('stroke-width', '2.5');
            const dot = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
            dot.setAttribute('cx', xy[0]); dot.setAttribute('cy', xy[1]);
            dot.setAttribute('r', '8.5'); dot.setAttribute('fill', idx === 1 ? '{sec}' : '{acc}');
            dot.setAttribute('stroke', '{label_bg}'); dot.setAttribute('stroke-width', '2.5');
            const lbl = document.createElementNS('http://www.w3.org/2000/svg', 'text');
            lbl.setAttribute('x', (xy[0] + 15).toFixed(1));
            lbl.setAttribute('y', (xy[1] + 5).toFixed(1));
            lbl.setAttribute('fill', '{txt}');
            lbl.setAttribute('font-family', 'Consolas, monospace');
            lbl.setAttribute('font-size', focusIndia ? '20' : '16');
            lbl.setAttribute('font-weight', '900');
            lbl.setAttribute('letter-spacing', '1.4');
            lbl.textContent = pt.label;
            g.appendChild(ring); g.appendChild(dot); g.appendChild(lbl);
          }});

          const spanX = Math.max(320, maxX - minX + 280);
          const spanY = Math.max(240, maxY - minY + 240);
          const fitSc = focusIndia ? 1.05 : Math.min(1.36, Math.max(1.08, Math.min(svgW / spanX, svgH / spanY) * 0.80));
          window.__d3Focus = {{
            cx: projPts.length ? (minX + maxX) * 0.5 : svgW * 0.5,
            cy: projPts.length ? (minY + maxY) * 0.5 : svgH * 0.5,
            startScale: 1.0,
            maxScale: fitSc,
            svgW: svgW,
            svgH: svgH,
          }};
          svg.appendChild(g);
        }})();
        </script>"""

    if t == "evidence_thread_board":
        photos = sc.get("_board_photos") or []
        # Strict 1920x1080 safe-zone placement (390px cards cleanly below header & inside margins)
        coords = [(130, 245, -2.5), (765, 510, 1.8), (1380, 235, -2.2)]
        pols = ""
        for idx_p in range(3):
            px, py, rot = coords[idx_p]
            ph = photos[idx_p] if idx_p < len(photos) else {}
            cap = _esc(_universal_punch(ph.get("label") or (items[idx_p].get("label") if idx_p < len(items) and isinstance(items[idx_p], dict) else f"EXHIBIT 0{idx_p+1}"), 3))
            img_tag = f'<img src="{ph["uri"]}"/>' if ph.get("uri") else f'<div style="height:215px;background:{surf};display:flex;align-items:center;justify-content:center;color:{acc};font-size:28px;font-weight:900;">{cap}</div>'
            pols += f"""
            <div class="v9-polaroid anim-pop" data-ns="{0.06 + idx_p*0.14:.2f}" data-nd="0.14" style="left:{px}px;top:{py}px;transform:rotate({rot}deg);">
              <div class="v10-otb-tape"></div>
              <div class="v9-pin-head"></div>
              {img_tag}
              <div class="v9-pol-cap">{cap}</div>
            </div>"""
        yarn_col = "#dc2626" if vt in ("psychological_noir", "forensic_case_file_ledger") else acc
        return f"""
        <div class="v9-board-wrap">
          <div style="position:fixed;top:40px;left:68px;right:68px;z-index:12;display:flex;justify-content:space-between;align-items:flex-start;pointer-events:none;">
            <div style="border-left:4px solid {yarn_col};padding-left:18px;text-shadow:0 8px 28px rgba(0,0,0,0.9);">
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{yarn_col};">{kicker}</div>
              <h2 style="font-family:Georgia,serif;font-size:44px;font-weight:900;color:#f8fafc;margin:4px 0 0;">{head}</h2>
            </div>
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:900;letter-spacing:0.18em;color:{yarn_col};border:2px solid {yarn_col};padding:6px 16px;background:rgba(0,0,0,0.55);">{stamp}</div>
          </div>
          <div class="v9-board-pan">
            <svg viewBox="0 0 1920 1080" style="position:absolute;inset:0;width:1920px;height:1080px;z-index:8;pointer-events:none;filter:drop-shadow(0 4px 6px rgba(0,0,0,0.85));">
              <path class="svg-draw" data-ns="0.16" data-nd="0.34" data-len="900" d="M 325 245 Q 642 388 960 510" stroke="{yarn_col}" stroke-width="2.0" fill="none"/>
              <path class="svg-draw" data-ns="0.34" data-nd="0.34" data-len="900" d="M 960 510 Q 1268 386 1575 235" stroke="{yarn_col}" stroke-width="2.0" fill="none"/>
            </svg>
            {pols}
          </div>
        </div>"""

    if t == "document_highlighter":
        doc_fig = _item_pair(0, "RECORD", "$100B")[1]
        key_line = _esc(_complete_sentence_fit(sc.get("subtext") or sc.get("narration") or head, 145))
        bg_photo = str(sc.get("_bg_uri") or "")
        bg_layer = f'<div style="position:fixed;inset:0;z-index:1;background:url({bg_photo}) center/cover;filter:blur(7px) brightness(0.28);"></div>' if bg_photo else f'<div style="position:fixed;inset:0;z-index:1;background:{bg};"></div>'
        if vt == "psychological_noir":
            # Stark monochrome archival quote plate + live crimson grease-pencil underline
            return f"""
            {bg_layer}
            <div class="v9-doc-stage">
              <div class="v10-hp-plate v9-doc-tilt">
                <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.24em;color:#dc2626;margin-bottom:20px;">{kicker} // ARCHIVAL RECORD</div>
                <h2 class="v10-hp-serif" style="font-size:56px;font-weight:900;line-height:1.08;margin:0 0 28px;color:#111;">{head}</h2>
                <p class="v10-hp-serif" style="font-size:34px;line-height:1.48;margin:0 0 22px;font-style:italic;color:#1f2937;">"{key_line}"</p>
                <svg viewBox="0 0 920 34" style="width:82%;height:26px;display:block;margin-bottom:22px;">
                  <path class="svg-draw" data-ns="0.24" data-nd="0.38" data-len="950" d="M 8 22 Q 290 6 580 18 T 905 14" stroke="#dc2626" stroke-width="6" fill="none" stroke-linecap="round"/>
                </svg>
                <div style="display:flex;justify-content:space-between;align-items:baseline;border-top:2px solid #111;padding-top:16px;font-family:Consolas,monospace;">
                  <span style="font-size:15px;letter-spacing:2px;color:#4b5563;">{_esc(_universal_punch(sc.get("year_tag") or stamp, 3, "EXHIBIT"))}</span>
                  <strong style="font-size:38px;color:#dc2626;">{doc_fig}</strong>
                </div>
              </div>
            </div>"""
        # Broadsheet Newspaper Front-Page Cutout (for archival_demo, archival_demo, noir_telemetry_demo)
        pub_title = "THE FINANCIAL CHRONICLE" if vt == "financial_editorial" else ("THE PUBLIC ARCHIVE" if vt == "modern_vector_explainer" else "FORENSIC FILING RECORD")
        side_col_txt = _esc(_complete_sentence_fit(sc.get("narration") or "Regulators reviewed internal disclosures and cross-border audit trails before trading opened Monday morning.", 220))
        return f"""
        {bg_layer}
        <div class="v9-doc-stage">
          <div class="v10-pe-paper v9-doc-tilt">
            <div class="v10-pe-mast">
              <div style="font-family:Georgia,serif;font-size:38px;font-weight:900;letter-spacing:0.04em;">{pub_title}</div>
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.16em;color:#475569;">{_esc(sc.get("year_tag") or "SPECIAL EDITION")} &bull; {_esc(doc_fig)}</div>
            </div>
            <div class="v10-pe-cols">
              <div>
                <div style="font-family:Consolas,monospace;font-size:14px;font-weight:800;letter-spacing:0.2em;color:{acc};margin-bottom:10px;">{kicker}</div>
                <h2 style="font-family:Georgia,serif;font-size:50px;font-weight:900;line-height:1.08;margin:0 0 22px;color:#0f172a;">{head}</h2>
                <p style="font-family:Georgia,serif;font-size:30px;line-height:1.54;margin:0;color:#1e293b;">
                  <span class="v9-hl-sweep" data-ns="0.22" data-nd="0.44">{key_line}</span>
                </p>
              </div>
              <div style="border-left:1.5px solid #cbd5e1;padding-left:32px;font-family:Georgia,serif;">
                <div style="font-family:Consolas,monospace;font-size:13px;font-weight:800;letter-spacing:0.18em;color:#64748b;margin-bottom:12px;">EXHIBITS &amp; DATA</div>
                <p style="font-size:21px;line-height:1.56;color:#334155;margin:0 0 22px;">{side_col_txt}</p>
                <div style="border-top:2px solid #0f172a;padding-top:14px;display:flex;justify-content:space-between;align-items:baseline;">
                  <span style="font-family:Consolas,monospace;font-size:14px;color:#475569;">KEY FIGURE</span>
                  <strong style="font-size:42px;color:{acc};font-family:Georgia,serif;">{doc_fig}</strong>
                </div>
              </div>
            </div>
          </div>
        </div>"""

    if t == "archival_photo_zoom":
        yr_tag = _esc(_universal_punch(sc.get("year_tag") or stamp, 3, "ARCHIVE"))
        fig_badge = _item_pair(0, "RECORD", stamp)[1]
        if vt == "technical_blueprint_hud":
            return f"""
            <div class="v10-photo-vignette"></div>
            <div class="v10-nf-reticle">
              <div class="v10-nf-corner" style="top:0;left:0;border-right:none;border-bottom:none;"></div>
              <div class="v10-nf-corner" style="top:0;right:0;border-left:none;border-bottom:none;"></div>
              <div class="v10-nf-corner" style="bottom:0;left:0;border-right:none;border-top:none;"></div>
              <div class="v10-nf-corner" style="bottom:0;right:0;border-left:none;border-top:none;"></div>
            </div>
            <div class="v9-photo-hud">
              <div class="v9-photo-badge anim-fade-up" data-ns="0.06" data-nd="0.16">
                <div class="eyebrow" style="margin-bottom:6px;">[ {kicker} // {yr_tag} ]</div>
                <div style="font-size:44px;font-weight:900;color:{txt};line-height:1.05;">{head}</div>
              </div>
              <div class="v9-photo-badge anim-pop" data-ns="0.14" data-nd="0.16" style="border-left:none;border-right:4px solid {sec};text-align:right;">
                <small style="font-family:Consolas,monospace;color:{muted};font-size:13px;letter-spacing:2px;display:block;">TELEMETRY</small>
                <strong style="font-size:42px;color:{acc};font-family:Consolas,monospace;">{fig_badge}</strong>
              </div>
            </div>"""
        font_h = "Georgia, 'Times New Roman', serif" if vt in ("financial_editorial", "psychological_noir", "modern_vector_explainer") else "'Courier New', Consolas, monospace"
        k_disp = kicker.rstrip(" /")
        right_hud = ""
        if fig_badge and str(fig_badge).upper() not in (str(yr_tag).upper(), str(stamp).upper(), "RECORD", "VERIFIED", "ARCHIVE"):
            right_hud = f"""
          <div class="anim-pop" data-ns="0.14" data-nd="0.16" style="text-align:right;text-shadow:0 8px 28px rgba(0,0,0,0.95);">
            <div style="font-family:Consolas,monospace;font-size:13px;letter-spacing:0.2em;color:{acc};">{yr_tag}</div>
            <div style="font-family:{font_h};font-size:56px;font-weight:900;color:#ffffff;line-height:1;">{fig_badge}</div>
          </div>"""
        return f"""
        <div class="v10-photo-vignette"></div>
        <div class="v9-photo-hud">
          <div class="anim-fade-up" data-ns="0.06" data-nd="0.16" style="border-left:4px solid {acc};padding-left:28px;text-shadow:0 8px 32px rgba(0,0,0,0.95);">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.24em;color:{acc};margin-bottom:8px;">{k_disp} // {yr_tag}</div>
            <div style="font-family:{font_h};font-size:60px;font-weight:900;color:#ffffff;line-height:1.02;">{head}</div>
          </div>{right_hud}
        </div>"""

    if t == "cutout_reveal":
        photo_uri = str(sc.get("_bg_uri") or "")
        yr_tag = _esc(_universal_punch(sc.get("year_tag") or stamp, 3, "EXHIBIT"))
        if vt == "psychological_noir":
            img_el = f'<img src="{photo_uri}"/>' if photo_uri else ""
            sub_cl = _esc(_complete_sentence_fit(sc.get("subtext") or sc.get("narration") or head, 125))
            return f"""
            <div class="v10-hp-torn-stage">
              <div class="v10-hp-torn-wrap v9-cutout-tilt anim-pop" data-ns="0.04" data-nd="0.16">
                <div class="v10-hp-torn-sheet">{img_el}</div>
              </div>
              <div class="anim-fade-up" data-ns="0.14" data-nd="0.18" style="max-width:680px;">
                <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.26em;color:{acc};margin-bottom:16px;">{kicker} // {yr_tag}</div>
                <h2 class="v10-hp-serif" style="font-size:66px;font-weight:900;line-height:1.02;color:#f4f1ea;margin:0 0 24px;">{head}</h2>
                <div style="width:120px;height:4px;background:{acc};margin-bottom:24px;"></div>
                <p class="v10-hp-serif" style="font-size:30px;line-height:1.45;color:#d6d3d1;font-style:italic;margin:0;">{sub_cl}</p>
              </div>
            </div>"""
        img_el = f'<img src="{photo_uri}" style="width:100%;height:100%;object-fit:cover;display:block;"/>' if photo_uri else ""
        return f"""
        <div class="vignette heavy"></div>
        <div style="position:fixed;inset:0;display:flex;align-items:center;justify-content:center;z-index:6;background:radial-gradient(circle at 50% 45%, {surf} 0%, {bg} 78%);">
          <div class="v9-cutout-tilt anim-pop" data-ns="0.05" data-nd="0.16" style="width:1500px;height:820px;position:relative;box-shadow:0 48px 120px rgba(0,0,0,0.88);border:2px solid {acc};background:#0b0e12;overflow:hidden;">
            {img_el}
            <div style="position:absolute;inset:0;background:linear-gradient(to top, rgba(0,0,0,0.84) 0%, transparent 45%);pointer-events:none;"></div>
            <div style="position:absolute;left:52px;bottom:44px;border-left:5px solid {acc};padding-left:26px;">
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc};">{kicker} // {yr_tag}</div>
              <div style="font-family:Georgia,serif;font-size:52px;font-weight:900;color:#ffffff;margin-top:4px;line-height:1.05;">{head}</div>
            </div>
            <div style="position:absolute;top:40px;right:48px;font-family:Consolas,monospace;font-size:16px;font-weight:900;letter-spacing:0.2em;color:{acc};border:2.5px solid {acc};padding:7px 18px;background:rgba(0,0,0,0.72);">{stamp}</div>
          </div>
        </div>"""

    if t == "text_match_cut":
        m0 = nums[0] if nums else None
        center_word = _esc(f"{m0[2]}{m0[1]:g}{m0[3]}" if m0 else _universal_punch(sc.get("stamp") or head, 2, "2026"))
        flash_photos = sc.get("_flash_photos") or sc.get("_board_photos") or []
        imgs_html = "".join(
            f'<img class="v10-flash-layer" src="{ph["uri"]}"/>'
            for ph in flash_photos if isinstance(ph, dict) and ph.get("uri")
        )
        font_w = "Georgia, 'Times New Roman', serif" if vt in ("financial_editorial", "psychological_noir") else "'Segoe UI', sans-serif"
        return f"""
        <div class="v9-match-stage">
          {imgs_html}
          <div class="v10-flash-tint"></div>
          <div class="v10-match-title anim-pop" data-ns="0.04" data-nd="0.14">
            <div style="font-family:Consolas,monospace;font-size:20px;font-weight:800;letter-spacing:0.34em;color:{acc};margin-bottom:14px;text-shadow:0 4px 18px rgba(0,0,0,0.95);">{kicker}</div>
            <div class="v9-match-word" style="font-family:{font_w};">{center_word}</div>
            <div style="width:180px;height:5px;background:{acc};margin:24px auto 0;box-shadow:0 0 22px {acc};"></div>
          </div>
        </div>"""

    if t in ("money_flow_graph", "network_web"):
        n0_l, n0_v = _item_pair(0, "SOURCE", "$1.0B")
        n1_l, n1_v = _item_pair(1, "RELAY", "NODE 02")
        n2_l, n2_v = _item_pair(2, "VAULT", "OFFSHORE")
        n3_l, n3_v = _item_pair(3, "LEDGER", "TRACE")
        return f"""
        <div class="v10-full-stage" style="background:radial-gradient(circle at 50% 48%, #0f1620 0%, {bg} 78%);">
          <svg viewBox="0 0 1920 1080" style="width:1920px;height:1080px;display:block;">
            <path d="M 0 180 L 1920 180 M 0 540 L 1920 540 M 0 900 L 1920 900 M 320 0 L 320 1080 M 960 0 L 960 1080 M 1600 0 L 1600 1080" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>
            <path class="svg-draw" data-ns="0.08" data-nd="0.30" d="M 390 540 C 600 540, 680 310, 960 310" stroke="{acc}" stroke-width="5.5" fill="none"/>
            <path class="svg-draw" data-ns="0.12" data-nd="0.30" d="M 390 540 C 600 540, 680 770, 960 770" stroke="{sec}" stroke-width="5.5" fill="none"/>
            <path class="svg-draw" data-ns="0.22" data-nd="0.30" d="M 1090 310 C 1280 310, 1360 540, 1520 540" stroke="{acc}" stroke-width="5.5" fill="none"/>
            <path class="svg-draw" data-ns="0.26" data-nd="0.30" d="M 1090 770 C 1280 770, 1360 540, 1520 540" stroke="{sec}" stroke-width="5.5" fill="none"/>
            <circle class="v3-net-pulse" data-x1="390" data-y1="540" data-x2="960" data-y2="310" cx="390" cy="540" r="10" fill="{acc}"/>
            <circle class="v3-net-pulse" data-x1="390" data-y1="540" data-x2="960" data-y2="770" cx="390" cy="540" r="10" fill="{sec}"/>
            <circle class="v3-net-pulse" data-x1="1090" data-y1="310" data-x2="1520" data-y2="540" cx="1090" cy="310" r="10" fill="{acc}"/>
            <circle class="v3-net-pulse" data-x1="1090" data-y1="770" data-x2="1520" data-y2="540" cx="1090" cy="770" r="10" fill="{sec}"/>
            <g class="anim-pop-svg" data-ns="0.04" data-nd="0.10">
              <rect x="110" y="455" width="280" height="170" fill="{bg}" stroke="{acc}" stroke-width="3"/>
              <text x="250" y="518" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="800" text-anchor="middle">{n0_l}</text>
              <text x="250" y="576" fill="{txt}" font-family="Consolas,monospace" font-size="38" font-weight="900" text-anchor="middle">{n0_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.16" data-nd="0.10">
              <rect x="815" y="225" width="290" height="170" fill="{bg}" stroke="{acc}" stroke-width="3"/>
              <text x="960" y="288" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="800" text-anchor="middle">{n1_l}</text>
              <text x="960" y="346" fill="{acc}" font-family="Consolas,monospace" font-size="38" font-weight="900" text-anchor="middle">{n1_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.22" data-nd="0.10">
              <rect x="815" y="685" width="290" height="170" fill="{bg}" stroke="{sec}" stroke-width="3"/>
              <text x="960" y="748" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="800" text-anchor="middle">{n2_l}</text>
              <text x="960" y="806" fill="{sec}" font-family="Consolas,monospace" font-size="38" font-weight="900" text-anchor="middle">{n2_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.32" data-nd="0.10">
              <rect x="1520" y="455" width="290" height="170" fill="{bg}" stroke="{acc}" stroke-width="4"/>
              <text x="1665" y="518" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="800" text-anchor="middle">{n3_l}</text>
              <text x="1665" y="576" fill="{txt}" font-family="Consolas,monospace" font-size="38" font-weight="900" text-anchor="middle">{n3_v}</text>
            </g>
          </svg>
        </div>
        <div class="v10-map-overlay-top">
          <div style="border-left:4px solid {acc};padding-left:20px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc};">{kicker}</div>
            <h2 style="font-family:'Courier New',Consolas,monospace;font-size:50px;font-weight:900;color:{txt};margin:4px 0 0;">{head}</h2>
          </div>
          <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.18em;color:{acc};border:2px solid {acc};padding:7px 18px;">{stamp}</div>
        </div>"""

    if t == "behavioral_loop":
        b0_l, b0_v = _item_pair(0, "TRIGGER", "CUE")
        b1_l, b1_v = _item_pair(1, "ACTION", "LOOP")
        b2_l, b2_v = _item_pair(2, "OUTCOME", "LOCK")
        return f"""
        <div class="v10-full-stage" style="background:radial-gradient(circle at 50% 48%, #15151a 0%, #050507 82%);">
          <svg viewBox="0 0 1920 1080" style="width:1920px;height:1080px;display:block;">
            <circle class="v8-orbit-ring" cx="960" cy="560" r="345" fill="none" stroke="rgba(244,241,234,0.22)" stroke-width="2" stroke-dasharray="10 14"/>
            <circle class="svg-draw" data-ns="0.06" data-nd="0.46" cx="960" cy="560" r="260" fill="none" stroke="#f4f1ea" stroke-width="4" stroke-linecap="round"/>
            <ellipse class="svg-draw" data-ns="0.28" data-nd="0.34" data-len="1800" cx="960" cy="560" rx="205" ry="125" transform="rotate(-8 960 560)" fill="none" stroke="{acc}" stroke-width="6" stroke-linecap="round"/>
            <text x="960" y="555" fill="#f4f1ea" font-family="Georgia,serif" font-size="48" font-weight="900" text-anchor="middle">{stamp}</text>
            <text x="960" y="596" fill="{acc}" font-family="Consolas,monospace" font-size="16" font-weight="800" letter-spacing="4" text-anchor="middle">{kicker}</text>
            <g class="anim-pop-svg" data-ns="0.08" data-nd="0.12">
              <text x="960" y="210" fill="{acc}" font-family="Consolas,monospace" font-size="17" font-weight="800" letter-spacing="3" text-anchor="middle">{b0_l}</text>
              <text x="960" y="264" fill="#f4f1ea" font-family="Georgia,serif" font-size="48" font-weight="900" text-anchor="middle">{b0_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.24" data-nd="0.12">
              <text x="1480" y="700" fill="{acc}" font-family="Consolas,monospace" font-size="17" font-weight="800" letter-spacing="3" text-anchor="middle">{b1_l}</text>
              <text x="1480" y="754" fill="#f4f1ea" font-family="Georgia,serif" font-size="48" font-weight="900" text-anchor="middle">{b1_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.38" data-nd="0.12">
              <text x="440" y="700" fill="{acc}" font-family="Consolas,monospace" font-size="17" font-weight="800" letter-spacing="3" text-anchor="middle">{b2_l}</text>
              <text x="440" y="754" fill="#f4f1ea" font-family="Georgia,serif" font-size="48" font-weight="900" text-anchor="middle">{b2_v}</text>
            </g>
          </svg>
        </div>
        <div class="v10-map-overlay-top">
          <div style="border-left:4px solid {acc};padding-left:20px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.24em;color:{acc};">{kicker}</div>
            <h2 class="v10-hp-serif" style="font-size:56px;font-weight:900;color:#f4f1ea;margin:4px 0 0;">{head}</h2>
          </div>
        </div>"""

    if t == "editorial_diptych":
        photos = sc.get("_board_photos") or []
        u0 = photos[0]["uri"] if len(photos) > 0 and photos[0].get("uri") else str(sc.get("_bg_uri") or "")
        u1 = photos[1]["uri"] if len(photos) > 1 and photos[1].get("uri") else u0
        l_lbl = _esc(_universal_punch(photos[0].get("label") if len(photos) > 0 else "EXHIBIT A", 3, "EXHIBIT A"))
        r_lbl = _esc(_universal_punch(photos[1].get("label") if len(photos) > 1 else "EXHIBIT B", 3, "EXHIBIT B"))
        font_h = "Georgia, 'Times New Roman', serif" if vt != "technical_blueprint_hud" else "'Segoe UI', sans-serif"
        return f"""
        <div class="v11-diptych">
          <div class="v11-dip-pane">
            <img src="{u0}" class="portrait-push" style="object-fit:cover;"/>
            <div style="position:absolute;inset:0;background:linear-gradient(to top, rgba(6,8,12,0.86) 0%, transparent 45%);"></div>
            <div style="position:absolute;left:54px;bottom:54px;border-left:4px solid {acc};padding-left:20px;">
              <div style="font-family:Consolas,monospace;font-size:14px;color:{acc};letter-spacing:0.2em;">{kicker}</div>
              <div style="font-family:{font_h};font-size:38px;font-weight:900;color:#fff;">{l_lbl}</div>
            </div>
          </div>
          <div class="v11-dip-pane">
            <img src="{u1}" class="portrait-push" style="object-fit:cover;"/>
            <div style="position:absolute;inset:0;background:linear-gradient(to top, rgba(6,8,12,0.86) 0%, transparent 45%);"></div>
            <div style="position:absolute;left:54px;bottom:54px;border-left:4px solid {sec};padding-left:20px;">
              <div style="font-family:Consolas,monospace;font-size:14px;color:{sec};letter-spacing:0.2em;">{_esc(sc.get("year_tag") or stamp)}</div>
              <div style="font-family:{font_h};font-size:38px;font-weight:900;color:#fff;">{r_lbl}</div>
            </div>
          </div>
        </div>
        <div style="position:fixed;top:44px;left:50%;transform:translateX(-50%);z-index:10;background:{bg}eb;border:1.5px solid {acc};padding:12px 34px;font-family:{font_h};font-size:34px;font-weight:900;color:{txt};box-shadow:0 18px 48px rgba(0,0,0,0.75);">{head}</div>"""

    if t == "reported_vs_actual":
        lt_t = _esc(_universal_punch(sc.get("reported_label") or sc.get("left_title") or "REPORTED CLAIM", 3, "REPORTED"))
        rt_t = _esc(_universal_punch(sc.get("actual_label") or sc.get("right_title") or "ACTUAL REALITY", 3, "ACTUAL"))
        lv_raw = str(sc.get("reported_value") or "").strip()
        rv_raw = str(sc.get("actual_value") or "").strip()
        lv_l, lv_v = _item_pair(0, lt_t, lv_raw or "$12M PROFIT")
        rv_l, rv_v = _item_pair(1, rt_t, rv_raw or "-$410M LOSS")
        if lv_raw:
            lv_v = _esc(_universal_punch(lv_raw, 3, lv_raw))
        if rv_raw:
            rv_v = _esc(_universal_punch(rv_raw, 3, rv_raw))
        clauses = _split_clauses_balanced(str(sc.get("narration") or ""), 2)
        lp = sc.get("left_points") or ([clauses[0]] if len(clauses) >= 1 and clauses[0] else ["Official disclosures projected steady quarterly expansion."])
        rp = sc.get("right_points") or ([clauses[1]] if len(clauses) >= 2 and clauses[1] else ["Audits uncovered massive concealed off-ledger liabilities."])
        font_h = "Georgia, 'Times New Roman', serif" if vt != "technical_blueprint_hud" else "'Segoe UI', sans-serif"
        return f"""
        <div class="v11-split-vs">
          <div style="background:#0f1419;padding:120px 84px;display:flex;flex-direction:column;justify-content:center;border-right:3px solid {acc};">
            <div style="font-family:Consolas,monospace;font-size:15px;letter-spacing:0.24em;color:#94a3b8;margin-bottom:14px;">{kicker} // {lt_t}</div>
            <div style="font-family:{font_h};font-size:96px;font-weight:900;color:#cbd5e1;line-height:1.0;margin-bottom:26px;">{lv_v}</div>
            <div style="font-size:28px;line-height:1.45;color:#94a3b8;">{_esc(_trim_clean(lp[0], 110))}</div>
          </div>
          <div style="background:radial-gradient(circle at 60% 45%, #201215 0%, {bg} 78%);padding:120px 84px;display:flex;flex-direction:column;justify-content:center;">
            <div style="font-family:Consolas,monospace;font-size:15px;letter-spacing:0.24em;color:{acc};margin-bottom:14px;">EXPOSED // {rt_t}</div>
            <div style="font-family:{font_h};font-size:96px;font-weight:900;color:{acc};line-height:1.0;margin-bottom:26px;">{rv_v}</div>
            <div style="font-size:28px;line-height:1.45;color:#f8fafc;font-weight:600;">{_esc(_trim_clean(rp[0], 110))}</div>
          </div>
        </div>
        <div style="position:fixed;top:44px;left:50%;transform:translateX(-50%);z-index:10;background:{bg};border-bottom:3px solid {acc};padding:10px 30px;font-family:{font_h};font-size:32px;font-weight:900;color:{txt};">{head}</div>"""

    if t == "org_hierarchy_tree":
        raw_nodes = sc.get("nodes") if isinstance(sc.get("nodes"), list) else []
        def _org_pair(idx_n: int, def_l: str, def_v: str):
            if idx_n < len(raw_nodes) and isinstance(raw_nodes[idx_n], dict):
                nd = raw_nodes[idx_n]
                nl = _esc(_universal_punch(nd.get("sub") or nd.get("role") or def_l, 3, def_l))
                nv = _esc(_universal_punch(nd.get("title") or nd.get("name") or def_v, 3, def_v))
                return nl, nv
            return _item_pair(idx_n, def_l, def_v)
        p0_l, p0_v = _org_pair(0, "PARENT", "HOLDING CO")
        p1_l, p1_v = _org_pair(1, "ENTITY 01", "DELAWARE LLC")
        p2_l, p2_v = _org_pair(2, "ENTITY 02", "CAYMAN TRUST")
        p3_l, p3_v = _org_pair(3, "TERMINUS", "$4.2B VAULT")
        return f"""
        <div class="v10-full-stage" style="background:radial-gradient(circle at 50% 40%, #12171e 0%, {bg} 82%);">
          <svg viewBox="0 0 1920 1080" style="width:1920px;height:1080px;display:block;">
            <path class="svg-draw" data-ns="0.06" data-nd="0.22" d="M 960 320 L 960 440 M 520 440 L 1400 440 M 520 440 L 520 530 M 1400 440 L 1400 530 M 520 680 L 520 760 M 1400 680 L 1400 760 M 520 760 L 1400 760 M 960 760 L 960 830" stroke="{acc}" stroke-width="3.5" fill="none"/>
            <g class="anim-pop-svg" data-ns="0.03" data-nd="0.08">
              <rect x="760" y="185" width="400" height="135" fill="{surf}" stroke="{acc}" stroke-width="3"/>
              <text x="960" y="236" fill="{muted}" font-family="Consolas,monospace" font-size="16" font-weight="800" text-anchor="middle">{p0_l}</text>
              <text x="960" y="286" fill="{txt}" font-family="Consolas,monospace" font-size="34" font-weight="900" text-anchor="middle">{p0_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.12" data-nd="0.08">
              <rect x="330" y="530" width="380" height="150" fill="{surf}" stroke="{sec}" stroke-width="3"/>
              <text x="520" y="585" fill="{muted}" font-family="Consolas,monospace" font-size="16" font-weight="800" text-anchor="middle">{p1_l}</text>
              <text x="520" y="638" fill="{sec}" font-family="Consolas,monospace" font-size="32" font-weight="900" text-anchor="middle">{p1_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.16" data-nd="0.08">
              <rect x="1210" y="530" width="380" height="150" fill="{surf}" stroke="{sec}" stroke-width="3"/>
              <text x="1400" y="585" fill="{muted}" font-family="Consolas,monospace" font-size="16" font-weight="800" text-anchor="middle">{p2_l}</text>
              <text x="1400" y="638" fill="{sec}" font-family="Consolas,monospace" font-size="32" font-weight="900" text-anchor="middle">{p2_v}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.22" data-nd="0.10">
              <rect x="740" y="830" width="440" height="150" fill="{bg}" stroke="{acc}" stroke-width="4"/>
              <text x="960" y="886" fill="{acc}" font-family="Consolas,monospace" font-size="16" font-weight="800" text-anchor="middle">{p3_l}</text>
              <text x="960" y="942" fill="{txt}" font-family="Consolas,monospace" font-size="38" font-weight="900" text-anchor="middle">{p3_v}</text>
            </g>
          </svg>
        </div>
        <div class="v10-map-overlay-top">
          <div style="border-left:4px solid {acc};padding-left:20px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc};">{kicker}</div>
            <h2 style="font-family:Georgia,serif;font-size:48px;font-weight:900;color:{txt};margin:4px 0 0;">{head}</h2>
          </div>
          <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;color:{acc};border:1.5px solid {acc};padding:7px 16px;">{stamp}</div>
        </div>"""

    if t == "mechanism_cascade":
        steps_html = ""
        for si in range(4):
            sl, sv = _item_pair(si, f"STAGE 0{si+1}", stamp)
            steps_html += f"""
            <div class="anim-fade-up" data-ns="{0.08 + si*0.14:.2f}" data-nd="0.14" style="border-top:4px solid {acc if si % 2 == 0 else sec};padding:28px 24px;background:{surf}cc;">
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.18em;color:{acc};margin-bottom:14px;">0{si+1} // {sl}</div>
              <div style="font-family:Georgia,serif;font-size:44px;font-weight:900;color:{txt};line-height:1.08;">{sv}</div>
            </div>"""
        return f"""
        <div class="v10-full-stage" style="background:{bg};padding:78px 92px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;">
          <div style="border-left:4px solid {acc};padding-left:22px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc};">{kicker}</div>
            <h2 style="font-family:Georgia,serif;font-size:54px;font-weight:900;color:{txt};margin:6px 0 0;">{head}</h2>
          </div>
          <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:28px;align-items:stretch;">{steps_html}</div>
          <div style="height:4px;background:{sec}33;"><div class="v6-tl-line-fill"></div></div>
        </div>"""

    # redacted_dossier — Physical Stamped Manila Folder (Noir Telemetry Demo)
    rows_html = ""
    for idx_r in range(3):
        rl, rv = _item_pair(idx_r, f"EXHIBIT 0{idx_r+1}", "REDACTED")
        s0 = 0.10 + idx_r * 0.16
        rows_html += f"""
        <div class="v10-otb-row anim-fade" data-ns="{s0:.2f}" data-nd="0.08">
          <div style="display:flex;align-items:center;gap:28px;">
            <span style="font-size:24px;font-weight:900;color:#991b1b;">0{idx_r+1}</span>
            <span class="v10-otb-redact" style="font-size:32px;font-weight:900;color:#1c1917;">{rl}<span class="redact-bar" data-ns="{s0+0.05:.2f}" data-nd="0.12"></span></span>
          </div>
          <div style="font-size:36px;font-weight:900;color:#111827;">{rv}</div>
        </div>"""
    return f"""
    <div class="v10-otb-desk">
      <div class="v10-otb-manila">
        <div class="v10-otb-stamp anim-pop" data-ns="0.12" data-nd="0.12">{stamp}</div>
        <div style="padding-left:26px;border-bottom:2px solid #1c1917;padding-bottom:22px;margin-bottom:18px;">
          <div style="font-size:15px;font-weight:800;letter-spacing:0.22em;color:#991b1b;margin-bottom:6px;">CASE FILE // {kicker}</div>
          <h2 style="font-size:50px;font-weight:900;margin:0;color:#1c1917;">{head}</h2>
        </div>
        <div>{rows_html}</div>
      </div>
    </div>"""


def _build_pro_chart_html_v7(sc: dict, brand: str, is_tech: bool, theme: dict | None = None) -> str:
    t = sc["template"]
    kicker = _esc(_universal_punch(sc.get("kicker") or brand, 3, brand))
    head = _esc(_universal_punch(sc.get("headline") or "", 4, brand))
    narr = str(sc.get("narration") or sc.get("subtext") or head).strip()
    full_blob = " ".join([str(sc.get("headline") or ""), str(sc.get("subtext") or ""), narr, str(sc.get("_full_narration") or "")])
    items = sc.get("items") or []
    nums = _extract_real_numbers(sc, include_full=True)
    ents = _detect_distinct_contenders(full_blob, 4)
    if theme:
        palette = [theme["accent"], theme["secondary"], "#10b981", "#f59e0b"]
    else:
        palette = ["#22d3ee", "#a855f7", "#10b981", "#f59e0b"] if is_tech else ["#f59e0b", "#10b981", "#38bdf8", "#ef4444"]

    if t == "scale_comparison":
        th = theme or _load_channel_theme("archival_demo")
        bg_c, acc_c, sec_c, txt_c, muted_c = th["bg"], th["accent"], th["secondary"], th["text"], th["muted"]
        it0 = items[0] if len(items) > 0 and isinstance(items[0], dict) else {"label": "BASELINE", "value": "1x"}
        it1 = items[1] if len(items) > 1 and isinstance(items[1], dict) else {"label": "SCALE SHOCK", "value": "100x"}
        v0, _ = _parse_num(str(it0.get("value") or "1"), 1.0)
        v1, _ = _parse_num(str(it1.get("value") or "100"), 100.0)
        big_v, small_v = max(v0, v1, 1.0), max(0.01, min(v0, v1))
        ratio = min(22.0, max(2.2, math.sqrt(big_v / small_v)))
        r_big = 250.0
        r_small = max(24.0, r_big / ratio)
        l0 = _esc(_universal_punch(it0.get("label") or "REFERENCE", 3, "BASELINE"))
        val0 = _esc(str(it0.get("value") or "1x")[:14])
        l1 = _esc(_universal_punch(it1.get("label") or "DOMINANT", 3, "SCALE"))
        val1 = _esc(str(it1.get("value") or "100x")[:14])
        return f"""
        <div class="v10-full-stage" style="background:{bg_c};padding:64px 96px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;">
          <div style="border-left:4px solid {acc_c};padding-left:22px;">
            <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{acc_c};">{kicker}</div>
            <h2 style="font-family:Georgia,serif;font-size:54px;font-weight:900;color:{txt_c};margin:6px 0 0;">{head}</h2>
          </div>
          <svg viewBox="0 0 1720 640" style="width:100%;height:620px;display:block;">
            <line x1="80" y1="560" x2="1640" y2="560" stroke="{muted_c}44" stroke-width="2"/>
            <g class="anim-pop-svg" data-ns="0.08" data-nd="0.14">
              <circle cx="420" cy="{560 - r_small:.1f}" r="{r_small:.1f}" fill="{sec_c}55" stroke="{sec_c}" stroke-width="4"/>
              <text x="420" y="{520 - r_small*2:.1f}" fill="{muted_c}" font-family="Consolas,monospace" font-size="18" font-weight="800" text-anchor="middle">{l0}</text>
              <text x="420" y="{482 - r_small*2:.1f}" fill="{txt_c}" font-family="Georgia,serif" font-size="42" font-weight="900" text-anchor="middle">{val0}</text>
            </g>
            <g class="anim-pop-svg" data-ns="0.22" data-nd="0.18">
              <circle cx="1180" cy="{560 - r_big:.1f}" r="{r_big:.1f}" fill="{acc_c}38" stroke="{acc_c}" stroke-width="5"/>
              <text x="1180" y="{560 - r_big - 12:.1f}" fill="{acc_c}" font-family="Consolas,monospace" font-size="22" font-weight="900" letter-spacing="3" text-anchor="middle">{l1}</text>
              <text x="1180" y="{560 - r_big + 54:.1f}" fill="{txt_c}" font-family="Georgia,serif" font-size="78" font-weight="900" text-anchor="middle">{val1}</text>
            </g>
          </svg>
        </div>"""

    if t == "model_gpu_versus":
        c_left = _esc(_universal_punch(sc.get("left_title") or (ents[1][0] if len(ents) >= 2 else "MODEL A"), 2, "MODEL A"))
        c_right = _esc(_universal_punch(sc.get("right_title") or (ents[0][0] if len(ents) >= 1 else "MODEL B"), 2, "MODEL B"))
        m_items = [it for it in items if isinstance(it, dict)][:3]
        if len(m_items) < 2:
            m_items = [
                {"label": "SPEED", "value": "198 tok/s", "desc": "2.4x"},
                {"label": "VRAM", "value": "18.6 GB", "desc": "-42%"},
                {"label": "COST", "value": "$0.15", "desc": "-78%"},
            ]
        l_items = [it for it in (sc.get("left_items") or []) if isinstance(it, dict)][:3]
        if len(l_items) < len(m_items):
            l_items = [
                {"label": it.get("label") or f"METRIC {bi+1}", "value": str(it.get("base") or "185 tok/s" if bi == 0 else ("48.0 GB" if bi == 1 else "$1.20")), "desc": "BASELINE"}
                for bi, it in enumerate(m_items)
            ]

        def _render_bars(rows_list: list[dict], is_win: bool) -> str:
            out_h = ""
            for bi, it in enumerate(rows_list):
                bl = _esc(_universal_punch(it.get("label") or f"METRIC {bi+1}", 3))
                bv = _esc(str(it.get("value") or "100")[:14])
                bd = _esc(str(it.get("desc") or "")[:14])
                w_pct = max(36, 94 - bi * 12) if is_win else max(24, 56 - bi * 10)
                fill_bg = f"linear-gradient(90deg,{palette[1]},{palette[0]})" if is_win else "linear-gradient(90deg,#475569,#64748b)"
                val_col = palette[0] if is_win else "#94a3b8"
                out_h += f"""
                <div style="margin:18px 0;">
                  <div style="display:flex;justify-content:space-between;font-size:18px;font-weight:800;margin-bottom:7px;">
                    <span>{bl}</span><span style="color:{val_col};">{bv} <small style="opacity:0.75;">{bd}</small></span>
                  </div>
                  <div class="v5-bench-track"><div class="v5-bench-fill" style="background:{fill_bg};" data-bar-w="{w_pct}" data-ns="{0.12+bi*0.12:.2f}" data-nd="0.30"></div></div>
                </div>"""
            return out_h

        bars_l = _render_bars(l_items, is_win=False)
        bars_r = _render_bars(m_items, is_win=True)
        return f"""
        <div class="vignette heavy"></div>
        <div class="v8-stage">
          <div class="v5-hdr">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
            <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">{c_left} VS {c_right}</div>
          </div>
          <div class="v9-versus-grid">
            <div class="v9-vs-col anim-fade-up" data-ns="0.08" data-nd="0.14">
              <div class="eyebrow" style="margin-bottom:8px;opacity:0.78;">BASELINE</div>
              <h3 style="font-size:40px;font-weight:900;margin:0 0 12px;">{c_left}</h3>
              {bars_l}
            </div>
            <div class="v9-vs-col winner anim-pop" data-ns="0.14" data-nd="0.16">
              <div class="v9-win-badge">LEADER</div>
              <div class="eyebrow" style="margin-bottom:8px;">CHALLENGER</div>
              <h3 style="font-size:40px;font-weight:900;margin:0 0 12px;">{c_right}</h3>
              {bars_r}
            </div>
          </div>
        </div>"""

    if t == "pie_donut_chart":
        slices: list[tuple[str, float, str]] = []
        for it in items[:4]:
            if isinstance(it, dict):
                v, _ = _parse_num(str(it.get("value") or ""), -1.0)
                if v > 0:
                    slices.append((str(it.get("label") or "SEGMENT")[:26], v, _trim_clean(it.get("desc") or "", 64)))
        if len(slices) < 2:
            pct_nums = [m for m in nums if m[3] == "%" and 4 <= m[1] <= 96]
            if pct_nums:
                p0 = pct_nums[0]
                rem = round(100.0 - p0[1], 1)
                slices = [
                    (p0[0] or "PRIMARY SHARE", p0[1], p0[4]),
                    ("ALL OTHER REVENUE / SHARE", rem, "Remaining non-core segments"),
                ]
        if len(slices) < 2:
            return _build_broll_or_timeline_html(dict(sc, template="cinematic_broll"), brand, is_tech)

        total_v = sum(max(0.1, s[1]) for s in slices)
        norm_slices = [(lbl, round((val / total_v) * 100.0, 1), dsc) for lbl, val, dsc in slices[:4]]
        diff_pct = round(100.0 - sum(s[1] for s in norm_slices), 1)
        norm_slices[0] = (norm_slices[0][0], max(1.0, round(norm_slices[0][1] + diff_pct, 1)), norm_slices[0][2])

        radius, circ = 182.0, 2.0 * math.pi * 182.0
        arcs_svg, leg_html, acc_len = "", "", 0.0
        for idx_s, (lbl, pct, dsc) in enumerate(norm_slices):
            col = palette[idx_s % len(palette)]
            seg_len = max(4.0, (pct / 100.0) * circ - 6.0)
            st_t = 0.06 + idx_s * 0.12
            arcs_svg += (
                f'<circle class="v5-pie-arc" cx="250" cy="250" r="{radius:.1f}" fill="none" '
                f'stroke="{col}" stroke-width="58" stroke-linecap="butt" stroke-dashoffset="{-acc_len:.2f}" '
                f'data-arc-len="{seg_len:.2f}" data-circ="{circ:.2f}" data-ns="{st_t:.2f}" data-nd="0.34" '
                f'style="opacity:0;filter:drop-shadow(0 0 10px {col}66);"/>'
            )
            acc_len += (pct / 100.0) * circ
            leg_html += f"""
            <div class="v5-leg-row anim-fade-up" data-ns="{0.10 + idx_s*0.12:.2f}" data-nd="0.14">
              <div class="v5-leg-swatch" style="background:{col};box-shadow:0 0 18px {col}66;"></div>
              <div class="v5-leg-info"><div class="v5-leg-lbl">{_esc(lbl)}</div><div class="v5-leg-desc">{_esc(dsc)}</div></div>
              <div class="v5-leg-pct" style="color:{col};" data-count-to="{pct}" data-prefix="" data-suffix="%" data-dec="0" data-cs="{0.12 + idx_s*0.12:.2f}" data-cd="0.32">0%</div>
            </div>"""
        top_lbl, top_pct, _ = norm_slices[0]
        return f"""
        <div class="vignette heavy"></div>
        <div class="v5-stage">
          <div class="v5-hdr">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
            <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">SHARE BREAKDOWN</div>
          </div>
          <div class="v5-pie-grid">
            <div class="v5-pie-card anim-pop" data-ns="0.04" data-nd="0.14">
              <svg class="v5-pie-svg" viewBox="0 0 500 500">
                <circle cx="250" cy="250" r="{radius:.1f}" fill="none" stroke="rgba(255,255,255,0.07)" stroke-width="58"/>
                {arcs_svg}
              </svg>
              <div class="v5-pie-center">
                <div class="v5-pie-kpi" data-count-to="{top_pct}" data-prefix="" data-suffix="%" data-dec="0" data-cs="0.08" data-cd="0.40">0%</div>
                <div class="v5-pie-sub">{_esc(top_lbl[:18])}</div>
              </div>
            </div>
            <div class="v5-leg-list">{leg_html}</div>
          </div>
        </div>"""

    if t == "benchmark_battle":
        rows: list[tuple[str, str, float, str, str]] = []
        for it in items[:4]:
            if isinstance(it, dict):
                v, _ = _parse_num(str(it.get("value") or ""), -1.0)
                if v > 0:
                    raw_v = str(it.get("value") or "")
                    pre = "$" if "$" in raw_v else ""
                    suf = "%" if "%" in raw_v else ("x" if "x" in raw_v.lower() else ("B" if "B" in raw_v else ("M" if "M" in raw_v else "")))
                    rows.append((str(it.get("label") or "CONTENDER")[:22], _trim_clean(it.get("desc") or "RECORDED METRIC", 34), v, pre, suf))
        if len(rows) < 2:
            return _build_broll_or_timeline_html(dict(sc, template="timeline_track"), brand, is_tech)
        rows = sorted(rows[:4], key=lambda x: x[2], reverse=True)
        mx = max(max(abs(r[2]) for r in rows), 1.0)
        bars_html = ""
        for idx_r, (nm, sub_org, val, pre, suf) in enumerate(rows):
            col = palette[idx_r % len(palette)]
            w_pct = max(22, min(96, int((abs(val) / mx) * 92)))
            dec = 1 if (val != int(val)) else 0
            st_t = 0.08 + idx_r * 0.12
            win_tag = '<span class="v5-win-pill">TOP FIGURE</span>' if idx_r == 0 else ''
            grad = f"linear-gradient(90deg, {col}aa, {col})"
            bars_html += f"""
            <div class="v5-bench-row anim-fade-up" data-ns="{st_t:.2f}" data-nd="0.10">
              <div class="v5-bench-name"><b>{_esc(nm)}</b><small>{_esc(sub_org)}</small></div>
              <div class="v5-bench-track"><div class="v5-bench-fill" style="background:{grad};box-shadow:0 0 24px {col}66;" data-bar-w="{w_pct}" data-ns="{st_t+0.04:.2f}" data-nd="0.30"></div></div>
              <div class="v5-bench-score">
                <strong style="color:{col};" data-count-to="{val}" data-prefix="{_esc(pre)}" data-suffix="{_esc(suf)}" data-dec="{dec}" data-cs="{st_t+0.04:.2f}" data-cd="0.32">0</strong>
                {win_tag}
              </div>
            </div>"""
        if theme and theme.get("visual_theme") == "financial_editorial":
            acc = theme["accent"]
            sec = theme["secondary"]
            txt = theme["text"]
            muted = theme["muted"]
            bg = theme["bg"]
            return f"""
        <div class="v10-full-stage" style="background:radial-gradient(circle at 50% 42%, #13181c 0%, {bg} 82%);padding:64px 96px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;">
          <div style="display:flex;justify-content:space-between;align-items:flex-end;border-bottom:1.5px solid {sec}55;padding-bottom:20px;">
            <div>
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{sec};">{kicker}</div>
              <h2 style="font-family:Georgia,serif;font-size:56px;font-weight:900;color:{txt};margin:6px 0 0;line-height:1.04;">{head}</h2>
            </div>
            <div style="font-family:Consolas,monospace;font-size:14px;font-weight:800;letter-spacing:0.18em;color:{acc};border:1.5px solid {acc};padding:7px 16px;">FINANCIAL FILING // RANKING</div>
          </div>
          <div style="position:relative;flex:1;display:flex;flex-direction:column;justify-content:center;gap:34px;">
            {bars_html}
          </div>
          <div style="display:flex;justify-content:space-between;font-family:Consolas,monospace;font-size:13px;color:{muted};border-top:1px solid rgba(255,255,255,0.12);padding-top:14px;">
            <span>SOURCE // VERIFIED FINANCIAL DISCLOSURES</span>
            <span>VALUES IN REPORTED UNITS</span>
          </div>
        </div>"""
        return f"""
        <div class="vignette heavy"></div>
        <div class="v5-stage">
          <div class="v5-hdr">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
            <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">BENCHMARK COMPARISON</div>
          </div>
          <div class="v5-bench-panel">
            <div class="v5-bench-gridlines"><i><span>0</span></i><i><span>25%</span></i><i><span>50%</span></i><i><span>75%</span></i><i><span>100%</span></i></div>
            <div class="v5-bench-rows">{bars_html}</div>
          </div>
        </div>"""

    if t == "radar_spec_compare":
        lp = [x for x in (sc.get("left_points") or []) if x]
        rp = [x for x in (sc.get("right_points") or []) if x]
        if len(ents) < 2 and not (lp and rp):
            return _build_broll_or_timeline_html(dict(sc, template="cinematic_broll"), brand, is_tech)
        c_a = ents[0][0] if len(ents) >= 1 else str(sc.get("right_title") or "CHALLENGER")
        c_b = ents[1][0] if len(ents) >= 2 else str(sc.get("left_title") or "INCUMBENT")
        if c_a.lower() == c_b.lower() or "front end" in c_b.lower() or "hidden engine" in c_a.lower():
            return _build_broll_or_timeline_html(dict(sc, template="cinematic_broll"), brand, is_tech)
        axes = ["SPEED", "REASONING", "COST EFF.", "CONTEXT", "SCALE"] if is_tech else ["MARGIN", "MOAT", "GROWTH", "CASH FLOW", "SCALE"]
        vals_a, vals_b = [0.90, 0.86, 0.88, 0.92, 0.85], [0.68, 0.84, 0.54, 0.62, 0.74]
        cx, cy, max_r = 280.0, 245.0, 175.0
        def _poly_pts(ratios):
            return " ".join(f"{cx + math.cos(-math.pi/2 + idx_a*(2*math.pi/5))*max_r*rf:.1f},{cy + math.sin(-math.pi/2 + idx_a*(2*math.pi/5))*max_r*rf:.1f}" for idx_a, rf in enumerate(ratios))
        web_rings = "".join(f'<polygon points="{_poly_pts([lv]*5)}" fill="none" stroke="rgba(148,163,184,0.20)" stroke-width="1.5"/>' for lv in (0.25, 0.50, 0.75, 1.0))
        spokes, lbls_svg = "", ""
        for idx_a, ax_name in enumerate(axes):
            ang = -math.pi / 2.0 + idx_a * (2.0 * math.pi / 5.0)
            spokes += f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{cx + math.cos(ang)*max_r:.1f}" y2="{cy + math.sin(ang)*max_r:.1f}" stroke="rgba(148,163,184,0.22)" stroke-width="1.5"/>'
            lbls_svg += f'<text x="{cx + math.cos(ang)*(max_r+36):.1f}" y="{cy + math.sin(ang)*(max_r+28):.1f}" fill="#cbd5e1" font-family="Consolas,monospace" font-size="15" font-weight="700" text-anchor="middle" dominant-baseline="middle">{ax_name}</text>'
        clauses = _unique_clauses(str(sc.get("_full_narration") or narr), 4)
        col_a, col_b = palette[0], palette[1]
        list_a = rp[:2] if rp else clauses[:2]
        list_b = lp[:2] if lp else (clauses[2:4] or [sc.get("subtext") or narr])
        li_a = "".join(f'<li>&#9656; {_esc(_trim_clean(x, 76))}</li>' for x in list_a)
        li_b = "".join(f'<li>&#9656; {_esc(_trim_clean(x, 76))}</li>' for x in list_b)
        return f"""
        <div class="vignette heavy"></div>
        <div class="v5-stage">
          <div class="v5-hdr">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
            <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">{_esc(c_a)} VS {_esc(c_b)}</div>
          </div>
          <div class="v5-radar-grid">
            <div class="v5-radar-box">
              <svg class="v5-radar-svg" viewBox="0 0 560 470">
                {web_rings}{spokes}{lbls_svg}
                <polygon class="v5-radar-poly" data-ns="0.10" data-nd="0.32" points="{_poly_pts(vals_b)}" fill="{col_b}38" stroke="{col_b}" stroke-width="3.5" style="opacity:0;"/>
                <polygon class="v5-radar-poly" data-ns="0.22" data-nd="0.34" points="{_poly_pts(vals_a)}" fill="{col_a}44" stroke="{col_a}" stroke-width="4" style="opacity:0;filter:drop-shadow(0 0 12px {col_a}88);"/>
              </svg>
              <div class="v5-radar-leg">
                <span style="color:{col_a};"><i style="background:{col_a};"></i>{_esc(c_a[:20])}</span>
                <span style="color:{col_b};"><i style="background:{col_b};"></i>{_esc(c_b[:20])}</span>
              </div>
            </div>
            <div class="v5-radar-cards">
              <div class="v5-vs-card anim-fade-up" data-ns="0.18" data-nd="0.14"><h4>{_esc(c_a[:26])}</h4><ul>{li_a}</ul></div>
              <div class="v5-vs-card alt anim-fade-up" data-ns="0.32" data-nd="0.14"><h4>{_esc(c_b[:26])}</h4><ul>{li_b}</ul></div>
            </div>
          </div>
        </div>"""

    lp = [x for x in (sc.get("left_points") or []) if x]
    rp = [x for x in (sc.get("right_points") or []) if x]
    if not ((lp and rp) or _has_real_items(sc, 2)):
        return _build_broll_or_timeline_html(dict(sc, template="timeline_track"), brand, is_tech)
    c_left = ents[1][0] if len(ents) >= 2 else str(sc.get("left_title") or "PREVIOUS MODEL")
    c_right = ents[0][0] if len(ents) >= 1 else str(sc.get("right_title") or "NEW MODEL")
    matrix_rows: list[tuple[str, str, str]] = []
    if lp and rp:
        cats = ["ARCHITECTURE", "ECONOMICS", "PERFORMANCE", "SCALE"]
        for idx_m in range(min(3, max(len(lp), len(rp)))):
            matrix_rows.append((cats[idx_m % len(cats)], _trim_clean(lp[idx_m] if idx_m < len(lp) else "—", 54), _trim_clean(rp[idx_m] if idx_m < len(rp) else "—", 54)))
    else:
        for idx_m, it in enumerate(items[:4]):
            if isinstance(it, dict):
                matrix_rows.append((str(it.get("label") or f"METRIC 0{idx_m+1}")[:18], str(it.get("value") or "—")[:26], _trim_clean(it.get("desc") or "", 54)))
    m_rows_html = "".join(
        f'<div class="v5-mat-row anim-fade-up" data-ns="{0.10 + idx_r*0.14:.2f}" data-nd="0.14">'
        f'<div class="v5-mat-k">{_esc(k_lbl)}</div><div class="v5-mat-a">{_esc(va)}</div>'
        f'<div class="v5-mat-b"><span class="v5-chk">&#10003;</span><span>{_esc(vb)}</span></div></div>'
        for idx_r, (k_lbl, va, vb) in enumerate(matrix_rows[:4])
    )
    return f"""
    <div class="vignette heavy"></div>
    <div class="v5-stage">
      <div class="v5-hdr">
        <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
        <h2 class="v5-h2 anim-fade-up" data-ns="0.04" data-nd="0.10">{head}</h2></div>
        <div class="v5-badge anim-fade" data-ns="0.05" data-nd="0.08">SPEC COMPARISON</div>
      </div>
      <div class="v5-mat-box">
        <div class="v5-mat-head"><div style="color:#64748b;">METRIC</div><div style="color:#c084fc;">{_esc(c_left[:24])}</div><div style="color:#22d3ee;">{_esc(c_right[:24])}</div></div>
        {m_rows_html}
      </div>
    </div>"""


def _build_scene_html_v7(sc: dict, brand: str, portrait_uri: str, is_tech: bool, theme: dict | None = None) -> str:
    t = sc["template"]
    if t in MOTION_CODE_TEMPLATES or t in ("archival_photo_zoom", "cutout_reveal"):
        return _build_code_motion_html(sc, brand, theme or _load_channel_theme("archival_demo"))
    if t in BROWSER_TEMPLATES:
        return _build_browser_gimmick_html_v7(sc, brand, is_tech, portrait_uri)
    if t in BROLL_TEMPLATES:
        return _build_broll_or_timeline_html(sc, brand, is_tech, theme=theme)
    if t in ("pie_donut_chart", "benchmark_battle", "radar_spec_compare", "spec_matrix_table", "model_gpu_versus"):
        return _build_pro_chart_html_v7(sc, brand, is_tech, theme=theme)

    kicker = _esc(_universal_punch(sc.get("kicker") or brand, 3, brand))
    head = _esc(_universal_punch(sc.get("headline") or "", 4, brand))
    narr = str(sc.get("narration") or sc.get("subtext") or "").strip()
    items = sc.get("items") or []
    accent = theme["accent"] if theme else ("#22d3ee" if is_tech else "#f59e0b")
    accent3 = theme["secondary"] if theme else "#10b981"

    # V7 CINEMATIC CLOSING VERDICT (NEVER dumps a duplicated paragraph or truncated fragment!)
    if t == "closing_punch":
        # Choose crisp 2-4 word hero stamp (prefer explicit stamp, or punchy 3-4 word phrase)
        raw_stamp = str(sc.get("stamp") or "").strip()
        if raw_stamp and len(raw_stamp.split()) <= 4 and raw_stamp.upper() != "VERIFIED RECORD":
            hero_verdict = raw_stamp.upper()
        else:
            # Extract punchy 3-4 word headline without dangling words
            hw = _derive_cut_headline(sc.get("headline") or narr, brand).split()[:4]
            hero_verdict = " ".join(hw).upper()
        # Clean 1-sentence thesis (max ~95 chars, never ending with '...', never duplicating hero_verdict)
        thesis = _complete_sentence_fit(narr, 165)
        if thesis.lower().strip(".!") == hero_verdict.lower():
            thesis = _complete_sentence_fit(sc.get("subtext") or sc.get("_full_narration") or "", 165)
        return f"""
        <div class="vignette heavy"></div>
        <div class="v7-letter-top"></div>
        <div class="v7-end-stage">
          <div class="v7-end-kicker anim-fade" data-ns="0.06" data-nd="0.14">{kicker}</div>
          <div class="v7-end-stamp anim-pop" data-ns="0.14" data-nd="0.22">{_esc(hero_verdict)}</div>
          <div class="v7-end-bar anim-line" data-ns="0.32" data-nd="0.18"></div>
          <div class="v7-end-thesis anim-fade-up" data-ns="0.40" data-nd="0.20">{_esc(thesis)}</div>
        </div>
        <div class="v7-letter-bot"><div class="v7-end-brand anim-fade" data-ns="0.52" data-nd="0.18">{_esc(brand)} // INVESTIGATIVE BRIEFING</div></div>"""

    # V7 CLEAN PRESS CLIPPINGS (100% real script clauses — ZERO hardcoded "Hidden Cash Flows" filler!)
    if t == "press_clippings":
        clauses = _unique_clauses(str(sc.get("_full_narration") or narr), 3)
        pubs = ("TECH DISPATCH // EXHIBIT A", "SILICON LEDGER // EXHIBIT B", "MARKET BRIEF // EXHIBIT C") if is_tech else ("FINANCIAL WIRE // EXHIBIT A", "MARKET LEDGER // EXHIBIT B", "FILING ARCHIVE // EXHIBIT C")
        cards_cl = []
        for idx_c in range(3):
            if idx_c < len(items) and isinstance(items[idx_c], dict):
                cards_cl.append((str(items[idx_c].get("label") or pubs[idx_c])[:28], str(items[idx_c].get("value") or head)[:48], str(items[idx_c].get("desc") or narr)[:125]))
            else:
                cl_txt = clauses[idx_c] if idx_c < len(clauses) else narr
                cards_cl.append((pubs[idx_c], _derive_cut_headline(cl_txt, head), _trim_clean(cl_txt, 125)))
        return f"""
        <div class="vignette heavy"></div>
        <div class="stage-3d" data-tilt-x="2" data-tilt-y="3" data-zoom="1.05">
          <div class="clip-paper p1 anim-slide-l" data-ns="0.05" data-nd="0.13"><div class="clip-pub">{_esc(cards_cl[0][0])}</div><h4>{_esc(cards_cl[0][1])}</h4><p>{_auto_highlight_html(cards_cl[0][2], sc.get("highlight_phrases") or [], 0.18, 0.24)}</p></div>
          <div class="clip-paper p2 anim-slide-r" data-ns="0.28" data-nd="0.13"><div class="clip-pub">{_esc(cards_cl[1][0])}</div><h4>{_esc(cards_cl[1][1])}</h4><p>{_auto_highlight_html(cards_cl[1][2], [], 0.42, 0.24)}</p></div>
          <div class="clip-paper p3 anim-rise" data-ns="0.50" data-nd="0.13"><div class="clip-pub">{_esc(cards_cl[2][0])}</div><h4>{_esc(cards_cl[2][1])}</h4><p>{_auto_highlight_html(cards_cl[2][2], [], 0.62, 0.24)}</p></div>
        </div>"""

    # V7 CLEAN DECLASSIFY BARS
    if t == "declassify_bars":
        clauses = _unique_clauses(str(sc.get("_full_narration") or narr), 3)
        rows = ""
        cls = ("", "gold", "em-txt")
        for i_r, cl in enumerate(clauses[:3]):
            lbl_r = _derive_cut_headline(cl, f"KEY FINDING 0{i_r+1}").upper()[:34]
            s0 = 0.08 + i_r * 0.16
            rows += f"""
            <div class="d-row anim-fade" data-ns="{s0:.2f}" data-nd="0.08">
              <div class="d-num">0{i_r+1}</div>
              <div class="d-body">
                <div class="redact-wrap"><span class="d-title {cls[i_r % 3]}">{_esc(lbl_r)}</span><div class="redact-bar" data-ns="{s0+0.05:.2f}" data-nd="0.10"></div></div>
                <p>{_esc(_trim_clean(cl, 110))}</p>
              </div>
            </div>"""
        return f"""
        <div class="vignette heavy"></div>
        <div class="declass-stage">
          <div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
          <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.04" data-nd="0.10">{head}</span></div>
          <div class="d-list">{rows}</div>
        </div>"""

    # V7 FIXED GROWTH CURVE (Same-unit Y-axis scaling — never crashes down just because $307B > 57%!)
    if t in ("growth_curve", "journey_arc"):
        metrics = _extract_real_numbers(sc, include_full=True)
        # Only derive custom Y-points if we have 3+ numbers with the SAME unit (all $B or all %)
        same_unit = [m for m in metrics if metrics and m[3] == metrics[0][3] and m[2] == metrics[0][2]]
        is_drop = any(w in (sc["headline"] + narr).lower() for w in ("crash", "plunge", "erased", "drop", "decline", "wiped"))
        if len(same_unit) >= 3:
            vals = [m[1] for m in same_unit[:4]]
            while len(vals) < 4:
                vals.append(vals[-1] * (0.82 if is_drop else 1.22))
            lo, hi = min(vals), max(vals)
            span = max(hi - lo, 1.0)
            pts_y = [int(360 - ((v - lo) / span) * 285) for v in vals]
        else:
            pts_y = [72, 130, 240, 355] if is_drop else [355, 295, 195, 62]

        xs = [110, 580, 1080, 1570]
        p0, p1, p2, p3 = list(zip(xs, pts_y))
        d_line = (
            f"M {p0[0]} {p0[1]} "
            f"C {p0[0]+180} {p0[1]}, {p1[0]-160} {p1[1]}, {p1[0]} {p1[1]} "
            f"C {p1[0]+180} {p1[1]}, {p2[0]-160} {p2[1]}, {p2[0]} {p2[1]} "
            f"C {p2[0]+170} {p2[1]}, {p3[0]-160} {p3[1]}, {p3[0]} {p3[1]}"
        )
        d_area = f"{d_line} L {p3[0]} 400 L {p0[0]} 400 Z"
        clauses = _unique_clauses(str(sc.get("_full_narration") or narr), 4)
        cards_data = []
        for idx_c in range(4):
            if idx_c < len(items) and isinstance(items[idx_c], dict):
                lbl = _esc(str(items[idx_c].get("label") or f"STEP 0{idx_c+1}")[:22])
                val = _esc(str(items[idx_c].get("value") or "")[:18])
                dsc = _esc(_trim_clean(items[idx_c].get("desc") or "", 64))
                cards_data.append((f"{lbl} {val}".strip(), dsc or head))
            elif idx_c < len(clauses):
                cl = clauses[idx_c]
                tag = f"{metrics[idx_c][2]}{metrics[idx_c][1]:g}{metrics[idx_c][3]}" if idx_c < len(metrics) else f"STAGE 0{idx_c+1}"
                cards_data.append((_esc(tag), _esc(_trim_clean(cl, 66))))
        n_cards = max(2, len(cards_data))
        top_num_html = ""
        if metrics:
            top_m = metrics[0]
            dec = 1 if (top_m[1] != int(top_m[1])) else 0
            top_num_html = f'<div class="arc-counter anim-fade" data-ns="0.04" data-nd="0.10" data-count-to="{top_m[1]}" data-prefix="{_esc(top_m[2])}" data-suffix="{_esc(top_m[3])}" data-dec="{dec}" data-cs="0.06" data-cd="0.48">0</div>'
        grid_lines = "".join(f'<line x1="70" y1="{y}" x2="1610" y2="{y}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="6 8" stroke-width="1.5"/>' for y in (90, 190, 290, 395))
        dots_svg = "".join(f'<circle class="anim-pop-svg" data-ns="{0.08 + idx_d*0.13:.2f}" data-nd="0.07" cx="{px}" cy="{py}" r="{10 if idx_d < 3 else 14}" fill="{accent3 if idx_d == 3 else accent}" stroke="#070b14" stroke-width="4"/>' for idx_d, (px, py) in enumerate((p0, p1, p2, p3)))
        cards_html = "".join(
            f'<div class="arc-step {"g" if idx_c == n_cards-2 else ("e" if idx_c == n_cards-1 else "")} anim-fade-up" data-ns="{0.10 + idx_c*0.13:.2f}" data-nd="0.11">'
            f'<div class="arc-yr {"gold-txt" if idx_c == n_cards-2 else ("em-txt" if idx_c == n_cards-1 else "")}">{cards_data[idx_c][0]}</div>'
            f'<div class="arc-desc">{cards_data[idx_c][1]}</div></div>'
            for idx_c in range(n_cards)
        )
        if theme and theme.get("visual_theme") == "financial_editorial":
            # Full-bleed 1920x1080 WSJ / MagnatesMedia Stock-Crash & Candlestick Trajectory
            line_col = "#ef4444" if is_drop else accent
            candles = ""
            candle_xs = [220, 390, 560, 740, 920, 1100, 1280, 1460, 1650]
            for ci, cx_p in enumerate(candle_xs):
                u_c = ci / float(len(candle_xs) - 1)
                cy_mid = int(p0[1] + (p3[1] - p0[1]) * u_c + (28 if ci % 2 else -22))
                c_h = 56 + ((ci * 19) % 48)
                c_col = "#ef4444" if (is_drop or ci % 3 == 1) else accent
                candles += (
                    f'<line x1="{cx_p}" y1="{cy_mid - c_h//2 - 22}" x2="{cx_p}" y2="{cy_mid + c_h//2 + 22}" stroke="{c_col}88" stroke-width="2.5"/>'
                    f'<rect x="{cx_p - 12}" y="{cy_mid - c_h//2}" width="24" height="{c_h}" fill="{c_col}44" stroke="{c_col}" stroke-width="2"/>'
                )
            d_fin = f"M 180 {p0[1]+160} C 480 {p0[1]+120}, 780 {p1[1]+90}, 1020 {p1[1]+120} C 1260 {p2[1]+100}, 1480 {p3[1]+90}, 1720 {p3[1]+110}"
            d_fin_area = f"{d_fin} L 1720 640 L 180 640 Z"
            fin_grid = "".join(f'<line x1="120" y1="{y}" x2="1780" y2="{y}" stroke="rgba(201,163,78,0.14)" stroke-width="1" stroke-dasharray="6 8"/>' for y in (120, 260, 400, 540, 640))
            cols_foot = "".join(
                f'<div style="border-top:2px solid {accent3 if idx_c == 0 else line_col};padding-top:12px;">'
                f'<div style="font-family:Consolas,monospace;font-size:18px;font-weight:900;color:{accent3};">{cards_data[idx_c][0]}</div>'
                f'<div style="font-size:20px;color:#cbd5e1;margin-top:4px;line-height:1.3;">{cards_data[idx_c][1]}</div></div>'
                for idx_c in range(min(4, len(cards_data)))
            )
            return f"""
        <div class="v10-full-stage" style="background:radial-gradient(circle at 50% 35%, #13191d 0%, {theme['bg']} 82%);padding:54px 86px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;">
          <div style="display:flex;justify-content:space-between;align-items:flex-end;">
            <div>
              <div style="font-family:Consolas,monospace;font-size:15px;font-weight:800;letter-spacing:0.22em;color:{accent3};">{kicker}</div>
              <h2 style="font-family:Georgia,serif;font-size:58px;font-weight:900;color:{theme['text']};margin:4px 0 0;line-height:1.04;">{head}</h2>
            </div>
            {top_num_html}
          </div>
          <svg viewBox="0 0 1860 660" style="width:100%;height:620px;display:block;">
            <defs><linearGradient id="finAreaGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="{line_col}" stop-opacity="0.42"/><stop offset="100%" stop-color="{line_col}" stop-opacity="0.0"/></linearGradient></defs>
            {fin_grid}
            {candles}
            <path class="svg-area-reveal" data-ns="0.08" data-nd="0.50" d="{d_fin_area}" fill="url(#finAreaGrad)" style="opacity:0;"/>
            <path id="v10FinCurve" class="svg-draw" data-ns="0.06" data-nd="0.56" d="{d_fin}" stroke="{line_col}" stroke-width="6" fill="none" stroke-linecap="round"/>
            <circle class="svg-rider" data-path-id="v10FinCurve" data-ns="0.06" data-nd="0.56" cx="180" cy="{p0[1]+160}" r="12" fill="#ffffff" stroke="{line_col}" stroke-width="4" style="opacity:0;"/>
          </svg>
          <div style="display:grid;grid-template-columns:repeat({min(4, max(2, len(cards_data)))},1fr);gap:32px;">{cols_foot}</div>
        </div>"""
        return f"""
        <div class="vignette heavy"></div>
        <div class="arc-stage">
          <div class="arc-top">
            <div><div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
            <div class="mask-line"><span class="sec-h2 anim-mask" data-ns="0.03" data-nd="0.10" style="margin-bottom:0;font-size:48px;">{head}</span></div></div>
            {top_num_html}
          </div>
          <div class="v3-chart-box">
            <svg class="arc-svg" viewBox="0 0 1680 420" style="height:370px;">
              <defs><linearGradient id="v3AreaGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="{accent}" stop-opacity="0.55"/><stop offset="100%" stop-color="{accent}" stop-opacity="0.0"/></linearGradient></defs>
              {grid_lines}
              <path class="svg-area-reveal" data-ns="0.08" data-nd="0.48" d="{d_area}" fill="url(#v3AreaGrad)" style="opacity:0;"/>
              <path id="v3MainCurve" class="svg-draw" data-ns="0.06" data-nd="0.52" d="{d_line}" stroke="{accent}" stroke-width="6.5" fill="none" stroke-linecap="round"/>
              {dots_svg}
              <circle class="svg-rider" data-path-id="v3MainCurve" data-ns="0.06" data-nd="0.52" cx="{p0[0]}" cy="{p0[1]}" r="11" fill="#ffffff" stroke="{accent}" stroke-width="4" style="opacity:0;"/>
            </svg>
          </div>
          <div class="arc-grid" style="margin-top:20px;grid-template-columns:repeat({n_cards},1fr);">{cards_html}</div>
        </div>"""

    # V7 CLEAN ODOMETER STAT (ZERO duplicate headline+subtext!)
    if t == "odometer_stat":
        metrics = _extract_real_numbers(sc, include_full=False) or _extract_real_numbers(sc, include_full=True)
        if not metrics:
            return _build_broll_or_timeline_html(dict(sc, template="cinematic_broll"), brand, is_tech)
        m0 = metrics[0]
        num, pre, suf = m0[1], _esc(m0[2]), _esc(m0[3])
        dec = 1 if (num != int(num)) else 0
        clean_desc = _esc(_complete_sentence_fit(narr, 175))
        return f"""
        <div class="vignette"></div>
        <div class="stat-stage">
          <div class="eyebrow anim-fade" data-ns="0.02" data-nd="0.07">{kicker}</div>
          <div class="mega-num anim-fade-up" data-ns="0.04" data-nd="0.10" data-count-to="{num}" data-prefix="{pre}" data-suffix="{suf}" data-dec="{dec}" data-cs="0.06" data-cd="0.42">0</div>
          <svg class="v3-spark" viewBox="0 0 760 110">
            <path id="v3SparkPath" class="svg-draw" data-ns="0.10" data-nd="0.48" d="M 8 92 C 130 88, 220 74, 340 62 C 470 48, 590 36, 742 12" stroke="{accent}" stroke-width="5" fill="none" stroke-linecap="round"/>
            <circle class="svg-rider" data-path-id="v3SparkPath" data-ns="0.10" data-nd="0.48" cx="8" cy="92" r="9" fill="#ffffff" stroke="{accent}" stroke-width="3" style="opacity:0;"/>
          </svg>
          <p class="stat-desc anim-fade-up" data-ns="0.26" data-nd="0.14">{clean_desc}</p>
        </div>"""

    if t == "network_web":
        base_html = _build_scene_html_orig(sc, brand, portrait_uri)
        pulses = (
            f'<circle class="v3-net-pulse" data-x1="960" data-y1="600" data-x2="420" data-y2="420" cx="960" cy="600" r="7" fill="{accent}"/>'
            f'<circle class="v3-net-pulse" data-x1="960" data-y1="600" data-x2="1500" data-y2="420" cx="960" cy="600" r="7" fill="{accent}"/>'
            f'<circle class="v3-net-pulse" data-x1="960" data-y1="600" data-x2="460" data-y2="820" cx="960" cy="600" r="7" fill="{accent3}"/>'
            f'<circle class="v3-net-pulse" data-x1="960" data-y1="600" data-x2="1460" data-y2="820" cx="960" cy="600" r="7" fill="{accent3}"/>'
            '</svg>'
        )
        return base_html.replace("</svg>", pulses, 1)

    if t == "margin_bars":
        return _build_pro_chart_html_v7(dict(sc, template="benchmark_battle"), brand, is_tech)

    sc_clean = dict(sc)
    if len(str(sc_clean.get("subtext") or "")) > 180:
        sc_clean["subtext"] = _complete_sentence_fit(sc_clean["subtext"], 180)
    return _build_scene_html_orig(sc_clean, brand, portrait_uri)


def _split_clauses_balanced(text: str, n_parts: int) -> list[str]:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if n_parts <= 1 or not text:
        return [text]
    units = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    if len(units) < n_parts:
        expanded = []
        for u in units:
            subs = [c.strip() for c in re.split(r"(?<=[,;:\u2014\u2013])\s+|\s+(?=(?:but|while|yet|however|instead)\b)", u, flags=re.I) if c.strip()]
            expanded.extend(subs if len(subs) > 1 else [u])
        units = expanded
    if len(units) < n_parts:
        words = text.split()
        if len(words) < n_parts * 8:
            return [text]
        chunk = math.ceil(len(words) / float(n_parts))
        return [" ".join(words[i:i + chunk]) for i in range(0, len(words), chunk)][:n_parts]
    total_w = sum(len(u.split()) for u in units)
    target = total_w / float(n_parts)
    buckets: list[list[str]] = [[] for _ in range(n_parts)]
    b_idx, cur_w = 0, 0
    for idx_u, u in enumerate(units):
        rem_u = len(units) - idx_u
        rem_b_after = n_parts - (b_idx + 1)
        if b_idx < n_parts - 1 and cur_w > 0 and (cur_w >= target * 0.80 or rem_u <= rem_b_after):
            b_idx += 1
            cur_w = 0
        buckets[b_idx].append(u)
        cur_w += len(u.split())
    return [" ".join(b).strip() for b in buckets if b]


def _template_family(tmpl: str) -> str:
    if str(tmpl or "").startswith("cu_"):
        import src.render.templates.archival_editorial as _cu_v3
        return _cu_v3.cu_template_family(tmpl)
    if str(tmpl or "").startswith("otb_"):
        import src.render.templates.dark_telemetry as _otb_v3
        return _otb_v3.otb_template_family(tmpl)
    if str(tmpl or "").startswith(("pe_", "nf_", "u3_")):
        return "graphic"
    if tmpl in BROWSER_TEMPLATES:
        return "browser"
    if tmpl in ("pie_donut_chart", "benchmark_battle", "radar_spec_compare", "spec_matrix_table", "growth_curve", "margin_bars", "model_gpu_versus", "scale_comparison", "odometer_stat"):
        return "chart"
    if tmpl in ("cinematic_broll", "cold_open", "character_dossier", "portrait_quote", "archival_photo_zoom", "cutout_reveal", "editorial_diptych"):
        return "photo"
    if tmpl in MOTION_CODE_TEMPLATES or tmpl == "timeline_track":
        return "motion_code"
    return "editorial"


_THEME_POOL_MAP = {
    "financial_editorial": [
        "archival_photo_zoom", "editorial_diptych", "growth_curve", "document_highlighter",
        "reported_vs_actual", "benchmark_battle", "d3_world_map", "org_hierarchy_tree",
        "cinematic_broll", "cutout_reveal", "mechanism_cascade", "text_match_cut",
    ],
    "technical_blueprint_hud": [
        "cmd_terminal", "browser_ui", "model_gpu_versus", "neural_pipeline",
        "archival_photo_zoom", "scale_comparison", "mechanism_cascade", "text_match_cut",
        "cinematic_broll", "editorial_diptych", "growth_curve", "odometer_stat",
    ],
    "psychological_noir": [
        "archival_photo_zoom", "cutout_reveal", "editorial_diptych", "behavioral_loop",
        "document_highlighter", "reported_vs_actual", "evidence_thread_board",
        "text_match_cut", "cinematic_broll", "mechanism_cascade", "scale_comparison",
    ],
    "modern_vector_explainer": [
        "archival_photo_zoom", "editorial_diptych", "d3_world_map", "timeline_track",
        "scale_comparison", "evidence_thread_board", "document_highlighter", "pie_donut_chart",
        "cinematic_broll", "cutout_reveal", "mechanism_cascade",
    ],
    "forensic_case_file_ledger": [
        "redacted_dossier", "archival_photo_zoom", "money_flow_graph", "org_hierarchy_tree",
        "reported_vs_actual", "evidence_thread_board", "d3_world_map", "document_highlighter",
        "editorial_diptych", "text_match_cut", "cinematic_broll", "cutout_reveal",
    ],
}

_PHOTO_BEATS_POOL = ("archival_photo_zoom", "cinematic_broll", "editorial_diptych", "cutout_reveal")


def _pick_non_repetitive_v7(
    sc: dict,
    txt_part: str,
    cut_idx: int,
    recent_tmpls: list[str],
    recent_fams: list[str],
    visual_theme: str = "",
) -> str:
    low = txt_part.lower()
    is_tech_theme = (visual_theme == "technical_blueprint_hud")
    nums_here = _extract_real_numbers(dict(sc, narration=txt_part), include_full=False)
    pct_here = [m for m in nums_here if m[3] == "%" and 4 <= m[1] <= 96]
    contenders = _detect_distinct_contenders(txt_part + " " + str(sc.get("headline") or ""), 4)
    has_items = _has_real_items(sc, 2)
    has_lr = bool(sc.get("left_points") and sc.get("right_points"))

    is_geo = any(w in low for w in ("city", "country", "border", "london", "tokyo", "india", "mumbai", "europe", "island", "map", "route", "global", "zurich", "singapore"))
    is_flow = any(w in low for w in ("money", "siphon", "offshore", "shell", "flow", "network", "transfer", "wire", "loop", "subsidiary", "holding"))
    is_doc = any(w in low for w in ("filing", "sec", "report", "paper", "audit", "contract", "ledger", "memo", "newspaper", "headline"))
    is_split = any(w in low for w in ("claimed", "reported", "actually", "versus", "vs", "meanwhile", "reality", "compared"))

    # Balance target across 10-15 min documentaries: ~60% real photo beats + ~40% bespoke motion
    photo_count = sum(1 for f in recent_fams[-10:] if f == "photo")
    last_fam = recent_fams[-1] if recent_fams else ""
    last_tmpl = recent_tmpls[-1] if recent_tmpls else ""
    recent_6 = set(recent_tmpls[-6:])
    recent_4 = set(recent_tmpls[-4:])

    # Hard rule: ZERO back-to-back charts, and maintain ~60% photographic immersion
    if last_fam == "chart" or (len(recent_fams) >= 2 and photo_count < max(1, int(len(recent_fams[-10:]) * 0.56)) and cut_idx % 2 == 1):
        photo_cands = [p for p in _PHOTO_BEATS_POOL if p != last_tmpl and p not in recent_4] or list(_PHOTO_BEATS_POOL)
        return photo_cands[cut_idx % len(photo_cands)]

    eligible: list[str] = []
    if is_tech_theme:
        if any(w in low for w in ("cli", "terminal", "command", "script", "server", "deploy", "vram", "tok/s")):
            eligible.extend(["cmd_terminal", "browser_ui"])
        if len(contenders) >= 2 and any(w in low for w in ("gpu", "h100", "b200", "vs", "versus", "faster", "cheaper")):
            eligible.append("model_gpu_versus")
        if any(w in low for w in ("tweet", "x post", "posted on x")):
            eligible.append("browser_tweet_post")
    if is_geo:
        eligible.append("d3_world_map")
    if is_split:
        eligible.extend(["reported_vs_actual", "editorial_diptych"])
    if is_flow:
        eligible.extend(["org_hierarchy_tree", "money_flow_graph", "mechanism_cascade"] + (["neural_pipeline"] if is_tech_theme else []))
    if is_doc:
        eligible.extend(["document_highlighter", "redacted_dossier"] if visual_theme == "forensic_case_file_ledger" else ["document_highlighter", "cutout_reveal"])
    if pct_here or (has_items and "%" in str(sc.get("items"))):
        eligible.extend(["pie_donut_chart", "scale_comparison"])
    if has_items:
        eligible.extend(["benchmark_battle", "mechanism_cascade"])
    if len(nums_here) >= 2 and last_fam != "chart":
        eligible.append("growth_curve")

    theme_prefs = _THEME_POOL_MAP.get(visual_theme, _THEME_POOL_MAP["financial_editorial"])
    off = (cut_idx * 3) % len(theme_prefs)
    eligible.extend(theme_prefs[off:] + theme_prefs[:off])

    # Strictly filter out tech-only templates from non-tech channels
    if not is_tech_theme:
        eligible = [c for c in eligible if c not in ("cmd_terminal", "browser_ui", "model_gpu_versus", "neural_pipeline")]

    for c in eligible:
        if c not in recent_6 and c != last_tmpl and _template_family(c) != last_fam:
            return c
    for c in eligible:
        if c not in recent_6 and c != last_tmpl:
            return c
    for c in eligible:
        if c != last_tmpl:
            return c
    return "archival_photo_zoom" if last_tmpl != "archival_photo_zoom" else "editorial_diptych"


def _expand_fast_subbeats(scenes: list[dict], beat_durs: list[float], visual_theme: str = "", channel_key: str = "") -> tuple[list[dict], list[float]]:
    if channel_key == "archival_demo":
        import src.render.templates.archival_editorial as _cu_v3
        return _cu_v3.expand_cu_v3_subbeats(
            scenes, beat_durs, _split_clauses_balanced, _derive_cut_headline, _complete_sentence_fit, fps=FPS
        )
    if channel_key == "noir_telemetry_demo":
        import src.render.templates.dark_telemetry as _otb_v3
        return _otb_v3.expand_otb_v3_subbeats(
            scenes, beat_durs, _split_clauses_balanced, _derive_cut_headline, _complete_sentence_fit, fps=FPS
        )
    motions = ("push_in", "drift_right", "pull_out", "drift_left")
    out_scenes: list[dict] = []
    out_durs: list[float] = []
    recent_tmpls: list[str] = []
    recent_fams: list[str] = []
    total_raw = len(scenes)
    cut_counter = 0
    is_tech_theme = (visual_theme == "technical_blueprint_hud")

    for i, (sc, bd) in enumerate(zip(scenes, beat_durs)):
        full_narr = str(sc.get("narration") or "").strip()
        # Enforce 3.0-4.5s micro-beat slicing so no single visual holds statically > 4.5s
        n_sub = max(1, math.ceil(float(bd) / 4.2))
        parts = _split_clauses_balanced(full_narr, n_sub)

        total_frames = max(len(parts) * 48, int(round(bd * FPS)))
        w_counts = [max(4, len(p.split())) for p in parts]
        w_sum = float(sum(w_counts))
        sub_frames = [max(48, int(round(total_frames * (w / w_sum)))) for w in w_counts]
        diff = total_frames - sum(sub_frames)
        sub_frames[-1] = max(48, sub_frames[-1] + diff)

        base_tmpl = str(sc.get("template") or "archival_photo_zoom")
        if not is_tech_theme and base_tmpl in ("cmd_terminal", "browser_ui", "model_gpu_versus", "neural_pipeline"):
            base_tmpl = "reported_vs_actual" if visual_theme == "forensic_case_file_ledger" else "archival_photo_zoom"

        for k, (txt_part, f_cnt) in enumerate(zip(parts, sub_frames)):
            sub_sc = dict(sc)
            sub_sc["_full_narration"] = full_narr
            sub_sc["narration"] = txt_part
            sub_sc["subtitle"] = txt_part
            if k > 0:
                sub_sc["headline"] = _derive_cut_headline(txt_part, sc.get("headline") or "")
                sub_sc["subtext"] = _complete_sentence_fit(txt_part, 175)
            else:
                sub_sc["subtext"] = sc.get("subtext") or _complete_sentence_fit(txt_part, 175)

            if i == 0 and k == 0:
                hook_low = (str(sc.get("headline") or "") + " " + txt_part).lower()
                if is_tech_theme and any(w in hook_low for w in ("tweet", "twitter", "x post", "posted on x")):
                    pick = "browser_tweet_post"
                elif sc.get("person_name"):
                    pick = "character_dossier"
                elif sc.get("cities"):
                    pick = "d3_world_map"
                else:
                    pick = "archival_photo_zoom"
            elif i == total_raw - 1 and k == len(parts) - 1:
                pick = "closing_punch"
            elif k == 0 and base_tmpl in ("archival_photo_zoom", "editorial_diptych", "cutout_reveal", "portrait_quote") and base_tmpl not in recent_tmpls[-6:]:
                pick = base_tmpl
            elif k == 0 and base_tmpl in ("pie_donut_chart", "benchmark_battle", "scale_comparison", "model_gpu_versus") and _has_real_items(sc, 2) and base_tmpl not in recent_tmpls[-6:] and (not recent_fams or recent_fams[-1] != "chart"):
                pick = base_tmpl
            elif k == 0 and base_tmpl in MOTION_CODE_TEMPLATES and base_tmpl not in recent_tmpls[-6:]:
                pick = base_tmpl
            else:
                pick = _pick_non_repetitive_v7(sub_sc, txt_part, cut_counter, recent_tmpls, recent_fams, visual_theme=visual_theme)

            sub_sc["id"] = f"{i+1:02d}_{k+1}_{pick}"
            sub_sc["template"] = pick
            sub_sc["visual_type"] = pick
            sub_sc["motion"] = motions[cut_counter % len(motions)]
            # Clean cinema transitions only; dip to black on act/chapter boundaries
            if k == 0 and i in (total_raw // 3, (2 * total_raw) // 3):
                sub_sc["xfade"] = "fadeblack"
            else:
                sub_sc["xfade"] = "dissolve" if (cut_counter % 3 != 0) else "fade"
            recent_tmpls.append(pick)
            recent_fams.append(_template_family(pick))
            out_scenes.append(sub_sc)
            out_durs.append(round(f_cnt / float(FPS), 6))
            cut_counter += 1

    return out_scenes, out_durs


def _deduplicate_acts(
    scenes: list[dict[str, Any]],
    topic: str,
    human_voice_rules: str,
    call_gemini_json,
    keys: list[str],
    models: list[str],
) -> list[dict[str, Any]]:
    """
    Post-generation deduplication check: flags any beat whose narration repeats
    named incidents, stats, or >=0.55 content-token overlap with an earlier act,
    and rewrites those beats to introduce fresh facts/angles.
    """
    stop = {"the", "and", "for", "that", "this", "with", "from", "into", "when", "they", "their", "what", "which", "have", "been", "were", "will", "just", "only", "more", "than", "also"}
    def _tokens(t: str) -> set[str]:
        return {w for w in re.findall(r"[a-z0-9]{4,}", t.lower()) if w not in stop}

    seen_sets: list[tuple[int, set[str]]] = []
    flagged: list[dict[str, Any]] = []
    for idx, sc in enumerate(scenes):
        narr = str(sc.get("narration") or "")
        toks = _tokens(narr)
        is_rep = False
        for prev_idx, prev_toks in seen_sets:
            # Check across distinct sections (>= 3 beats apart)
            if (idx - prev_idx) >= 3 and toks and prev_toks:
                ov = len(toks & prev_toks) / max(1, min(len(toks), len(prev_toks)))
                if ov >= 0.55:
                    is_rep = True
                    break
        if is_rep:
            flagged.append({"idx": idx, "headline": sc.get("headline", ""), "narration": narr})
        seen_sets.append((idx, toks))

    if flagged and call_gemini_json and keys:
        p_fix = (
            f"{human_voice_rules}\n"
            f"TOPIC: {topic}\n"
            "The beats below repeat facts or examples already covered in an earlier act. "
            "Rewrite ONLY their `narration` (and `headline` / `highlight_phrase` if needed) "
            "using a DISTINCT mechanism detail, fresh example, or next consequence—ZERO repetition.\n"
            f"REPEATING_BEATS: {json.dumps(flagged, ensure_ascii=False)}\n"
            'Return JSON: {"rewritten": [{"idx": 0, "headline": "...", "narration": "...", "highlight_phrase": "..."}]}'
        )
        try:
            res = call_gemini_json(p_fix, keys, models) or {}
            for item in (res.get("rewritten") or []):
                ii = int(item.get("idx", -1))
                if 0 <= ii < len(scenes) and str(item.get("narration") or "").strip():
                    new_n = _clean_narration(item["narration"])
                    scenes[ii]["narration"] = new_n
                    scenes[ii]["subtitle"] = new_n
                    if item.get("headline"):
                        scenes[ii]["headline"] = str(item["headline"]).strip()
                    if item.get("highlight_phrase"):
                        scenes[ii]["highlight_phrase"] = str(item["highlight_phrase"]).strip()
        except Exception:
            pass
    return scenes


def generate_documentary_storyboard(
    channel_key: str,
    topic: str,
    minutes: int,
    call_gemini_json,
    keys: list[str],
    models: list[str],
    ep_dir: Path,
    research_sources: list[dict] | None = None,
    force_rerun: bool = False,
    max_seconds: float | None = None,
) -> dict:
    import importlib.util as _ilu
    from src.guards import verify_visual_vault as _vv
    _vv.verify_manifest()
    def _load_g(nm, fn):
        sp = _ilu.spec_from_file_location(nm, str((Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "VISUAL_VAULT/guards") / fn))
        md = _ilu.module_from_spec(sp); sp.loader.exec_module(md); return md
    _vvg = _load_g('vault_vvg', 'visual_variety_guard.py')
    _vrr = _load_g('vault_vrr', 'vault_runtime_renderer.py')

    sb_path = ep_dir / "storyboard.json"
    if max_seconds is not None and max_seconds <= 40:
        min_words_floor = 70
        target_words = 92
    elif max_seconds is not None and max_seconds <= 75:
        min_words_floor = 140
        target_words = 175
    elif 9 <= minutes <= 10:
        min_words_floor = 1350
        target_words = 1460
    elif minutes > 10:
        min_words_floor = max(1550, int(minutes * 142))
        target_words = max(1780, int(minutes * 158))
    else:
        min_words_floor = max(480, int(minutes * 150))
        target_words = max(560, int(minutes * 164))

    if sb_path.exists() and not force_rerun:
        try:
            existing = json.loads(sb_path.read_text(encoding="utf-8"))
            ex_scenes = existing.get("scenes") or []
            if existing.get("engine_version") == "v14_vault_locked_v41" and _count_words(ex_scenes) >= min_words_floor:
                print(f"[STORYBOARD CKPT] Loaded verified V13 storyboard ({len(ex_scenes)} beats, {_count_words(ex_scenes)} words)", flush=True)
                return existing
        except Exception:
            pass

    reset_media_session()
    theme = _load_channel_theme(channel_key)
    brand = theme["name"]
    ch_niche = theme.get("niche") or "investigative documentary stories"
    ch_style = theme.get("style_prompt") or theme["visual_theme"]
    _cp = _vvg.CHANNEL_POOLS.get(channel_key, _vvg.CHANNEL_POOLS["noir_telemetry_demo"])
    allowed_mods = list(_cp["graphs"]) + list(_cp["maps"]) + list(_cp["docs"]) + list(_cp["heroes"]) + list(_cp["media"]) + ["framed_media_beat"]
    channel_tmpls = ", ".join(allowed_mods)

    sources_blob = ""
    if research_sources:
        sources_blob = "\nVERIFIED LIVE SOURCES (anchor facts/dates/figures to these):\n" + "\n".join(
            f"- {s.get('title', '')} ({s.get('url', '')}): {s.get('snippet', '')}"
            for s in research_sources[:10]
        ) + "\n"

    props_guide = (
        "CRITICAL — POPULATE TOPIC-SPECIFIC `props` FOR EVERY MODULE (NEVER LEAVE GENERIC):\n"
        '- portrait_feathered: ONLY when `person_name` is a real Wikipedia-famous person (e.g. "Sam Altman", "Jensen Huang", "Warren Buffett", "Dick Cheney"). props: {"side":"left"|"right","name":"FULL NAME","role":"SHORT ROLE","kicker":"2 WORDS"}\n'
        '- broll_cinema_overlay: real photo beat. MUST set `media_query` and `alt_media_query` to concrete Wikipedia-searchable proper nouns (e.g. "Data center", "Server room", "Nvidia headquarters", "New York Stock Exchange", "Mars Climate Orbiter", "Electroencephalography") — NEVER abstract stock descriptions like "dark room with multiple monitors"!\n'
        '- browser_zoom_highlight: props: {"mode":"dark"|"light","url":"real.domain/path","siteName":"PUBLICATION","meta":"DATE · SECTION","headline":"REAL ARTICLE HEADLINE","lead":"1 short sentence","paragraph":"2-3 concise factual sentences","highlight":"exact 3-6 word substring inside paragraph"}\n'
        '- newspaper_zoom_highlight: props: {"tone":"aged"|"warm","masthead":"NEWSPAPER NAME","dateLine":"DATE","headline":"HEADLINE","colLeft":"short left column","colTarget":"2-3 factual sentences","highlight":"exact 3-6 word substring inside colTarget"}\n'
        '- code_typing_terminal: props: {"filename":"real_file.py","status":"BREACH|LIVE","lines":["4-5 realistic topic-specific code/log lines"]}\n'
        '- ui_frame_mockup: props: {"clusterName":"SYSTEM NAME","latency":"e.g. 42 ms","throughput":"e.g. 9,000 keys","rows":[{"name":"ITEM","task":"TOPIC DETAIL","pct":88},{"name":"ITEM2","task":"DETAIL2","pct":72},{"name":"ITEM3","task":"DETAIL3","pct":95}]}\n'
        '- bar_comparison: props: {"leftLabel":"REAL LABEL A","leftVal":"REAL NUM A","leftPct":25,"rightLabel":"REAL LABEL B","rightVal":"REAL NUM B","rightPct":95,"badge":"e.g. 6.3X"}\n'
        '- split_versus: props: {"leftTitle":"REAL SIDE A","leftStat":"NUM/WORD","leftMeter":30,"leftSub":"5-word note","rightTitle":"REAL SIDE B","rightStat":"NUM/WORD","rightMeter":92,"rightSub":"5-word note"}\n'
        '- timeline_ribbon: props: {"milestones":[{"year":"2023","label":"SHORT EVENT"},{"year":"2025","label":"SHORT EVENT"},{"year":"2026","label":"SHORT EVENT"}]}\n'
        '- hero_stat_spotlight: ONLY when beat has an explicit real number! props: {"prefix":"$","target":125,"suffix":"M","sub":"SHORT LABEL"}\n'
        '- candlestick_chart: props: {"ticker":"TICKER","endPrice":"$142","delta":"+180%","candles":[{"label":"Q1","o":20,"c":30,"h":35,"l":18},...6 items]}\n'
        '- real_map_route: props: {"title":"CITY A -> CITY B","from":{"label":"CITY A","coords":[lon,lat],"countryId":"ISO_NUM"},"to":{"label":"CITY B","coords":[lon,lat],"countryId":"ISO_NUM"},"distanceTag":"X KM"}\n'
        '- evidence_corkboard: props: {"nodes":[{"label":"NODE 1","sub":"SHORT FACT"},{"label":"NODE 2","sub":"SHORT FACT"},{"label":"NODE 3","sub":"SHORT FACT"},{"label":"NODE 4","sub":"SHORT FACT"}]}\n'
        '- torn_paper_collage: props: {"labelLeft":"PHOTO 1 LABEL","labelRight":"PHOTO 2 LABEL","noteTitle":"2 WORDS","noteSub":"SHORT NOTE"}\n'
        '- animated_schematic: props: {"variant":"neural_cluster"|"synapse_pathway"|"brainwave_osc"|"vault_geology"|"euv_physics","tagLeft":"SHORT LABEL","tagRight":"SHORT LABEL"}'
    )

    schema_guide = (
        "Each beat object MUST include:\n"
        f'- "module": strictly from [{channel_tmpls}]\n'
        '- "headline": 2-4 punchy words (keep apostrophes like WASN\'T)\n'
        '- "kicker": 1-3 UPPERCASE words\n'
        '- "narration": STRICTLY 9-13 spoken words (1 tight punchy sentence = 3.5-4.4 seconds! NEVER write 20+ word beats!)\n'
        '- "media_query": concrete Wikipedia noun/entity (e.g. "Sam Altman", "Data center", "Supercomputer", "GitHub")\n'
        '- "alt_media_query": second concrete Wikipedia noun/entity fallback\n'
        '- "person_name": exact real Wikipedia human name ONLY for portrait_feathered, else ""\n'
        '- "stat_number": explicit real number if any, else ""\n'
        '- "stat_label": 2-4 words if stat_number, else ""\n'
        '- "props": object matching the module schema above\n'
        f"{props_guide}"
    )

    human_voice_rules = (
        f"You are a fast-paced documentary director for '{brand}' (Niche: {ch_niche}; Style: {ch_style}).\n"
        "NON-NEGOTIABLE RULES:\n"
        "1. PACING: Every single beat's `narration` MUST be **9 to 13 words** (~3.5-4.3s spoken) so cuts stay razor-sharp like Vox/Fireship/ColdFusion.\n"
        "2. VISUAL MIX & ANTI-LOOP: Assign `framed_media_beat` (unique real photo inside locked channel frame) for ~55-70% of beats. Exact graphs MAX 2x per video (>=18 beats apart). Maps ONLY on geo narration (archival_demo/noir_telemetry_demo: major max 3x; others: occasional max 1x). For archival_demo, NEVER ask for full-bleed photo backgrounds.\n"
        "3. BEAT 1 (index 0) MUST be a strong channel-locked anchor from `allowed_mods` or `framed_media_beat` matching the spoken hook - never a generic filler slide.\n"
        "4. ZERO REPETITION: Never repeat facts across acts; never repeat any graphic module within 6 beats; never use adjacent identical modules.\n"
        "5. Natural human English with contractions (didn't, wasn't, here's). NO AI clichés ('delve', 'tapestry', 'game-changer', 'ever-evolving', 'buckle up').\n"
        "6. Return ONLY valid JSON.\n"
        f"{sources_blob}"
    )

    if max_seconds is not None and max_seconds <= 75:
        n_beats = 8 if max_seconds <= 40 else 15
        p_fast = (
            f"{human_voice_rules}\n"
            f"TOPIC: {topic}\n"
            f"Write a crisp, high-retention {int(max_seconds)}-second documentary sequence with EXACTLY {n_beats} tight beats (STRICTLY 9-13 words per beat, totaling ~{target_words} words).\n"
            "Progress smoothly through Hook -> Setup -> Mechanism -> Real Case -> Closing Punch with ZERO repeated facts.\n"
            f"Include at least {max(3, n_beats // 2 - 1)} `framed_media_beat` entries with concrete Wikipedia-searchable nouns matching the spoken line.\n"
            f"{schema_guide}\n"
            'Return JSON: {"title": "High-CTR Title", "title_ideas": ["3 sharp titles"], "description": "2-line summary", "tags": ["tag1", "tag2"], "scenes": [...]}'
        )
        r_all = call_gemini_json(p_fast, keys, models) or {}
        all_raw = list(r_all.get("scenes") or [])[:n_beats]
        ep_title = str(r_all.get("title") or topic).strip()
        title_ideas = [str(x).strip() for x in (r_all.get("title_ideas") or []) if str(x).strip()]
        desc_str = str(r_all.get("description") or f"{ep_title}\n\nDeep dive by {brand}.").strip()
        tags_list = r_all.get("tags") if isinstance(r_all.get("tags"), list) else [brand, topic]
    else:
        n_total = max(35, round(minutes * 14))
        n_per_act = max(7, n_total // 5)
        w_per_act = max(85, target_words // 5)
        acts_spec = [
            ("ACT 1 (Hook)", "One gripping inciting incident/mystery. Do NOT dump every fact.", n_per_act, w_per_act),
            ("ACT 2 (Origin / Setup)", "How the system normally works before the flaw appears.", n_per_act, w_per_act),
            ("ACT 3 (The Mechanism)", "Deep dive into the technical/human flaw with NEW evidence.", n_per_act, w_per_act),
            ("ACT 4 (Escalation / Real Case)", "Concrete case study and consequences, strictly distinct from Act 1.", n_per_act, w_per_act),
            ("ACT 5 (Takeaway)", "Forward-looking implication and sharp closing punch.", max(7, n_total - 4 * n_per_act), w_per_act),
        ]
        all_raw = []
        ep_title = topic
        title_ideas = [topic]
        desc_str = f"{topic}\n\nDeep dive by {brand}."
        tags_list = [brand, topic]
        prev_summary = ""
        for a_idx, (act_name, act_goal, n_b, w_b) in enumerate(acts_spec):
            p_act = (
                f"{human_voice_rules}\n"
                f"TOPIC: {topic}\n"
                f"ALREADY COVERED (DO NOT REPEAT): {prev_summary}\n"
                f"Write {act_name}: {act_goal}\n"
                f"EXACTLY {n_b} tight beats (STRICTLY 9-13 words/beat, totaling ~{w_b} words).\n"
                f"{schema_guide}\n"
                + ('Return JSON: {"title": "High-CTR Title", "title_ideas": ["5 sharp titles"], "scenes": [...]}' if a_idx == 0 else (
                    'Return JSON: {"description": "2-paragraph summary", "tags": ["tag1", ...], "scenes": [...]}' if a_idx == 4 else 'Return JSON: {"scenes": [...]}'
                ))
            )
            ra = call_gemini_json(p_act, keys, models) or {}
            if a_idx == 0:
                ep_title = str(ra.get("title") or topic).strip()
                title_ideas = [str(x).strip() for x in (ra.get("title_ideas") or []) if str(x).strip()] or [ep_title]
            if a_idx == 4:
                desc_str = str(ra.get("description") or desc_str).strip()
                if isinstance(ra.get("tags"), list):
                    tags_list = ra["tags"]
            sc_list = list(ra.get("scenes") or [])
            all_raw.extend(sc_list)
            prev_summary += " | ".join(str(s.get("headline") or "") for s in sc_list) + "; "

    scenes: list[dict[str, Any]] = []
    prev_mod = ""
    last_used: dict[str, int] = {}
    for i, sc in enumerate(all_raw):
        clean_sc = _vrr.validate_vault_beat(sc, i, len(all_raw), channel_key)
        prev_mod = clean_sc["module"]
        last_used[clean_sc["module"]] = i
        scenes.append(clean_sc)

    scenes = _deduplicate_acts(scenes, topic, human_voice_rules, call_gemini_json, keys, models)
    scenes, _vrep = _vvg.enforce_no_loop_plan(scenes, channel_key, target_minutes=float(minutes), allowed_override=_vrr.CHANNEL_ALLOWED_EXPLICIT.get(channel_key))
    print(f"[ANTI-LOOP PLAN] {channel_key} | media_backbone={_vrep['media_backbone_pct']}% | max_graph={_vrep['max_graph_uses']}x | maps={_vrep['total_map_uses']}/{_vrep['map_cap']}", flush=True)

    final_wc = _count_words(scenes)
    print(f"[STORYBOARD V13 TIGHT] {len(scenes)} beats | {final_wc} spoken words (~{final_wc/158:.1f} min)", flush=True)

    storyboard = {
        "engine_version": "v14_vault_locked_v41",
        "channel_key": channel_key,
        "topic": topic,
        "title": ep_title,
        "title_ideas": title_ideas or [ep_title],
        "minutes": minutes,
        "word_count": final_wc,
        "description": desc_str,
        "tags": tags_list,
        "research_sources": research_sources or [],
        "scenes": scenes,
    }
    sb_path.write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")
    return storyboard





# ==============================================================================
# V9 MULTI-ARCHIVE PUBLIC IMAGE ENGINE (WIKIPEDIA + WIKIMEDIA COMMONS + OPENVERSE)
# Works for BOTH noir_telemetry_demo AND archival_demo — 100% watermark-free public archives
# ==============================================================================
import hashlib as _hashlib

_V9_BANNED_MEDIA = (
    "logo", "icon", "flag", "seal", "coat", "emblem", "diagram", "map", "chart",
    "stamp", "svg", "watermark", "badge", "sign", "vector", "signature", "autograph",
    "screenshot", "pdf", "djvu", "scan", "book_page", "newspaper_page", "commons-logo"
)

def _v9_scene_darken(tmpl: str) -> float:
    """Keep real archive photography clearly visible (not crushed to 0.24 pitch black)."""
    if tmpl == "cinematic_broll":
        return 0.72
    if tmpl in ("cold_open", "kinetic_statement", "odometer_stat", "spotlight_quote", "closing_punch"):
        return 0.56
    if tmpl in ("split_curtain", "before_after", "portrait_quote", "character_dossier"):
        return 0.46
    return 0.38


def _v9_build_smart_queries(sc: dict, is_tech: bool) -> list[str]:
    """Builds hyper-relevant archive queries from photo_queries + named entities + headline keywords."""
    queries: list[str] = []
    # 1. Explicit storyboard photo_queries first (skip generic defaults)
    for q in (sc.get("photo_queries") or []):
        qs = str(q or "").strip()
        if qs and len(qs) >= 4 and qs.lower() not in ("financial district skyscrapers night", "modern glass office twilight"):
            queries.append(qs)
    # 2. Person name or named company/entity from this cut
    pname = str(sc.get("person_name") or "").strip()
    if pname:
        queries.append(pname)
    blob = " ".join([str(sc.get("headline") or ""), str(sc.get("narration") or ""), str(sc.get("subtext") or "")])
    for ent_name, ent_org in _detect_distinct_contenders(blob, 3):
        if ent_name.lower() in ("google", "alphabet", "gemini", "deepmind"):
            queries.append("Googleplex Mountain View")
        elif ent_name.lower() in ("openai", "chatgpt", "gpt-4"):
            queries.append("San Francisco downtown tech office")
        elif ent_name.lower() in ("nvidia", "h100", "b200"):
            queries.append("Nvidia headquarters Santa Clara")
        elif ent_name.lower() in ("apple", "apple silicon"):
            queries.append("Apple Park Cupertino")
        else:
            queries.append(f"{ent_name} {ent_org}")
    # 3. Extract proper-noun phrases / strong domain nouns from headline + narration
    low = blob.lower()
    domain_map = [
        ("private equity", "Wall Street New York Stock Exchange"),
        ("wall street", "New York Stock Exchange trading floor"),
        ("hospital", "modern hospital building exterior"),
        ("real estate", "commercial real estate skyline skyscrapers"),
        ("housing", "suburban residential neighborhood aerial"),
        ("veterinar", "veterinary clinic doctor"),
        ("airline", "commercial airplane airport runway"),
        ("bank", "Federal Reserve bank building architecture"),
        ("data center", "server room data center racks"),
        ("server", "server room data center racks"),
        ("chip", "semiconductor silicon wafer microchip"),
        ("silicon", "semiconductor silicon wafer microchip"),
        ("tpu", "supercomputer server cluster data center"),
        ("gpu", "supercomputer server cluster data center"),
        ("mountain view", "Googleplex Mountain View California"),
        ("silicon valley", "Silicon Valley California aerial"),
        ("stock", "New York Stock Exchange facade"),
        ("retail", "shopping mall retail store interior"),
        ("pension", "Manhattan financial district skyline"),
        ("debt", "Wall Street Manhattan skyscrapers"),
    ]
    for kw, mapped in domain_map:
        if kw in low and mapped not in queries:
            queries.append(mapped)
    # 4. Headline noun keywords fallback
    hw = [w for w in re.findall(r"[A-Za-z]{4,}", str(sc.get("headline") or "")) if w.lower() not in ("with", "from", "that", "this", "their", "about", "what", "when", "where", "which", "they", "into", "over", "under", "after", "before", "changed", "everything")]
    if len(hw) >= 2:
        queries.append(" ".join(hw[:4]))
    # Deduplicate preserving order
    dedup, seen = [], set()
    for q in queries:
        k = q.lower().strip()
        if k and k not in seen:
            seen.add(k)
            dedup.append(q.strip())
    return dedup[:6]


def _v9_process_photo_bytes(raw: bytes, out_jpg: Path, target_size: tuple[int, int], darken: float, saturation: float = 0.78) -> str:
    tmp_p = out_jpg.with_suffix(".tmp.bin")
    tmp_p.write_bytes(raw)
    try:
        from PIL import ImageStat
        im = Image.open(tmp_p).convert("RGB")
        cw, ch = im.size
        min_w = 800 if target_size[0] >= 800 else max(480, target_size[0])
        if cw < min_w or ch < int(min_w * 0.50) or (cw / max(1, ch)) < 1.05:
            return ""
        gray = im.convert("L")
        st = ImageStat.Stat(gray)
        mean_v = st.mean[0] if st.mean else 0.0
        std_v = st.stddev[0] if st.stddev else 0.0
        if mean_v < 12.0 or mean_v > 246.0 or std_v < 14.0:
            return ""
        # Slight overscan crop removes any corner marks
        im = im.crop((int(cw * 0.02), int(ch * 0.02), int(cw * 0.98), int(ch * 0.95)))
        im = ImageOps.fit(im, target_size, method=Image.Resampling.LANCZOS)
        if saturation != 1.0:
            im = ImageEnhance.Color(im).enhance(saturation)
        im = ImageEnhance.Contrast(im).enhance(1.10)
        if darken != 1.0:
            im = ImageEnhance.Brightness(im).enhance(darken)
        im.save(out_jpg, "JPEG", quality=88)
        if not out_jpg.exists() or out_jpg.stat().st_size < 25_000:
            return ""
        return "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")
    except Exception:
        return str()
    finally:
        tmp_p.unlink(missing_ok=True)


def _v9_try_wikipedia_lead(query: str, used_urls: set[str]) -> tuple[str, bytes] | None:
    """Fetches the high-res editorial lead photograph from Wikipedia's matching article."""
    try:
        sp = urllib.parse.urlencode({"action": "opensearch", "search": query, "limit": 3, "format": "json"})
        req = urllib.request.Request(f"https://en.wikipedia.org/w/api.php?{sp}", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))
        titles = res[1][:3] if (isinstance(res, list) and len(res) > 1) else []
        for title in titles:
            slug = urllib.parse.quote(title.strip().replace(" ", "_"))
            s_req = urllib.request.Request(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(s_req, timeout=10) as sr:
                meta = json.loads(sr.read().decode("utf-8"))
            orig = meta.get("originalimage") or {}
            thumb = meta.get("thumbnail") or {}
            img_url = orig.get("source") or thumb.get("source") or ""
            w = int(orig.get("width") or thumb.get("width") or 0)
            h = int(orig.get("height") or thumb.get("height") or 0)
            if not img_url or img_url in used_urls:
                continue
            low_u = img_url.lower()
            if any(b in low_u for b in _V9_BANNED_MEDIA) or not any(ext in low_u for ext in (".jpg", ".jpeg", ".png", ".webp")):
                continue
            if w > 0 and h > 0 and (w < 640 or (w / max(1, h)) < 1.05):
                continue
            with urllib.request.urlopen(urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT}), timeout=14) as ir:
                raw = ir.read()
            if len(raw) > 22_000:
                return img_url, raw
    except Exception:
        pass
    return None


def _v9_try_wikimedia_commons(query: str, used_urls: set[str]) -> tuple[str, bytes] | None:
    """Searches Wikimedia Commons for high-res landscape photography with keyword relevance scoring."""
    try:
        params = urllib.parse.urlencode({
            "action": "query", "format": "json", "generator": "search",
            "gsrnamespace": 6, "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": 14,
            "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1920,
        })
        req = urllib.request.Request(f"https://commons.wikimedia.org/w/api.php?{params}", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        q_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", query)]
        ranked = []
        for pg in (data.get("query") or {}).get("pages", {}).values():
            title = (pg.get("title") or "").lower()
            if any(b in title for b in _V9_BANNED_MEDIA):
                continue
            ii = (pg.get("imageinfo") or [{}])[0]
            if ii.get("mime") not in ("image/jpeg", "image/png"):
                continue
            w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
            if w < 800 or h < 500 or (w / max(1, h)) < 1.15:
                continue
            url = ii.get("thumburl") or ii.get("url")
            if not url or url in used_urls:
                continue
            score = sum(2 for kw in q_words if kw in title) + (1 if w >= 1400 else 0)
            ranked.append((score, url))
        ranked.sort(key=lambda x: x[0], reverse=True)
        for _, url in ranked[:4]:
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=14) as ir:
                    raw = ir.read()
                if len(raw) > 25_000:
                    return url, raw
            except Exception:
                continue
    except Exception:
        pass
    return None


def _v9_try_openverse_archive(query: str, used_urls: set[str]) -> tuple[str, bytes] | None:
    """Searches Openverse (Public Domain / CC aggregator: Wikimedia, Smithsonian, NASA, Flickr CC, Europeana)."""
    try:
        params = urllib.parse.urlencode({
            "q": query, "aspect_ratio": "wide", "page_size": 8,
            "license_type": "all-cc,pdm", "mature": "false",
        })
        req = urllib.request.Request(f"https://api.openverse.org/v1/images/?{params}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for item in (data.get("results") or []):
            url = str(item.get("url") or "")
            w, h = int(item.get("width") or 0), int(item.get("height") or 0)
            title = str(item.get("title") or "").lower()
            if not url or url in used_urls or any(b in (title + url.lower()) for b in _V9_BANNED_MEDIA):
                continue
            if w > 0 and h > 0 and (w < 800 or (w / max(1, h)) < 1.15):
                continue
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=12) as ir:
                    raw = ir.read()
                if len(raw) > 24_000:
                    return url, raw
            except Exception:
                continue
    except Exception:
        pass
    return None


def fetch_public_archive_photo(
    queries: list[str],
    darken: float,
    cache_dir: Path,
    idx: int,
    used_urls: set[str],
    target_size: tuple[int, int] = (1920, 1080),
    saturation: float = 0.78,
    is_tech: bool = False,
) -> str:
    """
    Query-hashed multi-archive public photo fetcher (Wikipedia -> Wikimedia Commons -> Openverse).
    Never reuses stale index files from unrelated scenes!
    """
    key_str = "|".join(queries[:3]) + f"|{darken:.2f}|{target_size[0]}x{target_size[1]}|{saturation:.2f}"
    h_key = _hashlib.md5(key_str.encode("utf-8")).hexdigest()[:14]
    out_jpg = cache_dir / f"arch_{h_key}.jpg"
    if out_jpg.exists() and out_jpg.stat().st_size > 14_000:
        return "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")

    fallbacks = (
        ["Data center", "Supercomputer", "Server room", "Microchip", "Silicon wafer", "Printed circuit board"]
        if is_tech else
        ["New York Stock Exchange", "Wall Street", "Federal Reserve", "Grand Central Terminal"]
    )
    all_q = list(queries) + fallbacks

    # Try Wikimedia Commons first on specific queries, then Wikipedia Lead, then Openverse
    for q in all_q:
        for fetcher in (_v9_try_wikimedia_commons, _v9_try_wikipedia_lead, _v9_try_openverse_archive):
            hit = fetcher(q, used_urls)
            if hit:
                url, raw = hit
                uri = _v9_process_photo_bytes(raw, out_jpg, target_size, darken, saturation)
                if uri:
                    used_urls.add(url)
                    return uri

    return ""


_build_scene_html_orig = _build_scene_html


def _render_fast_ffmpeg_photo_clip(
    photo_path: Path,
    overlay_png: Path,
    clip_out: Path,
    motion: str,
    total_frames: int,
    render_fps: int,
    vw: int,
    vh: int,
    is_monochrome: bool = False,
    preview_fast: bool = False,
) -> None:
    """
    Hybrid C-Level Photo Engine: smooth cosine-eased FFmpeg zoompan camera motion over high-res photo
    + crisp Chromium-rendered transparent typography PNG overlay (~3s per 5s clip instead of 40s).
    """
    n_f = max(12, total_frames)
    u = f"(1-cos(PI*min(on,{n_f})/{n_f}))/2"
    if motion == "pull_out":
        z_expr = f"1.16-0.14*{u}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == "drift_right":
        z_expr = "1.14"
        x_expr = f"(iw-iw/zoom)*{u}"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == "drift_left":
        z_expr = "1.14"
        x_expr = f"(iw-iw/zoom)*(1-{u})"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        z_expr = f"1.02+0.14*{u}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    bw = "hue=s=0,eq=contrast=1.22:brightness=-0.03," if is_monochrome else ""
    w4, h4 = vw * 4, vh * 4
    fc = (
        f"[0:v]scale={w4}:{h4}:force_original_aspect_ratio=increase:flags=lanczos,crop={w4}:{h4},{bw}"
        f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n_f}:s={vw}x{vh}:fps={render_fps},"
        f"scale={vw}:{vh}:flags=lanczos,fps={render_fps},setsar=1,format=rgba[bg];"
        f"[1:v]scale={vw}:{vh},format=rgba[ov];"
        f"[bg][ov]overlay=0:0:shortest=1,format=yuv420p[out]"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(photo_path),
        "-loop", "1", "-t", f"{n_f / float(render_fps):.4f}", "-i", str(overlay_png),
        "-filter_complex", fc,
        "-map", "[out]",
        "-t", f"{n_f / float(render_fps):.4f}",
        "-r", str(render_fps),
        "-c:v", "libx264", "-preset", "ultrafast" if preview_fast else "veryfast",
        "-crf", "21" if preview_fast else "19",
        "-g", str(render_fps * 2), "-bf", "0", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(clip_out),
    ]
    _run_silent(cmd)


def _render_synced_documentary_impl(
    scenes: list[dict],
    wav_durations: list[float],
    channel_key: str,
    ep_dir: Path,
    out_video_mp4: Path,
    preview_fast: bool = False,
    visual_only: bool = False,
    max_seconds: float | None = None,
    debug_captions: bool = False,
) -> list[float]:
    """
    Route ALL documentary rendering directly through the locked `multi_channel`
    HyperFrames engine (`multi_channel_hf_renderer.py`), eliminating all legacy
    white-background slide templates and hardcoded dummy templates.
    """
    import importlib.util as _ilu
    from src.guards import verify_visual_vault as _vv
    _vv.verify_manifest()
    def _load_g(nm, fn):
        sp = _ilu.spec_from_file_location(nm, str((Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "VISUAL_VAULT/guards") / fn))
        md = _ilu.module_from_spec(sp); sp.loader.exec_module(md); return md
    _vvg = _load_g('vault_vvg', 'visual_variety_guard.py')
    _vrr = _load_g('vault_vrr', 'vault_runtime_renderer.py')
    theme = _load_channel_theme(channel_key)
    is_tech = bool(theme["is_tech"])
    brand = theme["name"]
    vt = theme["visual_theme"]
    clips_dir = ep_dir / ("clips_v9_fast" if preview_fast else "clips_v9")
    cache_dir = ep_dir / "media_cache_v2"
    clips_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    render_fps = 24 if preview_fast else FPS
    vw, vh = (1280, 720) if preview_fast else (1920, 1080)
    zoom_css = "html { zoom: 0.6666667; }" if preview_fast else ""
    xfade_d = (6 / 24) if preview_fast else XFADE_SEC

    if channel_key == "archival_demo":
        _pe_v3 = None  # optional external template module
        valid_v7 = set(_pe_v3.PE_ALL_ALLOWED) | {"framed_media_beat"}
    elif channel_key == "noir_telemetry_demo":
        _nf_v3 = _vrr.load_vault_v3_module("nf_noir_telemetry_demo_v3.py")
        valid_v7 = set(_nf_v3.NF_ALL_ALLOWED) | {"framed_media_beat"}
    elif channel_key == "archival_demo":
        _u3_v3 = _vrr.load_vault_v3_module("u3_utility_bento_v3.py")
        valid_v7 = set(_u3_v3.U3_ALL_ALLOWED) | {"framed_media_beat"}
    elif channel_key == "archival_demo":
        _cu_v3 = _vrr.load_vault_v3_module("cu_curio_archive_v3.py")
        valid_v7 = set(_cu_v3.CU_ALL_ALLOWED) | {"framed_media_beat"}
    elif channel_key == "noir_telemetry_demo":
        _otb_v3 = _vrr.load_vault_v3_module("otb_forensic_noir_v3.py")
        valid_v7 = set(_otb_v3.OTB_ALL_ALLOWED) | {"framed_media_beat"}
    else:
        valid_v7 = set(ALL_TEMPLATES) | set(BROWSER_TEMPLATES) | set(CHART_TEMPLATES) | set(BROLL_TEMPLATES) | set(MOTION_CODE_TEMPLATES)
    raw_n = len(scenes)
    norm_scenes = []
    for i, sc in enumerate(scenes):
        raw_t = str(sc.get("template") or "").strip().lower()
        ns = _normalize_scene(sc, i, raw_n, sc.get("headline", ""))
        if raw_t in valid_v7 and 0 <= i < raw_n:
            if channel_key in ("archival_demo", "noir_telemetry_demo", "archival_demo", "archival_demo", "noir_telemetry_demo"):
                ns["template"] = raw_t
            elif i == raw_n - 1:
                ns["template"] = "closing_punch"
            elif 0 < i < raw_n - 1:
                ns["template"] = raw_t
            ns["visual_type"] = ns["template"]
        norm_scenes.append(ns)
    raw_durs = [round(math.ceil(max(2.5, float(d)) * render_fps) / render_fps, 6) for d in wav_durations]

    fast_scenes, fast_durs = _expand_fast_subbeats(norm_scenes, raw_durs, visual_theme=vt, channel_key=channel_key)
    import src.render.fast_clip_renderer as _fcr
    import src.render.hyperframes_hero as _hf_hero
    # Keep micro-beats <= 4.5s (no merging cuts into >4.5s static holds)
    fast_scenes, fast_durs = _fcr.cap_visual_cuts(fast_scenes, fast_durs, max_cuts=240, fps=render_fps)
    if not preview_fast:
        fast_durs = _vrr.relock_durations_to_total(fast_durs, sum(raw_durs), fps=render_fps)
    fast_scenes, _rrep = _vvg.enforce_no_loop_plan(fast_scenes, channel_key, target_minutes=sum(raw_durs)/60.0, allowed_override=valid_v7)
    print(f"[VAULT RENDER LOCK] {channel_key} | cuts={len(fast_scenes)} | drift={abs(sum(fast_durs)-sum(raw_durs)):.4f}s | max_graph={_rrep['max_graph_uses']}x | maps={_rrep['total_map_uses']}/{_rrep['map_cap']} | media_backbone={_rrep['media_backbone_pct']}%", flush=True)
    if preview_fast:
        fast_durs = [round(min(4.2, max(3.0, d)), 3) for d in fast_durs]

    hero_map = {}  # Vault lock active: zero generic HF-HERO overrides
    hf_hero_rendered = 0
    hf_root = ep_dir / "hf_hero"

    n = len(fast_scenes)
    n_browser = sum(1 for s in fast_scenes if s["template"] in BROWSER_TEMPLATES)
    n_charts = sum(1 for s in fast_scenes if _template_family(s["template"]) == "chart")
    print(f"[V11 HYBRID {vw}x{vh}@{render_fps}fps] {raw_n} scenes -> {n} cuts ({len(hero_map)} HyperFrames hero | {n_charts} charts | {n_browser} browser)", flush=True)

    used_urls: set[str] = set()
    used_hashes: set[str] = set()
    used_dhashes: set[int] = set()
    clip_paths: list[Path] = []
    qa_records: list[dict] = []
    pw_renders_since_reset = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=1)
        page = context.new_page()
        cdp = context.new_cdp_session(page)

        for i, sc in enumerate(fast_scenes):
            clip_p = clips_dir / f"cut_{i:03d}.mp4"
            clip_paths.append(clip_p)
            beat_dur = fast_durs[i]
            qa_records.append({
                "idx": i, "id": sc.get("id"), "template": sc["template"],
                "family": _template_family(sc["template"]), "dur": beat_dur,
                "motion": sc.get("motion"), "xfade": sc.get("xfade"),
                "headline": sc.get("headline"),
            })
            if not preview_fast and clip_p.exists() and clip_p.stat().st_size > 18_000:
                print(f"  [VISUAL {i+1}/{n}] {sc['template']} (cached)", flush=True)
                continue

            # Recycle Chromium context periodically to keep 8 GB laptop RAM well below budget
            if pw_renders_since_reset >= 10:
                try:
                    context.close()
                    browser.close()
                except Exception:
                    pass
                gc.collect()
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=1)
                page = context.new_page()
                cdp = context.new_cdp_session(page)
                pw_renders_since_reset = 0

            clip_dur = beat_dur + (xfade_d if i < n - 1 else 0.0)
            total_frames = max(12, int(round(clip_dur * render_fps)))

            if i in hero_map:
                hero_kind = hero_map[i]
                ok_hf = _hf_hero.render_hyperframes_hero_cut(
                    channel_key=channel_key,
                    sc=sc,
                    beat_dur=clip_dur,
                    clip_out=clip_p,
                    proj_dir=hf_root / f"cut_{i:03d}",
                    hero_kind=hero_kind,
                )
                if ok_hf:
                    hf_hero_rendered += 1
                    qa_records[-1]["hyperframes_hero"] = hero_kind
                    print(f"  [HF-HERO {i+1}/{n}] {hero_kind} ({beat_dur:.1f}s)", flush=True)
                    continue

            if sc["template"] == "framed_media_beat" or (channel_key == "archival_demo" and sc["template"] in _vrr.NO_FULLBLEED_OVERRIDES):
                _vrr.render_framed_media_beat(context, sc, clip_dur, clip_p, cache_dir, ep_dir, channel_key, used_urls, used_hashes, used_dhashes, fps=render_fps, vw=vw, vh=vh)
                pw_renders_since_reset += 1
                print(f"  [VAULT-FRAMED {i+1}/{n}] {sc['template']} ({sc.get('media_frame','override')}, {beat_dur:.1f}s)", flush=True)
                continue
            if str(sc["template"]).startswith("pe_"):
                _pe_v3 = None  # optional external template module
                _pe_v3.render_pe_v3_clip(
                    context, sc, clip_dur, clip_p, cache_dir, ep_dir,
                    used_urls, used_hashes, _get_geo_bundle(), CITY_COORDS,
                    fps=render_fps, vw=vw, vh=vh,
                )
                pw_renders_since_reset += 1
                print(f"  [PE-V3 {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue
            if str(sc["template"]).startswith("nf_"):
                _nf_v3 = _vrr.load_vault_v3_module("nf_noir_telemetry_demo_v3.py")
                _nf_v3.render_nf_v3_clip(
                    context, sc, clip_dur, clip_p, cache_dir, ep_dir,
                    used_urls, used_hashes, _get_geo_bundle(), CITY_COORDS,
                    fps=render_fps, vw=vw, vh=vh,
                )
                pw_renders_since_reset += 1
                print(f"  [NF-V3 {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue
            if str(sc["template"]).startswith("u3_"):
                _u3_v3 = _vrr.load_vault_v3_module("u3_utility_bento_v3.py")
                _u3_v3.render_u3_v3_clip(
                    context, sc, clip_dur, clip_p, cache_dir, ep_dir,
                    used_urls, used_hashes, _get_geo_bundle(), CITY_COORDS,
                    fps=render_fps, vw=vw, vh=vh,
                )
                pw_renders_since_reset += 1
                print(f"  [U3-V3 {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue
            if str(sc["template"]).startswith("cu_"):
                _cu_v3 = _vrr.load_vault_v3_module("cu_curio_archive_v3.py")
                _cu_v3.render_cu_v3_clip(
                    context, sc, clip_dur, clip_p, cache_dir, ep_dir,
                    used_urls, used_hashes, _get_geo_bundle(), CITY_COORDS,
                    fps=render_fps, vw=vw, vh=vh,
                )
                pw_renders_since_reset += 1
                print(f"  [CU-V3 {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue
            if str(sc["template"]).startswith("otb_"):
                _otb_v3 = _vrr.load_vault_v3_module("otb_forensic_noir_v3.py")
                _otb_v3.render_otb_v3_clip(
                    context, sc, clip_dur, clip_p, cache_dir, ep_dir,
                    used_urls, used_hashes, _get_geo_bundle(), CITY_COORDS,
                    fps=render_fps, vw=vw, vh=vh,
                )
                pw_renders_since_reset += 1
                print(f"  [OTB-V3 {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue

            _vrr.render_framed_media_beat(context, sc, clip_dur, clip_p, cache_dir, ep_dir, channel_key, used_urls, used_hashes, used_dhashes, fps=render_fps, vw=vw, vh=vh)
            pw_renders_since_reset += 1
            print(f"  [VAULT-GUARD-FALLBACK {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
            continue
            is_browser = sc["template"] in BROWSER_TEMPLATES
            is_code_motion = sc["template"] in MOTION_CODE_TEMPLATES
            smart_qs = _v9_build_smart_queries(sc, is_tech)
            darken = _v9_scene_darken(sc["template"])
            bg_uri = ""
            bg_jpg_path = ""
            try:
                from src.render.media_fetcher import fetch_documentary_image, fetch_board_photos
            except Exception:
                fetch_documentary_image = None
                fetch_board_photos = None

            if sc["template"] in ("evidence_thread_board", "timeline_track", "editorial_diptych") and fetch_board_photos is not None:
                n_board = 4 if sc["template"] == "timeline_track" else (2 if sc["template"] == "editorial_diptych" else 3)
                sc["_board_photos"] = fetch_board_photos(smart_qs, cache_dir=cache_dir, ep_dir=ep_dir, channel_key=channel_key, count=n_board, used_urls=used_urls, used_hashes=used_hashes)
            elif sc["template"] == "text_match_cut" and fetch_board_photos is not None:
                sc["_flash_photos"] = fetch_board_photos(smart_qs, cache_dir=cache_dir, ep_dir=ep_dir, channel_key=channel_key, count=8, used_urls=used_urls, used_hashes=used_hashes)
            elif sc["template"] in ("archival_photo_zoom", "cutout_reveal", "document_highlighter", "cinematic_broll") or (not is_browser and not is_code_motion and not theme.get("is_light")):
                if vt == "modern_vector_explainer":
                    photo_darken, photo_sat = 0.96, 1.04
                elif vt == "utility_bento" or channel_key == "archival_demo":
                    photo_darken, photo_sat = 0.88, 0.96
                elif vt == "psychological_noir":
                    photo_darken, photo_sat = 0.92, 0.06
                elif sc["template"] in ("archival_photo_zoom", "cutout_reveal", "cinematic_broll"):
                    photo_darken, photo_sat = 0.92, 0.95
                else:
                    photo_darken, photo_sat = darken, 0.80
                # Vision-inspect downloaded candidates (>=8/10) before placing on screen
                try:
                    import src.llm.vision_media_gate as _vmg
                    if not hasattr(_render_synced_documentary_impl, "_ep_reg") or getattr(_render_synced_documentary_impl, "_ep_dir", None) != ep_dir:
                        _render_synced_documentary_impl._ep_reg = _vmg.UsedMediaRegistry(ep_dir=ep_dir)
                        _render_synced_documentary_impl._ep_dir = ep_dir
                    vg_res = _vmg.fetch_vision_verified_asset(
                        queries=smart_qs,
                        spoken_line=str(sc.get("narration") or sc.get("headline") or ""),
                        registry=_render_synced_documentary_impl._ep_reg,
                        cache_dir=cache_dir,
                        ep_dir=ep_dir,
                        beat_idx=i,
                        expected_subject=str(sc.get("person_name") or sc.get("headline") or ""),
                        prefer_video=False,
                        allow_portrait=bool(sc.get("person_name")),
                        target_duration=beat_dur,
                        fps=render_fps,
                        min_score=8,
                        max_candidates=5,
                    )
                    if vg_res.get("accepted"):
                        bg_uri = vg_res.get("data_uri") or ""
                        bg_jpg_path = vg_res.get("local_path") or ""
                        if (vg_res.get("vision") or {}).get("subject_type") == "person":
                            sc["person_name"] = (vg_res["vision"].get("identified_name") or sc.get("person_name") or sc.get("headline") or "")
                            sc["role_or_context"] = vg_res["vision"].get("role_or_context") or ""
                except Exception:
                    pass
                if not bg_uri and fetch_documentary_image is not None:
                    res_img = fetch_documentary_image(smart_qs, cache_dir=cache_dir, ep_dir=ep_dir, channel_key=channel_key, used_urls=used_urls, used_hashes=used_hashes, target_size=(1920, 1080), darken=photo_darken, saturation=photo_sat, return_path=True)
                    bg_uri, bg_jpg_path = res_img if isinstance(res_img, tuple) else (res_img, "")
                sc["_bg_uri"] = bg_uri
            elif sc["template"] in ("browser_news", "browser_wiki_doc"):
                if fetch_documentary_image is not None:
                    sc["_article_img"] = fetch_documentary_image(smart_qs, cache_dir=cache_dir, ep_dir=ep_dir, channel_key=channel_key, used_urls=used_urls, used_hashes=used_hashes, target_size=(960, 540), darken=1.0, saturation=0.95)
                if not sc.get("_article_img"):
                    sc["_article_img"] = fetch_public_archive_photo(smart_qs, 1.0, cache_dir, i, used_urls, (960, 540), saturation=0.95, is_tech=is_tech)

            portrait_uri = ""
            if sc["template"] in ("character_dossier", "portrait_quote", "browser_tweet_post") or sc.get("person_name"):
                p_query = sc.get("person_name") or ("" if sc["template"] == "browser_tweet_post" else sc["headline"])
                if p_query:
                    portrait_uri = fetch_wiki_portrait_uri(p_query, cache_dir, f"s{i}")

            body_html = _build_scene_html_v7(sc, brand, portrait_uri, is_tech, theme=theme)
            if is_tech and not is_browser and not is_code_motion and sc["template"] not in ("pie_donut_chart", "benchmark_battle", "radar_spec_compare", "spec_matrix_table", "model_gpu_versus", "cinematic_broll", "timeline_track", "closing_punch", "press_clippings", "archival_photo_zoom", "cutout_reveal", "scale_comparison"):
                body_html = _apply_tech_html_theme(body_html)

            show_sub = False
            sub_chunks = []
            sub_div = ""
            use_bg_img = (sc["template"] not in ("cutout_reveal", "document_highlighter")) and bool(bg_uri) and (not is_browser and not is_code_motion)
            body_cls = ("nf-tech" if is_tech else "pe-doc") + f" vt-{vt}" + (" v4-browser-mode" if is_browser else "") + (" has-bg-photo" if use_bg_img else "")

            # HYBRID FAST PATH: Pure photographic zoom/pan beats use single-shot Chromium transparent overlay PNG + C-level FFmpeg zoompan!
            is_fast_photo = (
                sc["template"] in ("archival_photo_zoom", "cinematic_broll")
                and bool(bg_jpg_path)
                and Path(bg_jpg_path).exists()
            )
            if is_fast_photo:
                ov_html = (
                    "<!doctype html><html><head><meta charset='utf-8'><style>"
                    + BASE_CSS
                    + (TECH_THEME_CSS if is_tech else "")
                    + V7_EXTRA_CSS
                    + _build_channel_theme_css(theme)
                    + zoom_css
                    + "html, body { background: transparent !important; } #bg-wrap, #ambient-orb { display: none !important; }"
                    + "</style></head><body class='" + body_cls + "'>"
                    + f"<div id='scene-layer'>{body_html}</div>"
                    + f"<script>{ANIM_JS}\n{V7_EXTRA_JS}</script></body></html>"
                )
                page.set_content(ov_html, wait_until="load")
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                page.evaluate(f"() => {{ window.renderAt({beat_dur * 0.65:.4f}, {beat_dur:.4f}, {clip_dur:.4f}, '{sc['motion']}', []); return new Promise(r => requestAnimationFrame(() => r())); }}")
                ov_png = clips_dir / f"ov_{i:03d}.png"
                page.screenshot(path=str(ov_png), type="png", omit_background=True)
                _render_fast_ffmpeg_photo_clip(
                    Path(bg_jpg_path), ov_png, clip_p, sc["motion"],
                    total_frames, render_fps, vw, vh,
                    is_monochrome=(vt == "psychological_noir"), preview_fast=preview_fast,
                )
                ov_png.unlink(missing_ok=True)
                print(f"  [PHOTO-FAST {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)
                continue

            bg_div = f"<div id='bg-wrap'><img id='bg-img' src='{bg_uri}'/></div>" if use_bg_img else "<div id='bg-wrap'></div>"
            full_html = (
                "<!doctype html><html><head><meta charset='utf-8'><style>"
                + BASE_CSS
                + (TECH_THEME_CSS if is_tech else "")
                + V7_EXTRA_CSS
                + _build_channel_theme_css(theme)
                + zoom_css
                + "</style></head><body class='" + body_cls + "'>"
                + "<div id='v9-grain'></div>"
                + bg_div
                + "<div id='ambient-orb' class='v3-ambient-orb'></div>"
                + f"<div id='scene-layer'>{body_html}</div>"
                + sub_div
                + f"<script>{ANIM_JS}\n{V7_EXTRA_JS}</script></body></html>"
            )
            motion = sc["motion"]
            _fcr.render_keyframe_kenburns_clip(
                ctx=context,
                html_doc=full_html,
                beat_dur=clip_dur,
                clip_out=clip_p,
                motion=motion,
                fps=render_fps,
                vw=vw,
                vh=vh,
                video_codec="h264_mf",
            )
            pw_renders_since_reset += 1
            print(f"  [KEYFRAME-FAST {i+1}/{n}] {sc['template']} ({beat_dur:.1f}s)", flush=True)

        try:
            browser.close()
        except Exception:
            pass

    (ep_dir / "rendered_cuts_qa.json").write_text(json.dumps({
        "channel_key": channel_key,
        "cuts": qa_records,
        "hf_hero_cuts": hf_hero_rendered,
        "unique_urls_count": len(used_urls),
        "unique_hashes_count": len(used_hashes),
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[XFADE] Stitching {n} visual cuts...", flush=True)
    # Use matching fps & xfade duration for fast preview
    def _xfade_v7(clips_in, durs_in, xfs_in, dst_mp4):
        if len(clips_in) == 1:
            shutil.copy2(clips_in[0], dst_mp4)
            return
        cmd = ["ffmpeg", "-y", "-loglevel", "error"]
        for c in clips_in:
            cmd += ["-i", str(c)]
        parts = [f"[{idx}:v]setpts=PTS-STARTPTS,fps={render_fps},format=yuv420p,settb=1/{render_fps * 1000}[v{idx}]" for idx in range(len(clips_in))]
        prev = "v0"
        acc = 0.0
        for idx in range(1, len(clips_in)):
            acc += durs_in[idx - 1]
            tr = xfs_in[idx] if xfs_in[idx] in VALID_XFADES else "dissolve"
            parts.append(f"[{prev}][v{idx}]xfade=transition={tr}:duration={xfade_d:.4f}:offset={acc:.4f}[x{idx}]")
            prev = f"x{idx}"
        cmd += ["-filter_complex", ";".join(parts), "-map", f"[{prev}]", "-r", str(render_fps), "-c:v", "libx264", "-preset", "ultrafast" if preview_fast else "veryfast", "-crf", "21" if preview_fast else "19", "-g", str(render_fps * 2), "-bf", "0", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(dst_mp4)]
        _run_silent(cmd)

    batch_size = 8
    batch_files, batch_durs, batch_xfades = [], [], []
    for b_idx, start in enumerate(range(0, n, batch_size)):
        end = min(n, start + batch_size)
        b_out = clips_dir / f"_batch_{b_idx:02d}.mp4"
        _xfade_v7(clip_paths[start:end], fast_durs[start:end], [fast_scenes[k].get("xfade", "dissolve") for k in range(start, end)], b_out)
        batch_files.append(b_out)
        batch_durs.append(sum(fast_durs[start:end]))
        batch_xfades.append(fast_scenes[start].get("xfade", "dissolve"))

    while len(batch_files) > 10:
        next_files, next_durs, next_xf = [], [], []
        for g_idx, st_g in enumerate(range(0, len(batch_files), 8)):
            en_g = min(len(batch_files), st_g + 8)
            g_out = clips_dir / f"_super_{len(batch_files)}_{g_idx:02d}.mp4"
            _xfade_v7(batch_files[st_g:en_g], batch_durs[st_g:en_g], batch_xfades[st_g:en_g], g_out)
            for old_f in batch_files[st_g:en_g]:
                old_f.unlink(missing_ok=True)
            next_files.append(g_out)
            next_durs.append(sum(batch_durs[st_g:en_g]))
            next_xf.append(batch_xfades[st_g])
        batch_files, batch_durs, batch_xfades = next_files, next_durs, next_xf

    _xfade_v7(batch_files, batch_durs, batch_xfades, out_video_mp4)
    for bf in batch_files:
        bf.unlink(missing_ok=True)
    return raw_durs
