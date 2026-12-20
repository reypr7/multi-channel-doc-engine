"""
Hybrid High-CTR Thumbnail Engine (thumbnail_engine.py)
----------------------------------------------------
CPU-only (Intel HD Graphics 4000 safe) documentary thumbnail architecture:
  - Playwright (headless Chromium) for crisp typography, highlight boxes,
    curved SVG callout arrows, polaroids, and split seams
  - Pillow for contrast/rim-light/vignette/split-grading/magnifier crops/wireframe neural scans
  - rembg (`u2netp` CPU, cached) for clean subject cutouts
  - Vision-Gated >= 1000px real photography (ZERO watermarks, ZERO local diffusion)
  - Mobile-Size Gemini Vision CTR Audit on a realistic YouTube mobile-feed
    `preview_sheet.jpg` (thumbnails scaled to 320px width)

Outputs per episode:
  - thumb_A.jpg, thumb_B.jpg, thumb_C.jpg (1280x720, JPEG q=92, < 2.0 MB)
  - package_variants.json (3 paired curiosity-gap titles + audit scores + #1 pick)
  - preview_sheet.jpg (YouTube mobile-feed preview + Vision CTR audit scores)

CLI:
  python thumbnail_engine.py --test-all-5
  python thumbnail_engine.py generate <episode_dir> --channel archival_demo --title "..." --stat "$380M"
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageStat
from playwright.sync_api import sync_playwright

import src.llm.gemini_resilient_engine as _gre
import src.render.media_fetcher as media_fetcher
import src.llm.vision_media_gate as _vmg
BASE_DIR = Path(__file__).resolve().parent
CHANNELS_JSON = BASE_DIR / "config/demo_channels.example.json"
STYLE_LAB_PHOTOS = BASE_DIR / "tools" / "style_lab" / "multi_channel" / "assets" / "photos"
SCRIPTS_60S_JSON = BASE_DIR / "tools" / "style_lab" / "multi_channel" / "scripts_60s.json"
THUMB_LAB_DIR = BASE_DIR / "tools" / "thumb_lab"
SHARED_ASSET_CACHE = THUMB_LAB_DIR / "_shared_cache"

TARGET_SIZE = (1280, 720)
MAX_THUMB_BYTES = 2 * 1024 * 1024  # 2.0 MB YouTube hard cap
MIN_SOURCE_WIDTH = 1000

VISION_AUDIT_MODELS = [
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
]

_REMBG_SESSION = None
_AUDIT_KEY_CURSOR = 0

STOP_WORDS = {
    "a", "an", "the", "in", "on", "of", "to", "for", "and", "or", "is", "it",
    "its", "it's", "with", "by", "at", "from", "as", "into", "this", "that",
    "why", "how", "what", "when", "where", "who", "nobody", "every", "inside",
}


# ---------------------------------------------------------------------------
# 5-Channel Showcase Topic & Curiosity-Gap Variant Specs
# ---------------------------------------------------------------------------

SHOWCASE_SPECS: dict[str, dict[str, Any]] = {
    "archival_demo": {
        "topic": "Example Archival Geography Documentary",
        "title": "How Early Maritime Charts Solved Open-Ocean Navigation",
        "stat": "1761",
        "primary_subject": "Historical Subject",
        "photo_slots": {
            "portrait": ["subject_portrait.jpg"],
            "context": ["archival_map.jpg"],
            "detail": ["compass_instrument.jpg"],
        },
        "variants": {
            "A": {
                "angle": "editorial_plate_highlight",
                "thumb_line1": "LOST AT SEA",
                "thumb_highlight": "FIXED IN 1761",
                "thumb_text": "LOST AT SEA FIXED IN 1761",
                "title": "How One Brass Clock Changed Global Maritime Maps",
            },
            "B": {
                "angle": "year_stamp_contrast",
                "thumb_line1": "ZERO MAPS",
                "thumb_highlight": "TO GLOBAL GRID",
                "thumb_text": "ZERO MAPS TO GLOBAL GRID",
                "title": "The Engineering Race to Measure Longitude at Sea",
            },
        },
    },
    "noir_telemetry_demo": {
        "topic": "Example Systems Investigation Documentary",
        "title": "Tracing a Global Subsea Cable Fault Across Three Continents",
        "stat": "4.2 TB/s",
        "primary_subject": "Network Topology",
        "photo_slots": {
            "portrait": ["control_room.jpg"],
            "context": ["fiber_corridor.jpg"],
            "detail": ["switch_rack.jpg"],
        },
        "variants": {
            "A": {
                "angle": "telemetry_alert_card",
                "thumb_line1": "SIGNAL LOST",
                "thumb_highlight": "3800M DEEP",
                "thumb_text": "SIGNAL LOST 3800M DEEP",
                "title": "What Happens When a Transoceanic Fiber Trunk Goes Dark",
            },
            "B": {
                "angle": "split_metric_grid",
                "thumb_line1": "4.2 TB/s",
                "thumb_highlight": "REROUTED",
                "thumb_text": "4.2 TB/s REROUTED",
                "title": "How Backbone Routers Survive a Major Undersea Outage",
            },
        },
    },
}


# ---------------------------------------------------------------------------
# Helpers: Caching, Curiosity-Gap Validation, Asset Resolution (>= 1000px)
# ---------------------------------------------------------------------------

def _get_rembg_session():
    global _REMBG_SESSION
    if _REMBG_SESSION is None:
        import rembg

        _REMBG_SESSION = rembg.new_session("u2netp")
    return _REMBG_SESSION


def _load_channel_cfg(channel_key: str) -> dict[str, Any]:
    if not CHANNELS_JSON.exists():
        return {}
    try:
        raw = json.loads(CHANNELS_JSON.read_text(encoding="utf-8"))
        channels = raw.get("channels", raw) if isinstance(raw, dict) else {}
        return dict(channels.get(channel_key) or {})
    except Exception:
        return {}


def _content_words(text: str) -> set[str]:
    tokens = re.findall(r"[A-Za-z0-9$%.\-+']+", str(text or "").lower())
    out: set[str] = set()
    for t in tokens:
        t_clean = t.strip(".'-+")
        if not t_clean or t_clean in STOP_WORDS:
            continue
        out.add(t_clean)
    return out


def validate_curiosity_gap(thumb_text: str, title: str) -> tuple[bool, list[str]]:
    """
    Enforce 1-4 word thumbnail text cap AND zero content-word overlap with title
    so thumbnail text creates a curiosity gap instead of repeating the title.
    """
    words = re.findall(r"[A-Za-z0-9$%.\-+']+", str(thumb_text or "").strip())
    if not (1 <= len(words) <= 4):
        return False, [f"word_count={len(words)} (must be 1-4)"]
    overlap = sorted(_content_words(thumb_text) & _content_words(title))
    if overlap:
        return False, [f"repeats_title_words={overlap}"]
    return True, []


def _to_data_uri(img_source: Path | Image.Image) -> str:
    if isinstance(img_source, Image.Image):
        buf = io.BytesIO()
        img_source.convert("RGB").save(buf, format="JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    raw = img_source.read_bytes()
    ext = img_source.suffix.lower().lstrip(".")
    mime = "image/png" if ext == "png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _check_min_width(path: Path, min_width: int = MIN_SOURCE_WIDTH) -> bool:
    if not path.exists() or path.stat().st_size < 10_000:
        return False
    try:
        with Image.open(path) as im:
            return im.width >= min_width
    except Exception:
        return False


def _resolve_photo_slot(
    candidates: list[str],
    fallback_queries: list[str],
    spoken_line: str,
    cache_dir: Path,
    slot_tag: str,
) -> Path:
    """
    Resolve a >= 1000px photo from cached assets first, or fetch + Vision-Gate via
    `vision_media_gate` (`>= 1000px` enforced) if missing or undersized.
    """
    for name in candidates:
        for base in (SHARED_ASSET_CACHE, cache_dir, STYLE_LAB_PHOTOS):
            p = base / name
            if _check_min_width(p, MIN_SOURCE_WIDTH):
                return p

    # Need a fresh >= 1000px Vision-Gated photo
    _vmg.VISION_MODEL_CHAIN = ["gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-3.8-flash"]
    SHARED_ASSET_CACHE.mkdir(parents=True, exist_ok=True)
    reg = _vmg.UsedMediaRegistry()
    res = _vmg.fetch_vision_verified_asset(
        queries=fallback_queries,
        spoken_line=spoken_line,
        registry=reg,
        cache_dir=SHARED_ASSET_CACHE,
        expected_subject=slot_tag,
        min_score=8,
        max_candidates=4,
        min_width=MIN_SOURCE_WIDTH,
    )
    lp = res.get("local_path")
    if lp and _check_min_width(Path(lp), MIN_SOURCE_WIDTH):
        target = SHARED_ASSET_CACHE / f"{slot_tag}.jpg"
        with Image.open(lp) as im:
            im.convert("RGB").save(target, "JPEG", quality=92)
        return target

    # Graceful fallback to any >=1000px cached photo in STYLE_LAB_PHOTOS
    for p in sorted(STYLE_LAB_PHOTOS.glob("*.jpg")):
        if _check_min_width(p, MIN_SOURCE_WIDTH):
            return p
    raise FileNotFoundError(f"No >=1000px photo available for slot '{slot_tag}'")


def resolve_channel_photos(channel_key: str, spec: dict[str, Any], ep_cache: Path) -> dict[str, Path]:
    """Ensure every photo slot for a channel meets >= 1000px Vision-Gated quality."""
    slots = spec.get("photo_slots") or {}
    resolved: dict[str, Path] = {}

    fallback_map: dict[str, tuple[list[str], str]] = {
        "portrait": (
            [str(spec.get("primary_subject") or spec.get("topic") or "executive portrait")],
            f"Clear editorial portrait of {spec.get('primary_subject') or spec.get('topic')}.",
        ),
        "context": (
            ["Boeing 747 cargo freighter", "Semiconductor cleanroom"],
            "Industrial cargo logistics or semiconductor facility.",
        ),
        "fab": (
            ["Semiconductor wafer cleanroom", "Silicon wafer photolithography"],
            "Inside a semiconductor wafer cleanroom facility.",
        ),
        "racks": (
            ["Supercomputer server racks", "Data center aisle"],
            "High-density AI supercomputer server racks.",
        ),
        "ship": (
            ["Glomar Explorer ship", "Deep sea research vessel"],
            "Oceanic salvage vessel at sea.",
        ),
        "sub": (
            ["Soviet submarine K-129", "Cold War submarine ocean"],
            "Soviet Cold War ballistic missile submarine.",
        ),
        "vault": (
            ["Svalbard Global Seed Vault", "Arctic mountain bunker"],
            "Entrance to the Svalbard Global Seed Vault in Arctic snow.",
        ),
        "explorer": (
            ["Fridtjof Nansen portrait", "Arctic explorer archival"],
            "Historical portrait of an Arctic explorer.",
        ),
        "aerial": (
            ["Richat Structure ISS", "Arctic aerial mountain"],
            "Dramatic satellite view of Earth terrain anomaly.",
        ),
        "scan": (
            ["MRI brain scan", "Human brain MRI"],
            "Detailed axial or sagittal human brain MRI scan.",
        ),
    }

    for slot_name, file_list in slots.items():
        qs, line = fallback_map.get(
            slot_name,
            ([str(spec.get("topic") or channel_key)], f"Documentary photograph for {spec.get('topic')}"),
        )
        resolved[slot_name] = _resolve_photo_slot(list(file_list), qs, line, ep_cache, f"{channel_key}_{slot_name}")
    return resolved


# ---------------------------------------------------------------------------
# Pillow + rembg CPU Processing Primitives
# ---------------------------------------------------------------------------

def cutout_subject_with_rim(
    src_path: Path,
    out_png: Path,
    *,
    rim_rgb: tuple[int, int, int] = (245, 183, 49),
    rim_blur: int = 20,
    rim_strength: float = 0.85,
    contrast: float = 1.18,
    saturation: float = 1.05,
    grayscale: bool = False,
    bottom_fade: bool = True,
    tint_rgb: tuple[int, int, int] | None = None,
    tint_strength: float = 0.0,
) -> Path:
    """
    Run CPU `rembg` (`u2netp`) on `src_path`, boost local contrast, optionally
    color-grade to match background lighting, and smoothly fade the bottom edge.
    When `rim_strength <= 0`, produces a crisp halo-free cutout. Cached on disk.
    """
    key_sig = f"{src_path.name}_{src_path.stat().st_size}_{rim_rgb}_{rim_blur}_{rim_strength}_{contrast}_{saturation}_{grayscale}_{bottom_fade}_{tint_rgb}_{tint_strength}"
    h = hashlib.md5(key_sig.encode("utf-8")).hexdigest()[:10]
    cached = out_png.with_name(f"{out_png.stem}_{h}.png")
    if cached.exists() and cached.stat().st_size > 10_000:
        return cached

    with Image.open(src_path) as raw_im:
        im = raw_im.convert("RGB")
        # Resize working portrait to max 1100px tall for crisp fast CPU u2netp inference
        if im.height > 1100:
            im.thumbnail((1400, 1100), Image.Resampling.LANCZOS)
        if grayscale:
            im = ImageOps.grayscale(im).convert("RGB")
        if abs(saturation - 1.0) > 0.02 and not grayscale:
            im = ImageEnhance.Color(im).enhance(saturation)
        if abs(contrast - 1.0) > 0.02:
            im = ImageEnhance.Contrast(im).enhance(contrast)
        if tint_rgb and tint_strength > 0.0:
            im = Image.blend(im, Image.new("RGB", im.size, tint_rgb), min(0.65, tint_strength))
        im = ImageEnhance.Sharpness(im).enhance(1.18)

    import rembg

    rgba = rembg.remove(im, session=_get_rembg_session()).convert("RGBA")
    alpha = rgba.getchannel("A")
    bbox = alpha.getbbox()
    if bbox:
        pad = 16 if rim_strength <= 0.0 else 36
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(rgba.width, bbox[2] + pad)
        y1 = min(rgba.height, bbox[3] + pad)
        rgba = rgba.crop((x0, y0, x1, y1))
        alpha = rgba.getchannel("A")

    # Soften jagged 1px alpha fringe slightly
    smooth_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=0.7))
    if bottom_fade and rgba.height > 80:
        fade_h = int(rgba.height * 0.16)
        fade_mask = Image.new("L", rgba.size, 255)
        fdraw = ImageDraw.Draw(fade_mask)
        y_start = rgba.height - fade_h
        for idx_y in range(fade_h):
            v = int(255 * (1.0 - (idx_y / max(1, fade_h - 1))))
            fdraw.line([(0, y_start + idx_y), (rgba.width, y_start + idx_y)], fill=v)
        smooth_alpha = ImageChops.multiply(smooth_alpha, fade_mask)

    rgba.putalpha(smooth_alpha)

    if rim_strength > 0.0:
        glow_mask = smooth_alpha.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(radius=rim_blur))
        glow_alpha = glow_mask.point(lambda p: min(255, int(p * rim_strength)))
        glow_layer = Image.new("RGBA", rgba.size, (*rim_rgb, 0))
        glow_layer.putalpha(glow_alpha)
        composed = Image.alpha_composite(glow_layer, rgba)
    else:
        composed = rgba

    cached.parent.mkdir(parents=True, exist_ok=True)
    composed.save(cached, "PNG")
    return cached


def grade_background_photo(src_path: Path, out_jpg: Path, mode: str) -> Path:
    """Apply channel-specific Pillow color grading, split toning, blur, or vignette."""
    h = hashlib.md5(f"{src_path.name}_{src_path.stat().st_size}_{mode}".encode("utf-8")).hexdigest()[:10]
    cached = out_jpg.with_name(f"{out_jpg.stem}_{h}.jpg")
    if cached.exists() and cached.stat().st_size > 10_000:
        return cached

    with Image.open(src_path) as raw:
        im = ImageOps.fit(raw.convert("RGB"), TARGET_SIZE, method=Image.Resampling.LANCZOS)

    if mode == "dark_amber_blur":
        im = im.filter(ImageFilter.GaussianBlur(radius=5))
        im = ImageEnhance.Color(im).enhance(0.55)
        im = ImageEnhance.Contrast(im).enhance(1.28)
        im = ImageEnhance.Brightness(im).enhance(0.45)
        tint = Image.new("RGB", TARGET_SIZE, (34, 22, 10))
        im = Image.blend(im, tint, 0.30)
    elif mode == "crimson_noir":
        gray = ImageOps.grayscale(im)
        gray = ImageEnhance.Contrast(gray).enhance(1.38)
        gray = ImageEnhance.Brightness(gray).enhance(0.96)
        im = ImageOps.colorize(gray, black="#0A0406", mid="#8B1820", white="#FDE4E4")
    elif mode == "dramatic_mystery":
        im = ImageEnhance.Contrast(im).enhance(1.28)
        im = ImageEnhance.Color(im).enhance(1.12)
        im = ImageEnhance.Brightness(im).enhance(0.84)
    elif mode == "tech_dark_slate":
        im = ImageEnhance.Color(im).enhance(0.70)
        im = ImageEnhance.Contrast(im).enhance(1.32)
        im = ImageEnhance.Brightness(im).enhance(0.55)
    elif mode == "warm_amber_lit":
        im = ImageEnhance.Contrast(im).enhance(1.26)
        im = ImageEnhance.Brightness(im).enhance(0.95)
        gray = ImageOps.grayscale(im)
        amber = ImageOps.colorize(gray, black="#1C1004", mid="#B45309", white="#FDE68A")
        im = Image.blend(im, amber, 0.58)
    elif mode == "bright_tech_slate":
        im = ImageEnhance.Contrast(im).enhance(1.28)
        im = ImageEnhance.Brightness(im).enhance(1.05)
        im = ImageEnhance.Color(im).enhance(1.22)
    elif mode == "vivid_arctic_wonder":
        im = ImageEnhance.Contrast(im).enhance(1.30)
        im = ImageEnhance.Brightness(im).enhance(1.22)
        im = ImageEnhance.Color(im).enhance(1.25)
    elif mode == "crimson_teal_split":
        # High-contrast Beyond You split lighting (deep teal left -> intense crimson right)
        gray = ImageOps.grayscale(im)
        gray = ImageEnhance.Contrast(gray).enhance(1.42)
        teal_side = ImageOps.colorize(gray, black="#04151B", mid="#0D9488", white="#99F6E4")
        crimson_side = ImageOps.colorize(gray, black="#190408", mid="#BE123C", white="#FDA4AF")
        grad = Image.new("L", TARGET_SIZE)
        gdraw = ImageDraw.Draw(grad)
        for x in range(TARGET_SIZE[0]):
            t = max(0, min(255, int(255 * ((x - 320) / 640.0))))
            gdraw.line([(x, 0), (x, TARGET_SIZE[1])], fill=t)
        im = Image.composite(crimson_side, teal_side, grad)
        im = ImageEnhance.Brightness(im).enhance(1.04)
    elif mode == "neural_mri_grade":
        gray = ImageOps.grayscale(im)
        gray = ImageEnhance.Contrast(gray).enhance(1.55)
        im = ImageOps.colorize(gray, black="#060916", mid="#0F766E", white="#F472B6")
        im = ImageEnhance.Brightness(im).enhance(0.88)

    # Radial dark vignette (keeps edges and bottom-right safe zone dark)
    vig = Image.new("L", TARGET_SIZE, 255)
    draw = ImageDraw.Draw(vig)
    for step in range(45):
        inset = int(step * 8)
        val = int(75 + (180 * (step / 44)))
        draw.rectangle([inset, inset, TARGET_SIZE[0] - inset, TARGET_SIZE[1] - inset], outline=val, width=10)
    vig = vig.filter(ImageFilter.GaussianBlur(radius=48))
    dark_bg = Image.new("RGB", TARGET_SIZE, (5, 7, 11))
    im = Image.composite(im, dark_bg, vig)

    cached.parent.mkdir(parents=True, exist_ok=True)
    im.save(cached, "JPEG", quality=92)
    return cached


def detect_focal_subject_box(img_path: Path, target_desc: str) -> list[float] | None:
    """
    Ask Gemini Vision for the exact normalized [x, y, w, h] bounding box of a
    specific focal object on a 1280x720 background. Returns None if not clearly found.
    """
    global _AUDIT_KEY_CURSOR
    if not target_desc or not img_path.exists():
        return None
    b64_img = base64.b64encode(img_path.read_bytes()).decode("ascii")
    prompt = (
        f"Locate the exact bounding box of: '{target_desc}' in this 1280x720 image.\n"
        "Return STRICT JSON ONLY:\n"
        '{"found": <true|false>, "box": [<x_frac>, <y_frac>, <w_frac>, <h_frac>]}\n'
        "Where x_frac, y_frac, w_frac, h_frac are normalized floats in [0.0, 1.0]. "
        "Set found=false if the object is absent, ambiguous, or in the bottom-right corner."
    )
    keys = _gre.load_active_keys()
    for model_id in VISION_AUDIT_MODELS:
        for _ in range(min(3, len(keys))):
            key = keys[_AUDIT_KEY_CURSOR % len(keys)]
            _AUDIT_KEY_CURSOR += 1
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}"
            body = json.dumps({
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": "image/jpeg", "data": b64_img}},
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.1,
                    "maxOutputTokens": 200,
                    "responseMimeType": "application/json",
                },
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                parts = ((raw.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
                m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
                parsed = json.loads(m.group(1).strip() if m else txt)
                if isinstance(parsed, dict) and parsed.get("found") and isinstance(parsed.get("box"), list) and len(parsed["box"]) == 4:
                    bx = [float(v) for v in parsed["box"]]
                    if max(bx) > 1.0:
                        bx = [v / 1000.0 if max(bx) > 100 else v / 100.0 for v in bx]
                    cx = bx[0] + bx[2] / 2.0
                    cy = bx[1] + bx[3] / 2.0
                    # Reject if inside bottom-right safe zone or left text area
                    if cx >= 0.78 and cy >= 0.80:
                        return None
                    return bx
                return None
            except Exception:
                continue
    return None


def make_magnifier_lens(src_path: Path, out_png: Path, center: tuple[float, float] = (0.54, 0.48), zoom: float = 2.1, size: int = 320) -> Path:
    """Create a zoomed circular Pillow lens crop for `archival_demo` Variant C."""
    with Image.open(src_path) as raw:
        base = ImageOps.fit(raw.convert("RGB"), TARGET_SIZE, method=Image.Resampling.LANCZOS)
    cx = int(base.width * center[0])
    cy = int(base.height * center[1])
    half = int((size / zoom) / 2)
    crop = base.crop((max(0, cx - half), max(0, cy - half), min(base.width, cx + half), min(base.height, cy + half)))
    crop = crop.resize((size, size), Image.Resampling.LANCZOS)
    crop = ImageEnhance.Contrast(crop).enhance(1.22)
    crop = ImageEnhance.Sharpness(crop).enhance(1.25)

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(crop.convert("RGBA"), (0, 0), mask)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out.save(out_png, "PNG")
    return out_png


def make_50_50_neural_split(portrait_path: Path, mri_path: Path, out_jpg: Path, half_face_mode: bool = False) -> Path:
    """
    Build a razor-sharp 50/50 split image (`1280x720`) contrasting natural human
    portrait on the left vs. monochrome wireframe + glowing teal-magenta neural scan on the right.
    """
    with Image.open(portrait_path) as raw_p:
        p_rgb = raw_p.convert("RGB")
        # Frame face nicely in upper/middle area so bottom-right safe zone stays clear
        p_fit = ImageOps.fit(p_rgb, TARGET_SIZE, method=Image.Resampling.LANCZOS, centering=(0.5, 0.25))

    with Image.open(mri_path) as raw_m:
        m_fit = ImageOps.fit(raw_m.convert("RGB"), TARGET_SIZE, method=Image.Resampling.LANCZOS)

    # Left half: rich natural portrait with slight punchy contrast
    left_img = ImageEnhance.Contrast(p_fit).enhance(1.18)

    # Right half: wireframe edge map + glowing teal-magenta neural scan blend
    gray_p = ImageOps.grayscale(p_fit)
    edges = gray_p.filter(ImageFilter.FIND_EDGES)
    edges = ImageEnhance.Contrast(edges).enhance(2.4)
    edges = ImageOps.autocontrast(edges)

    mri_gray = ImageOps.grayscale(m_fit)
    mri_gray = ImageEnhance.Contrast(mri_gray).enhance(1.5)

    # Blend wireframe edges with brain MRI scan
    combined_l = ImageChops.screen(edges, ImageEnhance.Brightness(mri_gray).enhance(0.72))
    neural_right = ImageOps.colorize(combined_l, black="#060916", mid="#14F1D9", white="#EC4899")
    neural_right = ImageEnhance.Contrast(neural_right).enhance(1.22)

    canvas = left_img.copy()
    split_x = 640 if not half_face_mode else 740
    canvas.paste(neural_right.crop((split_x, 0, TARGET_SIZE[0], TARGET_SIZE[1])), (split_x, 0))

    # Dark bottom-left scrim for legible hook & dark bottom-right safe zone
    draw = ImageDraw.Draw(canvas, "RGBA")
    for y in range(470, 720):
        a = int(190 * ((y - 470) / 250.0))
        draw.line([(0, y), (TARGET_SIZE[0], y)], fill=(5, 7, 13, a))

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, "JPEG", quality=92)
    return out_jpg


# ---------------------------------------------------------------------------
# HTML Templates for Playwright 1280x720 Rendering (5 Distinct Channels x 3)
# ---------------------------------------------------------------------------

GOOGLE_FONTS_LINK = (
    '<link rel="preconnect" href="https://fonts.googleapis.com"/>'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
    'family=Barlow+Condensed:wght@700;800;900&family=Inter:wght@700;800;900&'
    'family=JetBrains+Mono:wght@700&family=Oswald:wght@700&display=swap"/>'
)


def _base_html(body_css: str, body_html: str) -> str:
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=1280,height=720"/>
{GOOGLE_FONTS_LINK}
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
html,body{{width:1280px;height:720px;overflow:hidden;position:relative;background:#07090F;font-family:'Inter','Segoe UI',sans-serif}}
.safe-br-scrim{{
  position:absolute;right:0;bottom:0;width:300px;height:150px;pointer-events:none;z-index:20;
  background:radial-gradient(ellipse at 100% 100%, rgba(4,6,10,0.82) 0%, rgba(4,6,10,0.35) 55%, transparent 100%);
}}
{body_css}
</style>
</head>
<body>
{body_html}
<div class="safe-br-scrim"></div>
</body>
</html>"""


def _build_archival_demo_html(variant_id: str, vspec: dict[str, Any], photos: dict[str, Path], work_dir: Path) -> str:
    portrait = photos["portrait"]
    context = photos.get("context") or portrait
    wafer = photos.get("wafer") or context

    if variant_id == "A":
        # Full-bleed warm amber/gold-lit silicon wafer backdrop + LARGE color-graded CEO right 55% (zero halo) + crisp white + yellow highlight box
        bg_uri = _to_data_uri(grade_background_photo(wafer, work_dir / "pe_a_bg_v2.jpg", "warm_amber_lit"))
        cut_uri = _to_data_uri(cutout_subject_with_rim(
            portrait, work_dir / "pe_a_cut_v2.png",
            rim_strength=0.0, contrast=1.22, saturation=1.08,
            bottom_fade=True, tint_rgb=(245, 165, 35), tint_strength=0.14,
        ))
        l1 = html.escape(vspec["thumb_line1"])
        hi = html.escape(vspec["thumb_highlight"])
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
        .amber-wash{position:absolute;inset:0;background:linear-gradient(95deg,rgba(18,11,3,0.88) 0%,rgba(28,16,4,0.52) 48%,rgba(245,158,11,0.16) 100%)}
        .cutout{position:absolute;right:28px;top:36px;height:645px;width:auto;object-fit:contain;z-index:4}
        .copy{position:absolute;left:56px;top:142px;width:650px;z-index:6}
        .l1{font-family:'Oswald','Impact',sans-serif;font-size:124px;line-height:0.94;font-weight:700;color:#FFFFFF;white-space:nowrap;text-shadow:0 8px 26px rgba(0,0,0,0.85);margin-bottom:18px}
        .hi-box{display:inline-block;background:#FACC15;color:#0A0A0C;font-family:'Oswald','Impact',sans-serif;font-size:112px;line-height:1.0;font-weight:700;padding:12px 28px;white-space:nowrap;transform:rotate(-1.5deg);box-shadow:0 16px 34px rgba(0,0,0,0.7)}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="amber-wash"></div>
        <img class="cutout" src="{cut_uri}"/>
        <div class="copy">
          <div class="l1">{l1}</div>
          <div class="hi-box">{hi}</div>
        </div>
        """
        return _base_html(css, body)

    if variant_id == "B":
        # Iconic high-contrast golden silicon wafer hero + bold 2-word financial hook + crisp financial arrow
        bg_uri = _to_data_uri(grade_background_photo(wafer, work_dir / "pe_b_bg_v2.jpg", "warm_amber_lit"))
        l1 = html.escape(vspec["thumb_line1"])
        l2 = html.escape(vspec["thumb_line2"])
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;filter:contrast(1.2) saturate(1.2)}
        .scrim{position:absolute;inset:0;background:linear-gradient(100deg,rgba(14,9,3,0.90) 0%,rgba(14,9,3,0.48) 52%,rgba(245,158,11,0.12) 100%)}
        .copy{position:absolute;left:58px;top:124px;width:620px;z-index:6}
        .l1{font-family:'Oswald','Impact',sans-serif;font-size:158px;line-height:0.88;font-weight:700;color:#FACC15;white-space:nowrap;text-shadow:0 12px 32px rgba(0,0,0,0.95)}
        .l2{font-family:'Oswald','Impact',sans-serif;font-size:148px;line-height:0.92;font-weight:700;color:#FFFFFF;white-space:nowrap;text-shadow:0 12px 32px rgba(0,0,0,0.95);margin-top:8px}
        svg.trend{position:absolute;right:56px;top:72px;width:540px;height:440px;z-index:5;filter:drop-shadow(0 12px 24px rgba(0,0,0,0.85))}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="scrim"></div>
        <svg class="trend" viewBox="0 0 540 440">
          <path d="M 40 360 L 180 280 L 290 315 L 470 75" fill="none" stroke="#EF4444" stroke-width="18" stroke-linecap="round" stroke-linejoin="round"/>
          <polygon points="495,48 430,72 478,114" fill="#EF4444"/>
        </svg>
        <div class="copy">
          <div class="l1">{l1}</div>
          <div class="l2">{l2}</div>
        </div>
        """
        return _base_html(css, body)

    # Variant C: Bright dramatic two-photo editorial split (giant cargo jet left vs golden silicon wafer right)
    bg_l_uri = _to_data_uri(grade_background_photo(context, work_dir / "pe_c_l_v2.jpg", "dramatic_mystery"))
    bg_r_uri = _to_data_uri(grade_background_photo(wafer, work_dir / "pe_c_r_v2.jpg", "warm_amber_lit"))
    l1 = html.escape(vspec["thumb_line1"])
    hi = html.escape(vspec["thumb_highlight"])
    css = """
    .half-l{position:absolute;left:0;top:0;width:640px;height:720px;overflow:hidden}
    .half-r{position:absolute;right:0;top:0;width:640px;height:720px;overflow:hidden}
    .half-l img,.half-r img{width:100%;height:100%;object-fit:cover}
    .tint-l{position:absolute;inset:0;background:linear-gradient(95deg,rgba(10,12,18,0.84) 0%,rgba(10,12,18,0.28) 100%)}
    .tint-r{position:absolute;inset:0;background:linear-gradient(265deg,rgba(20,12,4,0.20) 0%,rgba(20,12,4,0.45) 100%)}
    .seam{position:absolute;left:634px;top:0;bottom:0;width:12px;background:#FACC15;box-shadow:0 0 28px rgba(250,204,21,0.75);z-index:5}
    .copy{position:absolute;left:54px;top:140px;z-index:7}
    .l1{font-family:'Oswald','Impact',sans-serif;font-size:136px;line-height:0.92;font-weight:700;color:#FFFFFF;white-space:nowrap;text-shadow:0 12px 30px rgba(0,0,0,0.95);margin-bottom:18px}
    .hi{display:inline-block;background:#FACC15;color:#09090B;font-family:'Oswald','Impact',sans-serif;font-size:116px;line-height:1;font-weight:700;padding:12px 28px;white-space:nowrap;box-shadow:0 14px 32px rgba(0,0,0,0.85)}
    """
    body = f"""
    <div class="half-l"><img src="{bg_l_uri}"/><div class="tint-l"></div></div>
    <div class="half-r"><img src="{bg_r_uri}"/><div class="tint-r"></div></div>
    <div class="seam"></div>
    <div class="copy">
      <div class="l1">{l1}</div>
      <div class="hi">{hi}</div>
    </div>
    """
    return _base_html(css, body)


def _build_noir_telemetry_demo_html(variant_id: str, vspec: dict[str, Any], photos: dict[str, Path], work_dir: Path) -> str:
    portrait = photos["portrait"]
    portrait_alt = photos.get("portrait_alt") or portrait
    gpu = photos.get("gpu") or portrait
    wafer = photos.get("wafer") or gpu
    r_txt = html.escape(vspec["thumb_red"])
    w_txt = html.escape(vspec["thumb_white"])

    tech_icon = """<svg width="46" height="46" viewBox="0 0 48 48" fill="none">
      <rect x="12" y="12" width="24" height="24" rx="4" stroke="#E2E8F0" stroke-width="3"/>
      <rect x="19" y="19" width="10" height="10" fill="#EF4444"/>
      <path d="M18 4v8M30 4v8M18 36v8M30 36v8M4 18h8M4 30h8M36 18h8M36 30h8" stroke="#E2E8F0" stroke-width="3" stroke-linecap="round"/>
    </svg>"""

    if variant_id == "A":
        # True Fireship: Oversized bright expressive close-up portrait (75%+ height, zero halo) + bold giant crimson & white stacked text over subtle dark-slate tech bokeh/grid
        cut_uri = _to_data_uri(cutout_subject_with_rim(
            portrait, work_dir / "nf_a_cut_v2.png",
            rim_strength=0.0, contrast=1.24, saturation=1.04, bottom_fade=True,
        ))
        css = """
        body{background:radial-gradient(circle at 75% 42%,#1E293B 0%,#12151E 58%,#0B0D14 100%)}
        .grid{position:absolute;inset:0;background-image:linear-gradient(rgba(56,189,248,0.06) 1px,transparent 1px),linear-gradient(90deg,rgba(56,189,248,0.06) 1px,transparent 1px);background-size:48px 48px}
        .bokeh{position:absolute;right:90px;top:60px;width:540px;height:540px;border-radius:50%;background:radial-gradient(circle,rgba(56,189,248,0.22) 0%,rgba(239,68,68,0.12) 48%,transparent 72%)}
        .cutout{position:absolute;right:24px;top:24px;height:660px;width:auto;object-fit:contain;z-index:4}
        .icon{position:absolute;left:56px;top:46px;z-index:6}
        .copy{position:absolute;left:56px;top:144px;z-index:6}
        .red{font-family:'Barlow Condensed','Impact',sans-serif;font-size:158px;line-height:0.86;font-weight:900;color:#EF4444;white-space:nowrap;text-shadow:0 8px 26px rgba(0,0,0,0.85)}
        .white{font-family:'Barlow Condensed','Impact',sans-serif;font-size:146px;line-height:0.90;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 8px 26px rgba(0,0,0,0.85);margin-top:8px}
        .stamp{position:absolute;left:58px;bottom:40px;font-family:'JetBrains Mono',monospace;font-size:20px;letter-spacing:0.26em;color:#CBD5E1;border-left:4px solid #EF4444;padding-left:14px;z-index:6}
        """
        body = f"""
        <div class="grid"></div>
        <div class="bokeh"></div>
        <div class="icon">{tech_icon}</div>
        <img class="cutout" src="{cut_uri}"/>
        <div class="copy">
          <div class="red">{r_txt}</div>
          <div class="white">{w_txt}</div>
        </div>
        <div class="stamp">Noir Telemetry Demo</div>
        """
        return _base_html(css, body)

    if variant_id == "B":
        # Bright unmistakable glowing AI GPU hardware macro + bold red/white hook
        bg_uri = _to_data_uri(grade_background_photo(gpu, work_dir / "nf_b_bg_v2.jpg", "bright_tech_slate"))
        css = """
        body{background:#111520}
        .bg{position:absolute;right:0;top:0;width:960px;height:720px;object-fit:cover;filter:contrast(1.18) brightness(1.12) saturate(1.18)}
        .scrim{position:absolute;inset:0;background:linear-gradient(95deg,#0D111A 26%,rgba(13,17,26,0.78) 48%,rgba(13,17,26,0.08) 100%)}
        .icon{position:absolute;left:56px;top:46px;z-index:6}
        .copy{position:absolute;left:56px;top:148px;z-index:6}
        .red{font-family:'Barlow Condensed','Impact',sans-serif;font-size:152px;line-height:0.88;font-weight:900;color:#EF4444;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.9)}
        .white{font-family:'Barlow Condensed','Impact',sans-serif;font-size:152px;line-height:0.90;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.9);margin-top:8px}
        .stamp{position:absolute;left:58px;bottom:40px;font-family:'JetBrains Mono',monospace;font-size:20px;letter-spacing:0.26em;color:#CBD5E1;border-left:4px solid #00E5FF;padding-left:14px;z-index:6}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="scrim"></div>
        <div class="icon">{tech_icon}</div>
        <div class="copy">
          <div class="red">{r_txt}</div>
          <div class="white">{w_txt}</div>
        </div>
        <div class="stamp">Noir Telemetry Demo</div>
        """
        return _base_html(css, body)

    # Variant C: Bright silicon wafer backdrop + oversized Sam Altman close-up right (zero halo) + bold cyan/white hook
    bg_uri = _to_data_uri(grade_background_photo(wafer, work_dir / "nf_c_bg_v2.jpg", "bright_tech_slate"))
    cut_uri = _to_data_uri(cutout_subject_with_rim(
        portrait_alt, work_dir / "nf_c_cut_v2.png",
        rim_strength=0.0, contrast=1.22, saturation=1.02, bottom_fade=True,
        tint_rgb=(14, 165, 233), tint_strength=0.10,
    ))
    css = """
    .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;filter:contrast(1.18) brightness(0.82)}
    .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(8,12,24,0.90) 0%,rgba(8,12,24,0.62) 48%,rgba(14,165,233,0.14) 100%)}
    .cutout{position:absolute;right:26px;top:24px;height:660px;width:auto;object-fit:contain;z-index:4}
    .icon{position:absolute;left:56px;top:46px;z-index:6}
    .copy{position:absolute;left:56px;top:150px;z-index:6}
    .red{font-family:'Barlow Condensed','Impact',sans-serif;font-size:146px;line-height:0.88;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.9)}
    .white{font-family:'Barlow Condensed','Impact',sans-serif;font-size:152px;line-height:0.90;font-weight:900;color:#38BDF8;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.9);margin-top:8px}
    .stamp{position:absolute;left:58px;bottom:40px;font-family:'JetBrains Mono',monospace;font-size:20px;letter-spacing:0.26em;color:#CBD5E1;border-left:4px solid #38BDF8;padding-left:14px;z-index:6}
    """
    body = f"""
    <img class="bg" src="{bg_uri}"/>
    <div class="scrim"></div>
    <div class="icon">{tech_icon}</div>
    <img class="cutout" src="{cut_uri}"/>
    <div class="copy">
      <div class="red">{r_txt}</div>
      <div class="white">{w_txt}</div>
    </div>
    <div class="stamp">Noir Telemetry Demo</div>
    """
    return _base_html(css, body)


def _build_noir_telemetry_demo_html(variant_id: str, vspec: dict[str, Any], photos: dict[str, Path], work_dir: Path) -> str:
    portrait = photos["portrait"]
    ship = photos.get("ship") or portrait
    sub = photos.get("sub") or ship

    if variant_id == "A":
        # Mighty Monk Noir: deep crimson moody lighting over archival portrait + crisp white top kicker + huge red-gradient display + 3 tilted mini polaroid evidence thumbnails bottom-left
        hh_solo = work_dir / "otb_hh_solo.jpg"
        if not hh_solo.exists():
            with Image.open(portrait) as im_hh:
                w_hh, h_hh = im_hh.size
                # Focus cleanly on Howard Hughes in the archival frame
                crop_hh = im_hh.convert("RGB").crop((int(w_hh * 0.25), int(h_hh * 0.02), int(w_hh * 0.60), int(h_hh * 0.94)))
                crop_hh.resize((1280, 1280 * crop_hh.height // max(1, crop_hh.width)), Image.Resampling.LANCZOS).save(hh_solo, "JPEG", quality=92)
        bg_uri = _to_data_uri(grade_background_photo(hh_solo, work_dir / "otb_a_bg.jpg", "crimson_noir"))
        p1_uri = _to_data_uri(ImageOps.fit(Image.open(ship).convert("RGB"), (300, 210), Image.Resampling.LANCZOS))
        p2_uri = _to_data_uri(ImageOps.fit(Image.open(sub).convert("RGB"), (300, 210), Image.Resampling.LANCZOS))
        p3_uri = _to_data_uri(ImageOps.fit(ImageOps.grayscale(Image.open(hh_solo)).convert("RGB"), (300, 210), Image.Resampling.LANCZOS))
        kicker = html.escape(vspec["kicker"])
        disp = html.escape(vspec["thumb_display"])
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:55% 18%}
        .scrim{position:absolute;inset:0;background:linear-gradient(180deg,rgba(8,3,5,0.86) 0%,rgba(22,4,8,0.22) 48%,rgba(8,3,5,0.84) 100%)}
        .top-copy{position:absolute;left:56px;right:56px;top:36px;text-align:center;z-index:6}
        .kicker{font-family:'Inter',sans-serif;font-size:26px;font-weight:900;letter-spacing:0.34em;color:#F8FAFC;margin-bottom:6px;text-shadow:0 4px 16px rgba(0,0,0,0.95)}
        .disp{font-family:'Barlow Condensed','Impact',sans-serif;font-size:134px;line-height:0.92;font-weight:900;
          background:linear-gradient(180deg,#FFFFFF 12%,#FCA5A5 48%,#DC2626 95%);
          -webkit-background-clip:text;-webkit-text-fill-color:transparent;
          filter:drop-shadow(0 10px 24px rgba(0,0,0,0.95))}
        .polaroids{position:absolute;left:46px;bottom:34px;display:flex;gap:14px;z-index:7}
        .pol{width:176px;background:#F4EFE6;padding:8px 8px 24px 8px;box-shadow:0 16px 34px rgba(0,0,0,0.9)}
        .pol img{width:100%;height:112px;object-fit:cover;display:block;filter:contrast(1.15)}
        .pol span{display:block;margin-top:6px;font-family:'JetBrains Mono',monospace;font-size:12px;font-weight:700;color:#1F2937;text-align:center;letter-spacing:0.08em}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="scrim"></div>
        <div class="top-copy">
          <div class="kicker">{kicker}</div>
          <div class="disp">{disp}</div>
        </div>
        <div class="polaroids">
          <div class="pol" style="transform:rotate(-6deg)"><img src="{p1_uri}"/><span>GLOMAR-74</span></div>
          <div class="pol" style="transform:rotate(3deg);margin-top:-10px"><img src="{p2_uri}"/><span>K-129 // PAC</span></div>
          <div class="pol" style="transform:rotate(-3deg)"><img src="{p3_uri}"/><span>CIA-MEMO</span></div>
        </div>
        """
        return _base_html(css, body)

    if variant_id == "B":
        # Beyond You noir: dramatic centered cutout + crimson wash + WHY | HIM split bar
        hh_solo = work_dir / "otb_hh_solo.jpg"
        if not hh_solo.exists():
            with Image.open(portrait) as im_hh:
                w_hh, h_hh = im_hh.size
                crop_hh = im_hh.convert("RGB").crop((int(w_hh * 0.25), int(h_hh * 0.02), int(w_hh * 0.60), int(h_hh * 0.94)))
                crop_hh.resize((1280, 1280 * crop_hh.height // max(1, crop_hh.width)), Image.Resampling.LANCZOS).save(hh_solo, "JPEG", quality=92)
        bg_uri = _to_data_uri(grade_background_photo(ship, work_dir / "otb_b_bg.jpg", "crimson_noir"))
        cut_uri = _to_data_uri(cutout_subject_with_rim(hh_solo, work_dir / "otb_b_cut.png", rim_rgb=(220, 38, 38), rim_blur=24, rim_strength=0.92, contrast=1.32, grayscale=True))
        kicker = html.escape(vspec["kicker"])
        sl = html.escape(vspec["split_left"])
        sr = html.escape(vspec["split_right"])
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0.42}
        .crimson-wash{position:absolute;inset:0;background:radial-gradient(circle at 58% 44%,rgba(220,38,38,0.34) 0%,rgba(10,5,7,0.92) 70%)}
        .cutout{position:absolute;left:50%;top:42px;transform:translateX(-28%);height:570px;z-index:4;filter:drop-shadow(0 14px 30px rgba(0,0,0,0.95))}
        .kicker{position:absolute;left:64px;top:72px;font-family:'JetBrains Mono',monospace;font-size:24px;letter-spacing:0.32em;color:#FCA5A5;z-index:6}
        .split-bar{position:absolute;left:60px;top:245px;display:flex;align-items:center;gap:18px;z-index:7}
        .sl{font-family:'Barlow Condensed','Impact',sans-serif;font-size:154px;font-weight:900;color:#FFFFFF;line-height:0.9;text-shadow:0 12px 30px rgba(0,0,0,0.95)}
        .divider{width:10px;height:142px;background:#DC2626;box-shadow:0 0 22px rgba(220,38,38,0.85)}
        .sr{font-family:'Barlow Condensed','Impact',sans-serif;font-size:154px;font-weight:900;color:#EF4444;line-height:0.9;text-shadow:0 12px 30px rgba(0,0,0,0.95)}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="crimson-wash"></div>
        <img class="cutout" src="{cut_uri}"/>
        <div class="kicker">{kicker}</div>
        <div class="split-bar">
          <span class="sl">{sl}</span>
          <span class="divider"></span>
          <span class="sr">{sr}</span>
        </div>
        """
        return _base_html(css, body)

    # Variant C: Deep-sea case file reveal with red circle callout + bottom-left polaroids
    bg_uri = _to_data_uri(grade_background_photo(ship, work_dir / "otb_c_bg.jpg", "crimson_noir"))
    p1_uri = _to_data_uri(ImageOps.fit(Image.open(sub).convert("RGB"), (280, 195), Image.Resampling.LANCZOS))
    p2_uri = _to_data_uri(ImageOps.fit(Image.open(portrait).convert("RGB"), (280, 195), Image.Resampling.LANCZOS))
    kicker = html.escape(vspec["kicker"])
    disp = html.escape(vspec["thumb_display"])
    css = """
    .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
    .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(7,4,6,0.92) 0%,rgba(12,5,7,0.58) 54%,rgba(12,5,7,0.22) 100%)}
    .copy{position:absolute;left:56px;top:64px;width:620px;z-index:6}
    .kicker{display:inline-block;background:#DC2626;color:#fff;font-family:'JetBrains Mono',monospace;font-size:20px;letter-spacing:0.22em;padding:6px 14px;margin-bottom:16px}
    .disp{font-family:'Barlow Condensed','Impact',sans-serif;font-size:122px;line-height:0.92;font-weight:900;color:#F8FAFC;text-shadow:0 10px 28px rgba(0,0,0,0.95)}
    .polaroids{position:absolute;left:52px;bottom:34px;display:flex;gap:16px;z-index:7}
    .pol{width:178px;background:#F4EFE6;padding:8px 8px 22px 8px;box-shadow:0 16px 32px rgba(0,0,0,0.9)}
    .pol img{width:100%;height:110px;object-fit:cover;display:block}
    svg.call{position:absolute;inset:0;width:1280px;height:720px;z-index:5}
    """
    body = f"""
    <img class="bg" src="{bg_uri}"/>
    <div class="scrim"></div>
    <svg class="call" viewBox="0 0 1280 720">
      <circle cx="885" cy="330" r="125" fill="none" stroke="#EF4444" stroke-width="7"/>
      <path d="M 605 255 Q 705 215 760 280" fill="none" stroke="#EF4444" stroke-width="7" stroke-linecap="round"/>
      <polygon points="768,288 742,282 758,262" fill="#EF4444"/>
    </svg>
    <div class="copy">
      <div class="kicker">{kicker}</div>
      <div class="disp">{disp}</div>
    </div>
    <div class="polaroids">
      <div class="pol" style="transform:rotate(-5deg)"><img src="{p1_uri}"/></div>
      <div class="pol" style="transform:rotate(4deg)"><img src="{p2_uri}"/></div>
    </div>
    """
    return _base_html(css, body)


def _build_archival_demo_html(variant_id: str, vspec: dict[str, Any], photos: dict[str, Path], work_dir: Path) -> str:
    vault = photos["vault"]
    aerial = photos.get("aerial") or vault

    if variant_id == "A":
        # Vivid, bright full-bleed Arctic vault exterior + Vision-targeted red circle/arrow locked onto the glowing entrance door
        graded_p = grade_background_photo(vault, work_dir / "cu_a_bg_v2.jpg", "vivid_arctic_wonder")
        bg_uri = _to_data_uri(graded_p)
        tag = html.escape(vspec["tag"])
        box = detect_focal_subject_box(graded_p, vspec.get("target_desc", ""))
        circle_svg = ""
        if box:
            cx = int((box[0] + box[2] / 2.0) * 1280)
            cy = int((box[1] + box[3] / 2.0) * 720)
            rad = max(72, min(145, int(max(box[2] * 1280, box[3] * 720) * 0.62)))
            circle_svg = f"""
            <svg class="mystery" viewBox="0 0 1280 720">
              <defs><filter id="redglow"><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
              <circle cx="{cx}" cy="{cy}" r="{rad}" fill="none" stroke="#EF4444" stroke-width="9" filter="url(#redglow)"/>
              <path d="M 355 182 Q {max(420, cx - 160)} {min(520, cy + 75)} {cx - rad - 16} {cy + 6}" fill="none" stroke="#EF4444" stroke-width="10" stroke-linecap="round" filter="url(#redglow)"/>
              <polygon points="{cx - rad - 4},{cy + 8} {cx - rad - 42},{cy - 14} {cx - rad - 32},{cy + 26}" fill="#EF4444"/>
            </svg>"""
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
        .scrim{position:absolute;inset:0;background:linear-gradient(125deg,rgba(12,10,8,0.48) 0%,rgba(12,10,8,0.06) 55%,rgba(12,10,8,0.16) 100%)}
        .tag{position:absolute;left:56px;top:58px;background:#FACC15;color:#111827;font-family:'Oswald','Impact',sans-serif;font-size:92px;line-height:1;font-weight:700;padding:14px 32px;white-space:nowrap;transform:rotate(-2deg);box-shadow:0 16px 34px rgba(0,0,0,0.65);z-index:7}
        svg.mystery{position:absolute;inset:0;width:1280px;height:720px;z-index:6}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="scrim"></div>
        {circle_svg}
        <div class="tag">{tag}</div>
        """
        return _base_html(css, body)

    if variant_id == "B":
        # Mighty Monk-inspired epic top-centered banner over vivid full-bleed Arctic mountain mystery (amber/white gradient)
        bg_uri = _to_data_uri(grade_background_photo(vault, work_dir / "cu_b_bg_v2.jpg", "vivid_arctic_wonder"))
        kicker = html.escape(vspec["kicker"])
        disp = html.escape(vspec["thumb_display"])
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
        .scrim{position:absolute;inset:0;background:linear-gradient(180deg,rgba(16,12,8,0.88) 0%,rgba(16,12,8,0.22) 44%,rgba(16,12,8,0.18) 100%)}
        .top-copy{position:absolute;left:48px;right:48px;top:34px;text-align:center;z-index:6}
        .kicker{font-family:'Inter',sans-serif;font-size:26px;font-weight:900;letter-spacing:0.32em;color:#FDE68A;margin-bottom:6px;text-shadow:0 4px 16px rgba(0,0,0,0.95)}
        .disp{font-family:'Barlow Condensed','Impact',sans-serif;font-size:132px;line-height:0.92;font-weight:900;white-space:nowrap;
          background:linear-gradient(180deg,#FFFFFF 18%,#FDE047 62%,#F59E0B 100%);
          -webkit-background-clip:text;-webkit-text-fill-color:transparent;
          filter:drop-shadow(0 10px 24px rgba(0,0,0,0.95))}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <div class="scrim"></div>
        <div class="top-copy">
          <div class="kicker">{kicker}</div>
          <div class="disp">{disp}</div>
        </div>
        """
        return _base_html(css, body)

    # Variant C: Dramatic aerial/landmark mystery + Vision-targeted focal ring (no floating headshots) + bold 2-word mystery hook
    graded_p = grade_background_photo(aerial, work_dir / "cu_c_bg_v2.jpg", "vivid_arctic_wonder")
    bg_uri = _to_data_uri(graded_p)
    l1 = html.escape(vspec["thumb_line1"])
    l2 = html.escape(vspec["thumb_line2"])
    box = detect_focal_subject_box(graded_p, vspec.get("target_desc", ""))
    circle_svg = ""
    if box:
        cx = int((box[0] + box[2] / 2.0) * 1280)
        cy = int((box[1] + box[3] / 2.0) * 720)
        rad = max(75, min(145, int(max(box[2] * 1280, box[3] * 720) * 0.55)))
        circle_svg = f"""
        <svg class="mystery" viewBox="0 0 1280 720">
          <circle cx="{cx}" cy="{cy}" r="{rad}" fill="none" stroke="#EF4444" stroke-width="9"/>
        </svg>"""
    css = """
    .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
    .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(14,10,7,0.88) 0%,rgba(14,10,7,0.36) 52%,rgba(14,10,7,0.12) 100%)}
    .copy{position:absolute;left:56px;top:148px;z-index:7}
    .l1{font-family:'Oswald','Impact',sans-serif;font-size:152px;line-height:0.88;font-weight:700;color:#FACC15;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.95)}
    .l2{font-family:'Oswald','Impact',sans-serif;font-size:152px;line-height:0.92;font-weight:700;color:#FFFFFF;white-space:nowrap;text-shadow:0 10px 28px rgba(0,0,0,0.95);margin-top:6px}
    svg.mystery{position:absolute;inset:0;width:1280px;height:720px;z-index:6}
    """
    body = f"""
    <img class="bg" src="{bg_uri}"/>
    <div class="scrim"></div>
    {circle_svg}
    <div class="copy">
      <div class="l1">{l1}</div>
      <div class="l2">{l2}</div>
    </div>
    """
    return _base_html(css, body)


def _make_backlit_silhouette_neural(portrait_path: Path, mri_path: Path, out_jpg: Path) -> Path:
    """
    Create an atmospheric dark-teal backlit human head silhouette with glowing
    cyan/magenta neural pathways blended in `screen` mode inside the silhouette.
    """
    cut_p = cutout_subject_with_rim(portrait_path, out_jpg.with_name("nx_sil_cut.png"), rim_strength=0.0, bottom_fade=True)
    with Image.open(cut_p) as c_im:
        c_rgba = c_im.convert("RGBA")
        # Scale large (88% height) and place on right-center
        target_h = 640
        target_w = int(c_rgba.width * (target_h / max(1, c_rgba.height)))
        c_rgba = c_rgba.resize((target_w, target_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", TARGET_SIZE, (4, 18, 26))
    # Atmospheric teal radial backlight
    glow = Image.new("RGB", TARGET_SIZE, (4, 18, 26))
    gdraw = ImageDraw.Draw(glow)
    cx_g, cy_g = 860, 340
    for r in range(380, 20, -12):
        t = 1.0 - (r / 380.0)
        col = (int(6 + 18 * t), int(38 + 145 * t), int(52 + 150 * t))
        gdraw.ellipse([cx_g - r, cy_g - r, cx_g + r, cy_g + r], fill=col)
    canvas = glow.filter(ImageFilter.GaussianBlur(radius=24))

    # Build silhouette alpha on 1280x720 canvas
    sil_alpha = Image.new("L", TARGET_SIZE, 0)
    px_x = 1280 - target_w - 60
    px_y = 720 - target_h
    sil_alpha.paste(c_rgba.getchannel("A"), (px_x, px_y))

    # Dark silhouette body
    sil_dark = Image.new("RGB", TARGET_SIZE, (7, 13, 22))
    canvas = Image.composite(sil_dark, canvas, sil_alpha)

    # Glowing neural MRI pathways strictly inside the head silhouette (screen blend)
    with Image.open(mri_path) as m_raw:
        m_gray = ImageOps.grayscale(ImageOps.fit(m_raw.convert("RGB"), (560, 560), Image.Resampling.LANCZOS))
        m_gray = ImageEnhance.Contrast(m_gray).enhance(1.85)
        m_col = ImageOps.colorize(m_gray, black="#000000", mid="#14F1D9", white="#EC4899")
    m_layer = Image.new("RGB", TARGET_SIZE, (0, 0, 0))
    m_layer.paste(m_col, (px_x + max(0, (target_w - 560) // 2), px_y + 18))
    m_masked = Image.composite(m_layer, Image.new("RGB", TARGET_SIZE, (0, 0, 0)), sil_alpha)
    canvas = ImageChops.screen(canvas, m_masked)

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, "JPEG", quality=92)
    return out_jpg


def _build_archival_demo_html(variant_id: str, vspec: dict[str, Any], photos: dict[str, Path], work_dir: Path) -> str:
    portrait = photos["portrait"]
    eye = photos.get("eye") or portrait
    scan = photos.get("scan") or portrait
    l1 = html.escape(vspec["thumb_line1"])
    l2 = html.escape(vspec.get("thumb_line2") or "")

    if variant_id == "A":
        # Beyond You cinematic psychology drama: large intense close-up portrait with crimson/teal split lighting + synapse light overlay in screen mode + bold 1-2 word hook
        bg_uri = _to_data_uri(grade_background_photo(portrait, work_dir / "nx_a_bg_v2.jpg", "crimson_teal_split"))
        mri_uri = _to_data_uri(grade_background_photo(scan, work_dir / "nx_a_syn_v2.jpg", "neural_mri_grade"))
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:60% 18%}
        .syn{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;mix-blend-mode:screen;opacity:0.32}
        .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(6,12,18,0.88) 0%,rgba(6,12,18,0.34) 52%,rgba(20,4,10,0.18) 100%)}
        .hook{position:absolute;left:56px;bottom:76px;z-index:7}
        .l1{font-family:'Barlow Condensed','Impact',sans-serif;font-size:158px;line-height:0.88;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 12px 32px rgba(0,0,0,0.95)}
        """
        body = f"""
        <img class="bg" src="{bg_uri}"/>
        <img class="syn" src="{mri_uri}"/>
        <div class="scrim"></div>
        <div class="hook"><div class="l1">{l1}</div></div>
        """
        return _base_html(css, body)

    if variant_id == "B":
        # Atmospheric dark-teal backlit human silhouette with glowing cyan/magenta neural pathways inside head
        sil_uri = _to_data_uri(_make_backlit_silhouette_neural(portrait, scan, work_dir / "nx_b_sil_v2.jpg"))
        css = """
        .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
        .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(4,12,18,0.84) 0%,rgba(4,12,18,0.22) 56%,transparent 100%)}
        .hook{position:absolute;left:56px;bottom:64px;z-index:7}
        .l1{font-family:'Barlow Condensed','Impact',sans-serif;font-size:146px;line-height:0.88;font-weight:900;color:#14F1D9;white-space:nowrap;text-shadow:0 10px 30px rgba(0,0,0,0.95)}
        .l2{font-family:'Barlow Condensed','Impact',sans-serif;font-size:146px;line-height:0.90;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 10px 30px rgba(0,0,0,0.95);margin-top:4px}
        """
        body = f"""
        <img class="bg" src="{sil_uri}"/>
        <div class="scrim"></div>
        <div class="hook">
          <div class="l1">{l1}</div>
          <div class="l2">{l2}</div>
        </div>
        """
        return _base_html(css, body)

    # Variant C: Dramatic macro human eye iris graded in teal/crimson split lighting + sharp bold 2-word hook
    bg_uri = _to_data_uri(grade_background_photo(eye, work_dir / "nx_c_eye_v2.jpg", "crimson_teal_split"))
    css = """
    .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
    .scrim{position:absolute;inset:0;background:linear-gradient(95deg,rgba(6,10,16,0.88) 0%,rgba(6,10,16,0.28) 54%,rgba(6,10,16,0.10) 100%)}
    .hook{position:absolute;left:56px;bottom:64px;z-index:7}
    .l1{font-family:'Barlow Condensed','Impact',sans-serif;font-size:152px;line-height:0.88;font-weight:900;color:#FFFFFF;white-space:nowrap;text-shadow:0 12px 32px rgba(0,0,0,0.95)}
    .l2{font-family:'Barlow Condensed','Impact',sans-serif;font-size:152px;line-height:0.90;font-weight:900;color:#EC4899;white-space:nowrap;text-shadow:0 12px 32px rgba(0,0,0,0.95);margin-top:4px}
    """
    body = f"""
    <img class="bg" src="{bg_uri}"/>
    <div class="scrim"></div>
    <div class="hook">
      <div class="l1">{l1}</div>
      <div class="l2">{l2}</div>
    </div>
    """
    return _base_html(css, body)


CHANNEL_HTML_BUILDERS = {
    "archival_demo": _build_archival_demo_html,
    "noir_telemetry_demo": _build_noir_telemetry_demo_html,
}


# ---------------------------------------------------------------------------
# Playwright Rendering & JPEG Compression (< 2.0 MB, exact 1280x720)
# ---------------------------------------------------------------------------

def _save_jpeg_under_limit(png_bytes: bytes, out_jpg: Path, quality: int = 92) -> int:
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = im.convert("RGB")
        if rgb.size != TARGET_SIZE:
            rgb = rgb.resize(TARGET_SIZE, Image.Resampling.LANCZOS)
        q = quality
        while q >= 72:
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
            data = buf.getvalue()
            if len(data) <= MAX_THUMB_BYTES or q == 72:
                out_jpg.parent.mkdir(parents=True, exist_ok=True)
                out_jpg.write_bytes(data)
                return len(data)
            q -= 4
    return out_jpg.stat().st_size


def _render_html_to_bytes(page: Any, html_str: str, width: int = 1280, height: int = 720) -> bytes:
    page.set_viewport_size({"width": width, "height": height})
    page.set_content(html_str, wait_until="domcontentloaded", timeout=15000)
    try:
        page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
    except Exception:
        pass
    page.wait_for_timeout(120)
    return page.screenshot(type="png")


# ---------------------------------------------------------------------------
# Mobile-Size YouTube Feed Preview Sheet + Gemini Vision CTR Audit
# ---------------------------------------------------------------------------

def render_mobile_preview_sheet(
    page: Any,
    channel_key: str,
    channel_name: str,
    handle: str,
    variants_info: dict[str, dict[str, Any]],
    out_jpg: Path,
    audit_result: dict[str, Any] | None = None,
) -> Path:
    """
    Build a realistic YouTube dark-mode mobile-feed preview sheet (`preview_sheet.jpg`)
    with each thumbnail scaled to 320px width alongside its paired title + `12:48`
    duration badge overlay in the bottom-right corner.
    """
    initials = "".join(w[0] for w in channel_name.split()[:2]).upper() or "CH"
    best_var = (audit_result or {}).get("best_variant", "")
    v_scores = (audit_result or {}).get("variants") or {}

    rows_html = []
    for vid in ("A", "B", "C"):
        v = variants_info[vid]
        t_uri = _to_data_uri(Path(v["thumbnail_path"]))
        title = html.escape(v["title"])
        ttext = html.escape(v["thumbnail_text"])
        sc = v_scores.get(vid) or {}
        score_badge = ""
        if sc:
            ov = sc.get("overall", "")
            is_win = vid == best_var
            cls = "win-pill" if is_win else "score-pill"
            lbl = f"#1 START • {ov}/10" if is_win else f"VISION CTR: {ov}/10"
            score_badge = f'<span class="{cls}">{html.escape(lbl)}</span>'

        rows_html.append(f"""
        <div class="feed-row {'row-win' if vid == best_var else ''}">
          <div class="thumb-box">
            <img src="{t_uri}"/>
            <div class="dur-badge">12:48</div>
          </div>
          <div class="meta-col">
            <div class="var-line">
              <span class="var-pill">VARIANT {vid}</span>
              {score_badge}
            </div>
            <div class="yt-title">{title}</div>
            <div class="ch-line">
              <span class="avatar">{html.escape(initials)}</span>
              <span>{html.escape(channel_name)} • {html.escape(handle)} • 142K views • 2 hours ago</span>
            </div>
            <div class="hook-tag">ON-THUMB TEXT: <b>{ttext}</b></div>
          </div>
        </div>
        """)

    header_sub = (
        f"MOBILE FEED AUDIT WINNER: VARIANT {best_var} — {html.escape(str((audit_result or {}).get('reason', '')))}"
        if best_var
        else "YOUTUBE MOBILE FEED PREVIEW (320PX THUMBNAIL SCALE + 12:48 SAFE-ZONE CHECK)"
    )

    sheet_html = f"""<!doctype html>
<html><head><meta charset="utf-8"/>{GOOGLE_FONTS_LINK}
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:920px;height:775px;background:#0F0F0F;color:#F1F1F1;font-family:'Inter','Segoe UI',sans-serif;padding:24px 28px}}
.hdr{{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #272727;padding-bottom:14px;margin-bottom:18px}}
.hdr h2{{font-size:20px;font-weight:800;letter-spacing:0.01em;color:#FFFFFF}}
.hdr p{{font-size:12px;color:#AAAAAA;margin-top:3px}}
.feed{{display:flex;flex-direction:column;gap:18px}}
.feed-row{{display:flex;gap:18px;align-items:flex-start;background:#181818;border:1px solid #272727;border-radius:14px;padding:12px}}
.row-win{{border-color:#FACC15;box-shadow:0 0 0 1px rgba(250,204,21,0.35)}}
.thumb-box{{position:relative;width:320px;height:180px;flex:0 0 320px;border-radius:10px;overflow:hidden;background:#000}}
.thumb-box img{{width:320px;height:180px;object-fit:cover;display:block}}
.dur-badge{{position:absolute;right:8px;bottom:8px;background:rgba(0,0,0,0.86);color:#FFFFFF;font-size:12px;font-weight:700;padding:3px 6px;border-radius:4px;letter-spacing:0.02em}}
.meta-col{{flex:1;min-width:0;padding-top:2px}}
.var-line{{display:flex;align-items:center;gap:10px;margin-bottom:10px}}
.var-pill{{background:#272727;color:#E2E8F0;font-size:11px;font-weight:800;letter-spacing:0.1em;padding:4px 10px;border-radius:4px}}
.score-pill{{background:#1E293B;color:#93C5FD;font-size:11px;font-weight:700;padding:4px 10px;border-radius:4px}}
.win-pill{{background:#FACC15;color:#09090B;font-size:11px;font-weight:900;padding:4px 10px;border-radius:4px}}
.yt-title{{font-size:20px;line-height:1.28;font-weight:700;color:#F1F1F1;margin-bottom:12px}}
.ch-line{{display:flex;align-items:center;gap:9px;font-size:13px;color:#AAAAAA;margin-bottom:12px}}
.avatar{{width:26px;height:26px;border-radius:50%;background:#DC2626;color:#fff;font-size:11px;font-weight:800;display:inline-flex;align-items:center;justify-content:center}}
.hook-tag{{font-family:'JetBrains Mono',monospace;font-size:12px;color:#94A3B8;background:#121212;border:1px solid #2A2A2A;padding:6px 10px;border-radius:6px;display:inline-block}}
.hook-tag b{{color:#FACC15}}
</style></head>
<body>
  <div class="hdr">
    <div>
      <h2>{html.escape(channel_name)} — Mobile Feed A/B/C Package Sheet</h2>
      <p>{header_sub}</p>
    </div>
  </div>
  <div class="feed">{''.join(rows_html)}</div>
</body></html>"""

    png_bytes = _render_html_to_bytes(page, sheet_html, width=920, height=775)
    with Image.open(io.BytesIO(png_bytes)) as im:
        out_jpg.parent.mkdir(parents=True, exist_ok=True)
        im.convert("RGB").save(out_jpg, "JPEG", quality=92, optimize=True)
    return out_jpg


def run_mobile_vision_ctr_audit(
    preview_sheet_path: Path,
    channel_name: str,
    variants_info: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """
    Send the 320px mobile-feed preview sheet to Gemini Vision to score A/B/C (1-10)
    on mobile legibility, curiosity gap, contrast, and bottom-right safe zone,
    auto-selecting the #1 starting variant.
    """
    global _AUDIT_KEY_CURSOR
    b64_img = base64.b64encode(preview_sheet_path.read_bytes()).decode("ascii")

    prompt = (
        f"You are a ruthless, elite YouTube Packaging & CTR Art Director auditing 3 thumbnail+title variants (A, B, C) "
        f"for '{channel_name}', shown at realistic 320px mobile-feed scale with the '12:48' duration badge overlaid.\n\n"
        f"Variant A title: {variants_info['A']['title']} | thumb text: {variants_info['A']['thumbnail_text']}\n"
        f"Variant B title: {variants_info['B']['title']} | thumb text: {variants_info['B']['thumbnail_text']}\n"
        f"Variant C title: {variants_info['C']['title']} | thumb text: {variants_info['C']['thumbnail_text']}\n\n"
        "BRUTAL SCORING RUBRIC (start each category at 10, apply strict deductions):\n"
        "- Deduct -3 if >30% of the thumbnail is an empty pitch-black void.\n"
        "- Deduct -3 if any person cutout has a cheap blurry neon/yellow/green halo.\n"
        "- Deduct -3 if the subject is dark, muddy, or unrecognizable at 320px mobile width.\n"
        "- Deduct -3 if any red circle/arrow points at empty space instead of a clear focal object.\n"
        "- Deduct -2 if text has awkward orphan wrapping (e.g. a lone digit on its own line) or tiny unreadable sub-badges.\n"
        "- Deduct -4 from safe_zone_clear if the '12:48' badge touches text or a focal face.\n\n"
        "Score EACH variant (A, B, C) honestly with differentiated decimal `overall` scores (do NOT give identical scores across variants).\n"
        "In `notes`, state specifically what is visually strong or flawed in THAT image.\n"
        "Return STRICT JSON ONLY:\n"
        "{\n"
        '  "variants": {\n'
        '    "A": {"mobile_legibility": <int 1-10>, "curiosity_gap": <int 1-10>, "contrast": <int 1-10>, "safe_zone_clear": <int 1-10>, "overall": <float 1.0-10.0>, "notes": "<specific visual critique>"},\n'
        '    "B": {"mobile_legibility": <int 1-10>, "curiosity_gap": <int 1-10>, "contrast": <int 1-10>, "safe_zone_clear": <int 1-10>, "overall": <float 1.0-10.0>, "notes": "<specific visual critique>"},\n'
        '    "C": {"mobile_legibility": <int 1-10>, "curiosity_gap": <int 1-10>, "contrast": <int 1-10>, "safe_zone_clear": <int 1-10>, "overall": <float 1.0-10.0>, "notes": "<specific visual critique>"}\n'
        "  },\n"
        '  "best_variant": "<A|B|C>",\n'
        '  "reason": "<1 crisp sentence explaining why the winner beats the other two on mobile>"\n'
        "}"
    )

    keys = _gre.load_active_keys()
    last_err = ""
    for model_id in VISION_AUDIT_MODELS:
        attempts = min(3, len(keys)) if model_id == "gemini-3-flash-preview" else min(6, len(keys))
        req_timeout = 8 if model_id == "gemini-3-flash-preview" else 12
        for _ in range(attempts):
            key = keys[_AUDIT_KEY_CURSOR % len(keys)]
            _AUDIT_KEY_CURSOR += 1
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}"
            body = json.dumps({
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": "image/jpeg", "data": b64_img}},
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.35,
                    "maxOutputTokens": 700,
                    "responseMimeType": "application/json",
                },
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    raw_resp = json.loads(resp.read().decode("utf-8"))
                parts = ((raw_resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
                m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
                parsed = json.loads(m.group(1).strip() if m else txt)
                if isinstance(parsed, dict) and isinstance(parsed.get("variants"), dict):
                    for vid in ("A", "B", "C"):
                        vobj = parsed["variants"].get(vid) or {}
                        # Recompute overall from sub-scores if missing or out of range
                        subs = [float(vobj.get(k) or 0) for k in ("mobile_legibility", "curiosity_gap", "contrast", "safe_zone_clear")]
                        if all(s > 0 for s in subs) and not vobj.get("overall"):
                            vobj["overall"] = round(sum(subs) / 4.0, 1)
                    best = max(
                        ("A", "B", "C"),
                        key=lambda k: float((parsed["variants"].get(k) or {}).get("overall") or 0),
                    )
                    parsed["best_variant"] = best
                    parsed["audit_source"] = "gemini_vision"
                    parsed["model_used"] = model_id
                    return parsed
            except Exception as exc:
                last_err = f"{model_id}: {exc}"
                continue

    raise RuntimeError(f"Gemini Vision CTR audit failed across all models/keys: {last_err}")


# ---------------------------------------------------------------------------
# Episode Thumbnail Orchestrator
# ---------------------------------------------------------------------------

def _build_custom_spec(channel_key: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Merge user-supplied episode spec onto the channel's proven architecture defaults."""
    base = json.loads(json.dumps(SHOWCASE_SPECS.get(channel_key, SHOWCASE_SPECS["archival_demo"])))
    if not spec:
        return base
    if spec.get("topic"):
        base["topic"] = str(spec["topic"])
    if spec.get("title"):
        base["title"] = str(spec["title"])
    if spec.get("stat"):
        base["stat"] = str(spec["stat"])
    if spec.get("variants") and isinstance(spec["variants"], dict):
        for vid in ("A", "B", "C"):
            if vid in spec["variants"]:
                base["variants"][vid].update(spec["variants"][vid])
    return base


def generate_episode_thumbnails(
    episode_dir: Path | str,
    channel_key: str,
    spec: dict[str, Any] | None = None,
    *,
    use_vision_audit: bool = True,
    playwright_page: Any = None,
) -> dict[str, Any]:
    """
    Generate thumb_A.jpg, thumb_B.jpg, thumb_C.jpg (1280x720, <2MB),
    `package_variants.json`, and mobile-feed `preview_sheet.jpg` for one episode.
    """
    t_start = time.time()
    ep_dir = Path(episode_dir)
    ep_dir.mkdir(parents=True, exist_ok=True)
    work_dir = ep_dir / "_thumb_work"
    work_dir.mkdir(parents=True, exist_ok=True)

    ch_cfg = _load_channel_cfg(channel_key)
    channel_name = str(ch_cfg.get("name") or channel_key.replace("_", " ").title())
    handle = str(ch_cfg.get("handle") or f"@{channel_key}")

    merged_spec = _build_custom_spec(channel_key, spec or {})
    photos = resolve_channel_photos(channel_key, merged_spec, work_dir)
    builder = CHANNEL_HTML_BUILDERS.get(channel_key, _build_archival_demo_html)

    variants_out: dict[str, dict[str, Any]] = {}

    def _run_with_page(page: Any) -> None:
        for vid in ("A", "B", "C"):
            t0 = time.time()
            vspec = merged_spec["variants"][vid]
            ok_gap, gap_errs = validate_curiosity_gap(vspec["thumb_text"], vspec["title"])
            if not ok_gap:
                raise ValueError(f"{channel_key} variant {vid} failed curiosity-gap rule: {gap_errs}")

            html_str = builder(vid, vspec, photos, work_dir)
            png_bytes = _render_html_to_bytes(page, html_str, width=1280, height=720)
            out_jpg = ep_dir / f"thumb_{vid}.jpg"
            fsize = _save_jpeg_under_limit(png_bytes, out_jpg, quality=92)
            variants_out[vid] = {
                "variant_id": vid,
                "angle": vspec["angle"],
                "thumbnail_file": out_jpg.name,
                "thumbnail_path": str(out_jpg),
                "thumbnail_text": vspec["thumb_text"],
                "title": vspec["title"],
                "file_size_bytes": fsize,
                "render_time_sec": round(time.time() - t0, 2),
            }

        sheet_path = ep_dir / "preview_sheet.jpg"
        render_mobile_preview_sheet(page, channel_key, channel_name, handle, variants_out, sheet_path, audit_result=None)

        if use_vision_audit:
            audit = run_mobile_vision_ctr_audit(sheet_path, channel_name, variants_out)
            # Re-render sheet with #1 winner badge and Vision scores stamped cleanly
            render_mobile_preview_sheet(page, channel_key, channel_name, handle, variants_out, sheet_path, audit_result=audit)
        else:
            audit = {"best_variant": "A", "variants": {}, "audit_source": "skipped"}

        variants_out["_audit_tmp"] = audit  # pass up from closure

    if playwright_page is not None:
        _run_with_page(playwright_page)
    else:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
            page = ctx.new_page()
            try:
                _run_with_page(page)
            finally:
                browser.close()

    audit = variants_out.pop("_audit_tmp")
    best_var = str(audit.get("best_variant") or "A")
    for vid in ("A", "B", "C"):
        v_score = (audit.get("variants") or {}).get(vid)
        if v_score:
            variants_out[vid]["vision_score"] = v_score

    total_sec = round(time.time() - t_start, 2)
    pkg = {
        "channel_key": channel_key,
        "channel_name": channel_name,
        "handle": handle,
        "topic": merged_spec["topic"],
        "recommended_start_variant": best_var,
        "variants": variants_out,
        "vision_audit": audit,
        "preview_sheet_path": str(ep_dir / "preview_sheet.jpg"),
        "source_photos": {k: str(v) for k, v in photos.items()},
        "render_total_sec": total_sec,
    }
    pkg_path = ep_dir / "package_variants.json"
    pkg_path.write_text(json.dumps(pkg, indent=2, ensure_ascii=False), encoding="utf-8")
    return pkg


def generate_thumbnail_variants(
    episode_dir: Path | str,
    channel_key: str,
    spec: dict[str, Any],
    rotation_seed: int = 0,
    prompts_only: bool = False,
    test_live: bool = False,
) -> dict[str, Any]:
    """Backwards-compatible entry point used by `run_overnight_5ch_showcase.py`."""
    return generate_episode_thumbnails(
        episode_dir=episode_dir,
        channel_key=channel_key,
        spec=spec,
        use_vision_audit=not prompts_only,
    )


def run_all_5_showcase(channels_order: list[str] | None = None) -> list[dict[str, Any]]:
    """Generate showcase thumbnails into `<PIPELINE_ROOT>\\tools\\thumb_lab\\<channel>\\`."""
    results: list[dict[str, Any]] = []
    targets = channels_order or ["archival_demo", "noir_telemetry_demo", "noir_telemetry_demo", "archival_demo", "archival_demo"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
        page = ctx.new_page()
        try:
            for ch in targets:
                out_dir = THUMB_LAB_DIR / ch
                print(f"[THUMB LAB] Generating {ch} -> {out_dir}", flush=True)
                pkg = generate_episode_thumbnails(
                    episode_dir=out_dir,
                    channel_key=ch,
                    spec=SHOWCASE_SPECS[ch],
                    use_vision_audit=True,
                    playwright_page=page,
                )
                results.append(pkg)
        finally:
            browser.close()
    return results


def _print_summary_table(results: list[dict[str, Any]]) -> None:
    print("\n" + "=" * 112)
    print(f"{'CHANNEL':<19} | {'BEST':<6} | {'SCORE':<7} | {'TIME':<6} | {'PREVIEW SHEET'}")
    print("-" * 112)
    for r in results:
        best = r["recommended_start_variant"]
        ov = ((r.get("vision_audit") or {}).get("variants") or {}).get(best, {}).get("overall", "N/A")
        print(f"{r['channel_key']:<19} | {best:<6} | {str(ov):<7} | {r['render_total_sec']:>4.1f}s | {r['preview_sheet_path']}")
        for vid in ("A", "B", "C"):
            v = r["variants"][vid]
            print(f"   [{vid}] \"{v['title']}\"  (thumb: \"{v['thumbnail_text']}\", {v['file_size_bytes']//1024} KB)")
    print("=" * 112)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Hybrid High-CTR Thumbnail Engine (Playwright + Pillow + rembg)")
    ap.add_argument("--test-all-5", action="store_true", help="Generate showcase thumbnails for all 5 channels into tools/thumb_lab/")
    ap.add_argument("--channels", nargs="+", help="Generate showcase thumbnails only for specified channels")
    sub = ap.add_subparsers(dest="cmd")

    p_gen = sub.add_parser("generate", help="Generate 3 thumbnails + package_variants.json + preview_sheet.jpg")
    p_gen.add_argument("episode_dir", help="Target episode output directory")
    p_gen.add_argument("--channel", default="archival_demo", help="Channel key")
    p_gen.add_argument("--title", default="", help="Episode topic/title")
    p_gen.add_argument("--stat", default="", help="Hero statistic")
    p_gen.add_argument("--no-vision-audit", action="store_true", help="Skip Gemini Vision CTR audit")

    args = ap.parse_args(argv)
    if args.test_all_5:
        res = run_all_5_showcase()
        _print_summary_table(res)
        return 0
    if args.channels:
        res = run_all_5_showcase(args.channels)
        _print_summary_table(res)
        return 0

    if args.cmd == "generate":
        spec: dict[str, Any] = {}
        if args.title:
            spec["title"] = args.title
            spec["topic"] = args.title
        if args.stat:
            spec["stat"] = args.stat
        pkg = generate_episode_thumbnails(
            args.episode_dir,
            args.channel,
            spec=spec,
            use_vision_audit=not args.no_vision_audit,
        )
        _print_summary_table([pkg])
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
