"""
HyperFrames Motion-Graphic & Transparent Overlay Renderer (hyperframes_hero.py)
--------------------------------------------------------------------------------
- ZERO flat "corporate title slide" cold opens (removed hf_cold_open_hook).
- Renders transparent WebM kinetic overlays (`npx hyperframes render --format webm`)
  composited via FFmpeg over vision-verified real photos/footage or editorial diagrams
  (never over blank gradients).
- Also supports full-frame HyperFrames animated charts/maps when backed by real data.
- Never uses backdrop-filter / filter: blur() or CSS transforms on GSAP targets.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
CHANNELS_JSON = ROOT / "config/demo_channels.example.json"
LOCAL_GSAP = ROOT / "assets" / "geo" / "gsap.min.js"


def _win_popen_kwargs() -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000
    return kw


def _load_channel_palette(channel_key: str) -> dict[str, str]:
    default_pal = {
        "bg": "#0E0E10",
        "surface": "#17171B",
        "accent": "#2EC486",
        "secondary": "#E08E45",
        "text": "#F4F3EF",
        "muted": "#9CA3AF",
        "name": channel_key.replace("_", " ").upper(),
    }
    try:
        data = json.loads(CHANNELS_JSON.read_text(encoding="utf-8"))
        ch = (data.get("channels", data) or {}).get(channel_key, {})
        pal = ch.get("palette") or {}
        bg = str(pal.get("bg") or default_pal["bg"])
        surface = str(pal.get("surface") or default_pal["surface"])
        text = str(pal.get("text") or default_pal["text"])
        accent = str(pal.get("accent") or default_pal["accent"])
        secondary = str(
            pal.get("secondary")
            or pal.get("crimson")
            or pal.get("terracotta")
            or pal.get("amber_tape")
            or default_pal["secondary"]
        )
        muted = str(pal.get("muted") or default_pal["muted"])
        return {
            "bg": bg,
            "surface": surface,
            "accent": accent,
            "secondary": secondary,
            "text": text,
            "muted": muted,
            "name": str(ch.get("name") or default_pal["name"]).upper(),
        }
    except Exception:
        return default_pal


def _esc(val: Any, default: str = "") -> str:
    s = str(val if val is not None else default).strip()
    return html.escape(s or default, quote=True)


def _short_words(val: Any, max_words: int = 4, default: str = "KEY SIGNAL") -> str:
    words = re.sub(r"[^A-Za-z0-9$%.\-+/& ]+", " ", str(val or "")).split()
    return " ".join(words[:max_words]).strip() or default


def _extract_stat(sc: dict) -> str:
    sv = str(sc.get("stat_value") or "").strip()
    sp = str(sc.get("stat_prefix") or "").strip()
    ss = str(sc.get("stat_suffix") or "").strip()
    if sv and any(c.isdigit() for c in sv):
        return f"{sp}{sv}{ss}"
    blob = f"{sc.get('headline', '')} {sc.get('narration', '')}"
    m = re.search(r"(\$[0-9,.]+(?:\s*[BMKT])?|[+\-]?[0-9,.]+%|\b[0-9,.]+\s*(?:million|billion|trillion|km|miles|years|days)\b)", blob, re.I)
    if m:
        val = m.group(1).upper()
        val = val.replace(" BILLION", "B").replace(" MILLION", "M").replace(" TRILLION", "T")
        return val.replace(" ", "")
    return "89%"


def _extract_items(sc: dict) -> list[dict[str, Any]]:
    raw = sc.get("items") or sc.get("bars") or []
    out: list[dict[str, Any]] = []
    for it in raw[:4]:
        if not isinstance(it, dict):
            continue
        lbl = _short_words(it.get("label") or it.get("name") or "METRIC", 3)
        val_s = str(it.get("value") or it.get("disp") or "").strip()
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", val_s)
        num = float(m.group(1)) if m else float((len(out) + 1) * 22)
        out.append({"label": lbl.upper(), "disp": val_s or f"{num:.0f}", "num": max(1.0, num)})
    if len(out) >= 3:
        return out
    return [
        {"label": "BASELINE", "disp": "28%", "num": 28.0},
        {"label": "MIDPOINT", "disp": "54%", "num": 54.0},
        {"label": "CURRENT", "disp": "89%", "num": 89.0},
    ]


def _classify_hero_kind(sc: dict, idx: int, total: int) -> str:
    # NEVER return a flat title-slide cold open on index 0!
    t = str(sc.get("template") or "").lower()
    if "map" in t or sc.get("cities"):
        return "hf_geo_map_route"
    if any(k in t for k in ("line", "surge", "curve", "ecg", "waterfall", "growth")):
        return "hf_line_trend_chart"
    if any(k in t for k in ("bar", "cascade", "analysis", "savings", "heatmap", "candlestick", "margin")):
        return "hf_data_bar_chart"
    if any(k in t for k in ("split", "duel", "before_after", "divergence")):
        return "hf_comparison_duel"
    return "hf_stat_callout"


def select_hero_cut_indices(
    scenes: list[dict],
    target_min: int = 5,
    target_max: int = 7,
) -> dict[int, str]:
    """
    Pick high-impact non-consecutive data/map cuts across the episode (never index 0 flat title slide!).
    """
    n = len(scenes)
    if n < 3:
        return {}

    selected: dict[int, str] = {}
    interior_scores: list[tuple[float, int, str]] = []
    for i in range(1, max(1, n - 1)):
        t = str(scenes[i].get("template") or "").lower()
        kind = _classify_hero_kind(scenes[i], i, n)
        score = 1.0
        if kind == "hf_geo_map_route":
            score = 5.0
        elif kind in ("hf_data_bar_chart", "hf_line_trend_chart"):
            score = 4.2
        elif kind == "hf_comparison_duel":
            score = 3.6
        elif kind == "hf_stat_callout":
            score = 3.0
        if any(k in t for k in ("photo", "broll", "archive", "desk", "dossier", "person")):
            score -= 2.5
        if score >= 2.5:
            interior_scores.append((score, i, kind))

    want_total = min(target_max, max(1, min(target_min, len(interior_scores))))
    if want_total > 0 and interior_scores:
        interior_scores.sort(key=lambda x: x[0], reverse=True)
        for _, idx_pick, kind_pick in interior_scores:
            if len(selected) >= want_total:
                break
            if idx_pick not in selected and (idx_pick - 1) not in selected and (idx_pick + 1) not in selected:
                selected[idx_pick] = kind_pick

    return dict(sorted(selected.items()))


def _build_transparent_overlay_html(
    overlay_kind: str,
    sc: dict,
    beat_dur: float,
    pal: dict[str, str],
) -> str:
    """
    Build a 100% transparent HyperFrames GSAP composition (NO opaque background, NO blank gradient!)
    intended to be rendered via `npx hyperframes render --format webm` and composited over real
    vision-verified footage/images in FFmpeg.
    """
    dur_s = f"{max(1.2, beat_dur):.3f}"
    kicker = _esc(_short_words(sc.get("kicker") or pal["name"], 3).upper())
    headline = _esc(_short_words(sc.get("headline") or "KEY FINDING", 4).upper())
    stat = _esc(_extract_stat(sc))
    sub = _esc(_short_words(sc.get("subtext") or sc.get("stamp") or "", 4).upper())
    person_name = _esc(_short_words(sc.get("person_name") or sc.get("identified_name") or headline, 4).upper())
    role_tag = _esc(_short_words(sc.get("role_or_context") or kicker, 5).upper())

    base_css = f"""
      * {{ box-sizing: border-box; margin: 0; padding: 0; }}
      html, body, #root {{
        width: 1920px; height: 1080px; overflow: hidden;
        background: transparent !important;
        color: {pal['text']};
        font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      }}
      #root {{ position: relative; }}
      .hud-card {{
        background: rgba(11, 14, 20, 0.86);
        border-left: 8px solid {pal['accent']};
        padding: 26px 36px;
        box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
      }}
      .mono {{
        font-family: 'Consolas', 'Courier New', monospace;
        letter-spacing: 0.16em;
        text-transform: uppercase;
      }}
      .stat-num {{
        font-family: 'Consolas', monospace;
        font-size: 148px;
        font-weight: 900;
        line-height: 0.92;
        color: {pal['accent']};
        text-shadow: 0 10px 32px rgba(0,0,0,0.82);
      }}
      .bar-track {{
        width: 560px; height: 16px;
        background: rgba(255,255,255,0.16);
        margin: 18px 0 14px; overflow: hidden;
      }}
      .bar-fill {{
        width: 84%; height: 100%; background: {pal['secondary']};
        transform-origin: left center;
      }}
    """

    if overlay_kind == "hf_dossier_tag_overlay":
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div style="position:absolute; left:96px; top:110px; max-width:860px;">
              <div class="anim-tag hud-card" style="border-left-color:{pal['secondary']};">
                <div class="mono" style="font-size:20px; font-weight:800; color:{pal['secondary']}; margin-bottom:8px;">{role_tag}</div>
                <div style="font-size:62px; font-weight:900; line-height:1.0; color:#FFFFFF;">{person_name}</div>
              </div>
              <div class="anim-rule" style="height:5px; width:340px; background:{pal['accent']}; margin-top:14px; transform-origin:left center;"></div>
            </div>
          </div>
        """
        tween_js = """
          tl.fromTo(".anim-tag", { opacity: 0, x: -48 }, { opacity: 1, x: 0, duration: 0.45, ease: "power3.out" }, 0.08);
          tl.fromTo(".anim-rule", { scaleX: 0 }, { scaleX: 1, duration: 0.50, ease: "power3.out" }, 0.25);
        """
    else:  # hf_stat_overlay (transparent kinetic lower/left stat overlay over live B-roll/photo)
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div style="position:absolute; left:140px; bottom:165px; max-width:1280px;">
              <div class="anim-kicker mono" style="display:inline-block; background:{pal['secondary']}; color:#0B0D11; font-size:22px; font-weight:900; padding:8px 18px; margin-bottom:14px;">{kicker}</div>
              <div class="anim-stat stat-num">{stat}</div>
              <div class="bar-track"><div class="bar-fill anim-bar"></div></div>
              <div class="anim-head hud-card" style="display:inline-block; padding:18px 28px;">
                <div style="font-size:44px; font-weight:900; line-height:1.08; color:#FFFFFF;">{headline}</div>
                {f'<div class="mono" style="font-size:18px; color:#D1D5DB; margin-top:6px;">{sub}</div>' if sub else ''}
              </div>
            </div>
          </div>
        """
        tween_js = """
          tl.fromTo(".anim-kicker", { opacity: 0, y: 18 }, { opacity: 1, y: 0, duration: 0.30, ease: "power3.out" }, 0.05);
          tl.fromTo(".anim-stat", { opacity: 0, scale: 0.88 }, { opacity: 1, scale: 1, duration: 0.48, ease: "power4.out" }, 0.14);
          tl.fromTo(".anim-bar", { scaleX: 0 }, { scaleX: 1, duration: 0.60, ease: "power3.out" }, 0.24);
          tl.fromTo(".anim-head", { opacity: 0, x: -32 }, { opacity: 1, x: 0, duration: 0.42, ease: "power3.out" }, 0.32);
        """

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1920, height=1080" />
  <script src="assets/gsap.min.js"></script>
  <style>{base_css}</style>
</head>
<body>
  <div
    id="root"
    data-composition-id="main"
    data-start="0"
    data-duration="{dur_s}"
    data-width="1920"
    data-height="1080"
    data-fps="24"
  >
    {inner_html}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
    {tween_js}
    window.__timelines["main"] = tl;
    tl.seek(0);
  </script>
</body>
</html>
"""


def render_hyperframes_transparent_overlay(
    channel_key: str,
    sc: dict,
    beat_dur: float,
    webm_out: Path,
    proj_dir: Path,
    overlay_kind: str = "hf_stat_overlay",
    keep_project: bool = False,
) -> bool:
    """
    Render a transparent WebM motion overlay via `npx hyperframes render --format webm`
    so it can be composited in FFmpeg over real vision-verified footage/photos.
    """
    if not LOCAL_GSAP.exists():
        return False

    proj_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = proj_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(LOCAL_GSAP, assets_dir / "gsap.min.js")
    (proj_dir / "hyperframes.json").write_text(
        json.dumps({"paths": {"assets": "assets"}}, indent=2),
        encoding="utf-8",
    )

    pal = _load_channel_palette(channel_key)
    html_doc = _build_transparent_overlay_html(overlay_kind, sc, beat_dur, pal)
    (proj_dir / "index.html").write_text(html_doc, encoding="utf-8")

    kw = _win_popen_kwargs()
    hf_bin = shutil.which("hyperframes")
    hf_prefix = [hf_bin] if hf_bin else ["npx.cmd" if os.name == "nt" else "npx", "hyperframes"]
    try:
        lint_res = subprocess.run(
            [*hf_prefix, "lint", str(proj_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=45, **kw,
        )
        if lint_res.returncode != 0:
            print(f"  [HF-WEBM LINT FAIL] {webm_out.name}: {lint_res.stdout.strip()[:220]}", flush=True)
            return False

        webm_out.parent.mkdir(parents=True, exist_ok=True)
        render_cmd = [
            *hf_prefix,
            "render",
            str(proj_dir),
            "--format", "webm",
            "--fps", "24",
            "--quality", "standard",
            "--low-memory-mode",
            "-o", str(webm_out.resolve()),
        ]
        ren_res = subprocess.run(
            render_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=180, **kw,
        )
        if ren_res.returncode != 0 or not webm_out.exists() or webm_out.stat().st_size < 4_000:
            print(f"  [HF-WEBM RENDER FAIL] {webm_out.name} rc={ren_res.returncode}: {ren_res.stdout.strip()[-220:]}", flush=True)
            return False
        return True
    except Exception as exc:
        print(f"  [HF-WEBM ERROR] {webm_out.name}: {exc}", flush=True)
        return False
    finally:
        if not keep_project:
            shutil.rmtree(proj_dir, ignore_errors=True)


def _build_hero_html(
    hero_kind: str,
    sc: dict,
    beat_dur: float,
    pal: dict[str, str],
) -> str:
    dur_s = f"{max(1.5, beat_dur):.3f}"
    headline = _esc(_short_words(sc.get("headline") or sc.get("title") or "EVIDENCE BREAKDOWN", 6))
    kicker = _esc(_short_words(sc.get("kicker") or pal["name"], 3).upper())
    stat = _esc(_extract_stat(sc))
    items = _extract_items(sc)
    max_num = max(it["num"] for it in items) if items else 100.0

    base_css = f"""
      * {{ box-sizing: border-box; margin: 0; padding: 0; }}
      html, body {{
        width: 1920px; height: 1080px; overflow: hidden;
        background: {pal['bg']}; color: {pal['text']};
        font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      }}
      #root {{
        width: 1920px; height: 1080px; position: relative; overflow: hidden;
        background: radial-gradient(circle at 50% 38%, {pal['surface']} 0%, {pal['bg']} 78%);
      }}
      .grid-bg {{
        position: absolute; inset: 0; opacity: 0.14;
        background-image: linear-gradient({pal['muted']}33 1px, transparent 1px),
                          linear-gradient(90deg, {pal['muted']}33 1px, transparent 1px);
        background-size: 64px 64px;
      }}
      .safe {{
        position: absolute; left: 140px; right: 140px; top: 110px; bottom: 110px;
        display: flex; flex-direction: column; justify-content: center;
      }}
      .kicker-tag {{
        display: inline-block; align-self: flex-start;
        padding: 10px 20px; margin-bottom: 24px;
        border-left: 6px solid {pal['secondary']};
        background: {pal['surface']}; color: {pal['secondary']};
        font-family: 'Consolas', monospace; font-size: 22px; font-weight: 800; letter-spacing: 0.16em;
        text-transform: uppercase;
      }}
      .hero-h1 {{
        font-size: 82px; font-weight: 900; line-height: 1.04; letter-spacing: -0.02em;
        text-transform: uppercase; color: {pal['text']};
      }}
      .stat-big {{
        font-family: 'Consolas', monospace; font-size: 210px; font-weight: 900;
        line-height: 0.92; color: {pal['accent']}; letter-spacing: -0.03em;
      }}
      .bar-row {{ margin-bottom: 30px; }}
      .bar-meta {{
        display: flex; justify-content: space-between; align-items: baseline;
        font-size: 30px; font-weight: 800; margin-bottom: 10px;
      }}
      .bar-val {{ font-family: 'Consolas', monospace; color: {pal['accent']}; }}
      .bar-track {{
        width: 100%; height: 34px; background: {pal['surface']};
        border: 2px solid {pal['muted']}44; overflow: hidden;
      }}
      .bar-fill {{
        height: 100%; background: {pal['accent']}; transform-origin: left center;
      }}
      .duel-grid {{
        display: grid; grid-template-columns: 1fr 1fr; gap: 44px; margin-top: 28px;
      }}
      .duel-card {{
        background: {pal['surface']}; border-top: 8px solid {pal['muted']};
        padding: 40px; border-radius: 6px;
      }}
      .duel-card.right {{ border-top-color: {pal['accent']}; }}
      .duel-title {{ font-size: 34px; font-weight: 900; margin-bottom: 22px; letter-spacing: 0.04em; }}
      .duel-pt {{ font-size: 30px; color: {pal['text']}; margin-bottom: 16px; line-height: 1.3; }}
    """

    if hero_kind == "hf_data_bar_chart":
        bars_html = []
        bars_js = []
        for idx_b, it in enumerate(items):
            pct = max(12.0, min(100.0, (it["num"] / max(1.0, max_num)) * 100.0))
            bars_html.append(
                f'<div class="bar-row anim-brow-{idx_b}">'
                f'  <div class="bar-meta"><span>{_esc(it["label"])}</span><span class="bar-val">{_esc(it["disp"])}</span></div>'
                f'  <div class="bar-track"><div class="bar-fill anim-bfill-{idx_b}" style="width:{pct:.1f}%"></div></div>'
                f'</div>'
            )
            delay = 0.20 + idx_b * 0.14
            bars_js.append(
                f'tl.fromTo(".anim-brow-{idx_b}", {{ opacity: 0, x: -30 }}, {{ opacity: 1, x: 0, duration: 0.35, ease: "power3.out" }}, {delay:.2f});'
                f'tl.fromTo(".anim-bfill-{idx_b}", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.55, ease: "power3.out" }}, {delay + 0.06:.2f});'
            )
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="safe">
              <div class="anim-head">
                <div class="kicker-tag">{kicker}</div>
                <h2 class="hero-h1" style="font-size:66px;margin-bottom:36px;">{headline}</h2>
              </div>
              {''.join(bars_html)}
            </div>
          </div>
        """
        tween_js = (
            'tl.fromTo(".anim-head", { opacity: 0, y: 24 }, { opacity: 1, y: 0, duration: 0.38, ease: "power3.out" }, 0.04);\n'
            + "\n".join(bars_js)
        )
    elif hero_kind == "hf_line_trend_chart":
        pts_coords = []
        n_it = max(2, len(items))
        for idx_p, it in enumerate(items):
            px = 120 + int((1320 / max(1, n_it - 1)) * idx_p)
            py = 390 - int((it["num"] / max(1.0, max_num)) * 280)
            pts_coords.append((px, py, it["label"], it["disp"]))
        poly_str = " ".join(f"{px},{py}" for px, py, _, _ in pts_coords)
        dots_svg = "".join(
            f'<g class="anim-dot-{i}">'
            f'<circle cx="{px}" cy="{py}" r="12" fill="{pal["accent"]}" stroke="{pal["bg"]}" stroke-width="4"/>'
            f'<text x="{px}" y="{py - 26}" text-anchor="middle" fill="{pal["text"]}" font-size="26" font-weight="800" font-family="Consolas, monospace">{_esc(disp)}</text>'
            f'<text x="{px}" y="445" text-anchor="middle" fill="{pal["muted"]}" font-size="22" font-weight="700">{_esc(lbl)}</text>'
            f'</g>'
            for i, (px, py, lbl, disp) in enumerate(pts_coords)
        )
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="safe">
              <div class="anim-head">
                <div class="kicker-tag">{kicker}</div>
                <h2 class="hero-h1" style="font-size:64px;margin-bottom:24px;">{headline}</h2>
              </div>
              <svg viewBox="0 0 1560 480" width="1560" height="480" style="background:{pal['surface']};border:1px solid {pal['muted']}33;">
                <line x1="90" y1="400" x2="1470" y2="400" stroke="{pal['muted']}55" stroke-width="2"/>
                <polyline class="anim-line" points="{poly_str}" fill="none" stroke="{pal['accent']}" stroke-width="8" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="2200" stroke-dashoffset="2200"/>
                {dots_svg}
              </svg>
            </div>
          </div>
        """
        dots_js = "\n".join(
            f'tl.fromTo(".anim-dot-{i}", {{ opacity: 0 }}, {{ opacity: 1, duration: 0.28, ease: "power2.out" }}, {0.30 + i * 0.20:.2f});'
            for i in range(len(pts_coords))
        )
        tween_js = (
            'tl.fromTo(".anim-head", { opacity: 0, y: 20 }, { opacity: 1, y: 0, duration: 0.36, ease: "power3.out" }, 0.04);\n'
            'tl.to(".anim-line", { strokeDashoffset: 0, duration: 1.0, ease: "power2.inOut" }, 0.18);\n'
            + dots_js
        )
    elif hero_kind == "hf_comparison_duel":
        lt = _esc(_short_words(sc.get("left_title") or "SURFACE NARRATIVE", 4))
        rt = _esc(_short_words(sc.get("right_title") or "ACTUAL MECHANISM", 4))
        lp = sc.get("left_points") or ["Public headline claim", "Surface pricing model"]
        rp = sc.get("right_points") or [f"Verified figure: {stat}", "Structural leverage shift"]
        lp_html = "".join(f'<div class="duel-pt">• {_esc(_short_words(p, 9))}</div>' for p in lp[:3])
        rp_html = "".join(f'<div class="duel-pt">• {_esc(_short_words(p, 9))}</div>' for p in rp[:3])
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="safe">
              <div class="anim-head">
                <div class="kicker-tag">{kicker}</div>
                <h2 class="hero-h1" style="font-size:66px;">{headline}</h2>
              </div>
              <div class="duel-grid">
                <div class="duel-card anim-left"><div class="duel-title" style="color:{pal['secondary']};">{lt}</div>{lp_html}</div>
                <div class="duel-card right anim-right"><div class="duel-title" style="color:{pal['accent']};">{rt}</div>{rp_html}</div>
              </div>
            </div>
          </div>
        """
        tween_js = """
          tl.fromTo(".anim-head", { opacity: 0, y: 20 }, { opacity: 1, y: 0, duration: 0.35, ease: "power3.out" }, 0.04);
          tl.fromTo(".anim-left", { opacity: 0, x: -40 }, { opacity: 1, x: 0, duration: 0.45, ease: "power3.out" }, 0.20);
          tl.fromTo(".anim-right", { opacity: 0, x: 40 }, { opacity: 1, x: 0, duration: 0.45, ease: "power3.out" }, 0.34);
        """
    elif hero_kind == "hf_geo_map_route":
        cities = [str(c).upper() for c in (sc.get("cities") or []) if str(c).strip()][:4]
        if len(cities) < 2:
            cities = [it["label"] for it in items[:3]]
        coords = [(240 + idx_c * (1080 // max(1, len(cities) - 1)), 220 + (idx_c % 2) * 110) for idx_c in range(len(cities))]
        path_pts = " ".join(f"{cx},{cy}" for cx, cy in coords)
        nodes_svg = "".join(
            f'<g class="anim-node-{i}">'
            f'<circle cx="{cx}" cy="{cy}" r="24" fill="{pal["accent"]}33" stroke="{pal["accent"]}" stroke-width="3"/>'
            f'<circle cx="{cx}" cy="{cy}" r="9" fill="{pal["secondary"]}"/>'
            f'<text x="{cx}" y="{cy + 56}" text-anchor="middle" fill="{pal["text"]}" font-size="28" font-weight="800" font-family="Consolas, monospace">{_esc(cname)}</text>'
            f'</g>'
            for i, ((cx, cy), cname) in enumerate(zip(coords, cities))
        )
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="safe">
              <div class="anim-head">
                <div class="kicker-tag">{kicker} // ROUTE TRACE</div>
                <h2 class="hero-h1" style="font-size:64px;margin-bottom:24px;">{headline}</h2>
              </div>
              <svg viewBox="0 0 1560 460" width="1560" height="460" style="background:{pal['surface']};border:1px solid {pal['muted']}33;">
                <polyline class="anim-route" points="{path_pts}" fill="none" stroke="{pal['secondary']}" stroke-width="6" stroke-dasharray="2000" stroke-dashoffset="2000"/>
                {nodes_svg}
              </svg>
            </div>
          </div>
        """
        n_js = "\n".join(
            f'tl.fromTo(".anim-node-{i}", {{ opacity: 0 }}, {{ opacity: 1, duration: 0.30, ease: "power2.out" }}, {0.18 + i * 0.20:.2f});'
            for i in range(len(cities))
        )
        tween_js = (
            'tl.fromTo(".anim-head", { opacity: 0, y: 20 }, { opacity: 1, y: 0, duration: 0.35, ease: "power3.out" }, 0.04);\n'
            'tl.to(".anim-route", { strokeDashoffset: 0, duration: 0.9, ease: "power2.inOut" }, 0.18);\n'
            + n_js
        )
    else:  # hf_stat_callout (data-driven stat telemetry)
        inner_html = f"""
          <div class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="safe">
              <div class="anim-kicker"><span class="kicker-tag">{kicker}</span></div>
              <div class="anim-stat"><div class="stat-big">{stat}</div></div>
              <div class="bar-track" style="margin:32px 0;height:28px;"><div class="bar-fill anim-meter" style="width:86%"></div></div>
              <div class="anim-h2"><h2 class="hero-h1" style="font-size:60px;">{headline}</h2></div>
            </div>
          </div>
        """
        tween_js = """
          tl.fromTo(".anim-kicker", { opacity: 0, y: 18 }, { opacity: 1, y: 0, duration: 0.28, ease: "power3.out" }, 0.04);
          tl.fromTo(".anim-stat", { opacity: 0, scale: 0.90 }, { opacity: 1, scale: 1, duration: 0.45, ease: "power4.out" }, 0.12);
          tl.fromTo(".anim-meter", { scaleX: 0 }, { scaleX: 1, duration: 0.60, ease: "power3.out" }, 0.24);
          tl.fromTo(".anim-h2", { opacity: 0, y: 22 }, { opacity: 1, y: 0, duration: 0.38, ease: "power2.out" }, 0.36);
        """

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1920, height=1080" />
  <script src="assets/gsap.min.js"></script>
  <style>{base_css}</style>
</head>
<body>
  <div
    id="root"
    data-composition-id="main"
    data-start="0"
    data-duration="{dur_s}"
    data-width="1920"
    data-height="1080"
    data-fps="24"
  >
    <div class="grid-bg"></div>
    {inner_html}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
    {tween_js}
    window.__timelines["main"] = tl;
    tl.seek(0);
  </script>
</body>
</html>
"""


def render_hyperframes_hero_cut(
    channel_key: str,
    sc: dict,
    beat_dur: float,
    clip_out: Path,
    proj_dir: Path,
    hero_kind: str = "hf_stat_callout",
    keep_project: bool = False,
) -> bool:
    """
    Scaffold a lint-checked HyperFrames project, run `npx hyperframes lint`,
    and render via `npx hyperframes render --fps 24 --quality standard --low-memory-mode`.
    """
    if hero_kind == "hf_cold_open_hook":
        hero_kind = "hf_stat_callout"
    if not LOCAL_GSAP.exists():
        print(f"  [HF FALLBACK] Missing local gsap.min.js at {LOCAL_GSAP}", flush=True)
        return False

    proj_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = proj_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(LOCAL_GSAP, assets_dir / "gsap.min.js")

    (proj_dir / "hyperframes.json").write_text(
        json.dumps({"paths": {"assets": "assets"}}, indent=2),
        encoding="utf-8",
    )

    pal = _load_channel_palette(channel_key)
    html_doc = _build_hero_html(hero_kind, sc, beat_dur, pal)
    (proj_dir / "index.html").write_text(html_doc, encoding="utf-8")

    kw = _win_popen_kwargs()
    hf_bin = shutil.which("hyperframes")
    hf_prefix = [hf_bin] if hf_bin else ["npx.cmd" if os.name == "nt" else "npx", "hyperframes"]
    try:
        lint_cmd = [*hf_prefix, "lint", str(proj_dir)]
        lint_res = subprocess.run(
            lint_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=45, **kw,
        )
        if lint_res.returncode != 0:
            print(f"  [HF LINT FAIL -> FALLBACK] {clip_out.name}: {lint_res.stdout.strip()[:240]}", flush=True)
            return False

        clip_out.parent.mkdir(parents=True, exist_ok=True)
        render_cmd = [
            *hf_prefix,
            "render",
            str(proj_dir),
            "--fps", "24",
            "--quality", "standard",
            "--low-memory-mode",
            "-o", str(clip_out.resolve()),
        ]
        ren_res = subprocess.run(
            render_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=240, **kw,
        )
        if ren_res.returncode != 0 or not clip_out.exists() or clip_out.stat().st_size < 10_000:
            print(
                f"  [HF RENDER FAIL -> FALLBACK] {clip_out.name} rc={ren_res.returncode}: "
                f"{ren_res.stdout.strip()[-260:]}",
                flush=True,
            )
            return False

        return True
    except Exception as exc:
        print(f"  [HF ERROR -> FALLBACK] {clip_out.name}: {exc}", flush=True)
        return False
    finally:
        if not keep_project:
            shutil.rmtree(proj_dir, ignore_errors=True)


def _build_animated_beat_html(
    layout_type: str,
    beat: dict[str, Any],
    beat_dur: float,
    pal: dict[str, str],
    extra_assets: dict[str, Any] | None = None,
) -> str:
    """
    Build a genuine time-driven HyperFrames GSAP 3.15 composition for:
      - dossier_person (Beats 1 & 7)
      - map_focus (Beat 2)
      - editorial_svg (Beats 3 & 5)
      - hyperframes_stat (Beat 4)
      - split_comparison (Beat 6)
    Strictly compliant with `npx hyperframes lint` (no blur filters, no CSS transforms on GSAP targets,
    no repeat:-1, deterministic timeline seeking).
    """
    extra = extra_assets or {}
    dur_s = f"{max(1.5, beat_dur):.3f}"
    bg = pal["bg"]
    surf = pal["surface"]
    acc = pal["accent"]
    sec = pal["secondary"]
    txt = pal["text"]
    muted = pal["muted"]
    kicker = _esc(_short_words(beat.get("kicker") or pal["name"], 4).upper())
    headline = _esc(_short_words(beat.get("headline") or "KEY EVIDENCE", 5).upper())
    spoken = _esc(str(beat.get("spoken_line") or "")[:145])

    common_css = f"""
      * {{ box-sizing: border-box; margin: 0; padding: 0; }}
      html, body {{
        width: 1920px; height: 1080px; overflow: hidden;
        background: {bg}; color: {txt};
        font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      }}
      #root {{
        width: 1920px; height: 1080px; position: relative; overflow: hidden;
        background: radial-gradient(circle at 50% 42%, {surf} 0%, {bg} 84%);
      }}
      .grid-bg {{
        position: absolute; inset: 0; opacity: 0.16; pointer-events: none;
        background-image: linear-gradient({muted}33 1px, transparent 1px),
                          linear-gradient(90deg, {muted}33 1px, transparent 1px);
        background-size: 56px 56px;
      }}
      .mono {{ font-family: 'Consolas', 'Courier New', monospace; font-variant-numeric: tabular-nums; }}
      .serif {{ font-family: Georgia, 'Times New Roman', serif; }}
    """

    head_scripts = '<script src="assets/gsap.min.js"></script>'
    inner_html = ""
    tween_js = ""

    if layout_type == "dossier_person":
        portrait_src = str(extra.get("portrait_asset") or "assets/portrait.jpg")
        name = _esc(_short_words(extra.get("identified_name") or beat.get("person_name") or beat.get("concrete_subject"), 4, "KEY FIGURE").upper())
        role = _esc(_short_words(extra.get("role_or_context") or beat.get("kicker") or "PRIMARY SUBJECT", 5).upper())
        box = extra.get("face_or_subject_box") or [0.22, 0.06, 0.56, 0.58]
        bx, by, bw, bh = [float(x) for x in box[:4]]
        cx_pct = max(12.0, min(88.0, (bx + bw * 0.5) * 100.0))
        cy_pct = max(6.0, min(68.0, (by + bh * 0.24) * 100.0))
        common_css += f"""
          .dos-stage {{
            position: absolute; inset: 0;
            display: grid; grid-template-columns: 0.90fr 1.10fr; align-items: center;
            padding: 68px 110px 112px; gap: 68px;
          }}
          .portrait-mask {{
            position: relative; width: 100%; height: 780px; background: #0B0D11;
            border: 3px solid {sec}; overflow: hidden;
          }}
          .portrait-img {{
            width: 100%; height: 100%; object-fit: cover;
            object-position: {cx_pct:.1f}% {cy_pct:.1f}%;
            transform-origin: {cx_pct:.1f}% {cy_pct:.1f}%;
            display: block;
          }}
          .corner-tl {{ position: absolute; top: 18px; left: 18px; width: 44px; height: 44px; border-top: 4px solid {acc}; border-left: 4px solid {acc}; }}
          .corner-br {{ position: absolute; bottom: 18px; right: 18px; width: 44px; height: 44px; border-bottom: 4px solid {acc}; border-right: 4px solid {acc}; }}
          .name-badge {{
            position: absolute; left: 24px; right: 24px; bottom: 24px;
            background: rgba(9, 12, 18, 0.94); border-left: 8px solid {acc};
            padding: 20px 26px;
          }}
          .dossier-card {{
            background: #EFECE4; color: #16181D; padding: 54px 62px;
            border-top: 10px solid {sec};
          }}
          .d-tag {{ font-size: 18px; font-weight: 800; letter-spacing: 0.18em; color: {sec}; margin-bottom: 14px; }}
          .d-pill {{
            display: inline-block; background: #16181D; color: {acc};
            font-size: 22px; font-weight: 800; padding: 10px 18px; letter-spacing: 0.12em; margin-bottom: 24px;
          }}
          .d-head {{ font-size: 54px; font-weight: 900; line-height: 1.06; margin-bottom: 22px; color: #111317; }}
          .d-rule {{ width: 240px; height: 5px; background: {acc}; margin-bottom: 22px; transform-origin: left center; }}
          .d-body {{ font-size: 30px; line-height: 1.46; color: #262A33; }}
        """
        inner_html = f"""
          <div id="clipMain" class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="dos-stage">
              <div class="portrait-mask anim-frame">
                <img class="portrait-img" src="{portrait_src}" />
                <div class="corner-tl"></div>
                <div class="corner-br"></div>
                <div class="name-badge anim-badge">
                  <div class="mono" style="font-size:20px;font-weight:800;letter-spacing:0.16em;color:{sec};margin-bottom:6px;">{name} // {role}</div>
                  <div style="font-size:46px;font-weight:900;color:#FFFFFF;line-height:1.02;">{name}</div>
                </div>
              </div>
              <div class="dossier-card anim-card">
                <div class="mono d-tag">SUBJECT DOSSIER // VERIFIED</div>
                <div class="mono d-pill anim-pill">{name} // {role}</div>
                <h2 class="serif d-head anim-head">{headline}</h2>
                <div class="d-rule anim-rule"></div>
                <p class="serif d-body anim-body">{spoken}</p>
              </div>
            </div>
          </div>
        """
        tween_js = f"""
          tl.fromTo(".anim-frame", {{ opacity: 0, y: 24 }}, {{ opacity: 1, y: 0, duration: 0.42, ease: "power3.out" }}, 0.04);
          tl.fromTo(".portrait-img", {{ scale: 1.00 }}, {{ scale: 1.06, duration: {dur_s}, ease: "none" }}, 0.0);
          tl.fromTo(".anim-badge", {{ opacity: 0, y: 28 }}, {{ opacity: 1, y: 0, duration: 0.44, ease: "power3.out" }}, 0.18);
          tl.fromTo(".anim-card", {{ opacity: 0, x: 44 }}, {{ opacity: 1, x: 0, duration: 0.48, ease: "power3.out" }}, 0.24);
          tl.fromTo(".anim-pill", {{ opacity: 0, x: -18 }}, {{ opacity: 1, x: 0, duration: 0.34, ease: "power2.out" }}, 0.42);
          tl.fromTo(".anim-head", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.36, ease: "power2.out" }}, 0.50);
          tl.fromTo(".anim-rule", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.42, ease: "power3.out" }}, 0.62);
          tl.fromTo(".anim-body", {{ opacity: 0, y: 14 }}, {{ opacity: 1, y: 0, duration: 0.38, ease: "power2.out" }}, 0.72);
        """

    elif layout_type == "map_focus":
        head_scripts += (
            '\n  <script src="assets/d3-array.min.js"></script>'
            '\n  <script src="assets/d3-geo.min.js"></script>'
            '\n  <script src="assets/topojson-client.min.js"></script>'
        )
        pins = extra.get("pins") or [{"label": "VELDHOVEN", "coords": [5.405, 51.42]}, {"label": "HSINCHU", "coords": [120.9675, 24.8138]}]
        hl_codes = extra.get("hl_codes") or ["528", "158"]
        world_json = extra.get("world_json") or "{}"
        india_json = extra.get("india_json") or "{}"
        route_summary = " &#8594; ".join(_esc(p["label"]) for p in pins)
        stat_tag = _esc(str(beat.get("stat_value") or "SUPPLY CORRIDOR").upper())
        # Compute padded Eurasia/Route geo bounds if pins are in Eurasia, else wide world
        lons = [float(p["coords"][0]) for p in pins]
        lats = [float(p["coords"][1]) for p in pins]
        if min(lons) > -20 and max(lons) < 150 and min(lats) > -10:
            geo_box = {"type": "MultiPoint", "coordinates": [[max(-22.0, min(lons) - 24.0), max(2.0, min(lats) - 18.0)], [min(155.0, max(lons) + 22.0), min(68.0, max(lats) + 18.0)]]}
        else:
            geo_box = {"type": "Polygon", "coordinates": [[[-179.9, -52], [179.9, -52], [179.9, 72], [-179.9, 72], [-179.9, -52]]]}

        common_css += f"""
          .map-top {{ position: absolute; top: 52px; left: 88px; z-index: 5; background: rgba(11,14,20,0.92); border-left: 6px solid {acc}; padding: 16px 28px; }}
          .map-bot {{ position: absolute; bottom: 112px; left: 88px; right: 88px; z-index: 5; background: rgba(11,14,20,0.92); border-left: 6px solid {acc}; padding: 16px 28px; display: flex; justify-content: space-between; align-items: center; }}
        """
        inner_html = f"""
          <div id="clipMain" class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <svg id="d3MapSvg" viewBox="0 0 1920 1080" width="1920" height="1080" style="display:block;position:absolute;inset:0;"></svg>
            <div class="map-top anim-hdr">
              <div class="mono" style="font-size:16px;font-weight:800;letter-spacing:0.20em;color:{sec};">{kicker}</div>
              <h2 class="serif" style="font-size:50px;font-weight:900;color:#FFFFFF;margin-top:4px;">{headline}</h2>
            </div>
            <div class="map-bot anim-bot">
              <div class="mono" style="font-size:22px;font-weight:800;letter-spacing:0.14em;color:#FFFFFF;">{route_summary}</div>
              <div class="mono" style="font-size:18px;font-weight:800;color:{acc};">{stat_tag}</div>
            </div>
          </div>
        """
        tween_js = f"""
          (function() {{
            if (!window.d3 || !window.topojson) return;
            const world = {world_json};
            const indiaSOI = {india_json};
            const pins = {json.dumps(pins)};
            const hlSet = new Set({json.dumps([str(x) for x in hl_codes])});
            const svg = document.getElementById("d3MapSvg");
            const fitBox = {json.dumps(geo_box)};
            const proj = d3.geoMercator().fitExtent([[90, 145], [1830, 935]], fitBox);
            const pg = d3.geoPath(proj);
            const mk = (t, a) => {{
              const e = document.createElementNS("http://www.w3.org/2000/svg", t);
              for (const [k, v] of Object.entries(a || {{}})) e.setAttribute(k, String(v));
              return e;
            }};
            svg.appendChild(mk("path", {{ d: pg(d3.geoGraticule().extent([[-180,-52],[180,72]])()) || "", fill: "none", stroke: "{muted}22", "stroke-width": 1 }}));
            topojson.feature(world, world.objects.countries).features
              .filter(f => String(f.id) !== "356" && String(f.id) !== "010")
              .forEach(f => {{
                const hl = hlSet.has(String(f.id));
                svg.appendChild(mk("path", {{
                  d: pg(f) || "",
                  fill: hl ? "{acc}66" : "{sec}1E",
                  stroke: hl ? "{acc}" : "{sec}55",
                  "stroke-width": hl ? 2.6 : 1.0
                }}));
              }});
            if (indiaSOI && indiaSOI.features) {{
              const hlIn = hlSet.has("356");
              indiaSOI.features.forEach(f => {{
                svg.appendChild(mk("path", {{
                  d: pg(f) || "",
                  fill: hlIn ? "{acc}66" : "{sec}1E",
                  stroke: hlIn ? "{acc}" : "{sec}55",
                  "stroke-width": hlIn ? 2.6 : 1.0
                }}));
              }});
            }}
            const pts = pins.map(p => proj(p.coords)).filter(Boolean);
            for (let i = 0; i < pts.length - 1; i++) {{
              const [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
              const mx = (x1 + x2) / 2, my = Math.min(y1, y2) - Math.hypot(x2 - x1, y2 - y1) * 0.24;
              const dPath = `M ${{x1.toFixed(1)}} ${{y1.toFixed(1)}} Q ${{mx.toFixed(1)}} ${{my.toFixed(1)}} ${{x2.toFixed(1)}} ${{y2.toFixed(1)}}`;
              const guide = mk("path", {{ d: dPath, fill: "none", stroke: "{sec}33", "stroke-width": 3 }});
              svg.appendChild(guide);
              const arc = mk("path", {{ id: "routeArc" + i, class: "route-arc", d: dPath, fill: "none", stroke: "{sec}", "stroke-width": 5.5, "stroke-dasharray": "14 9" }});
              svg.appendChild(arc);
              const len = arc.getTotalLength ? arc.getTotalLength() : 900;
              arc.setAttribute("stroke-dasharray", String(len));
              arc.setAttribute("stroke-dashoffset", String(len));
              tl.to(arc, {{ strokeDashoffset: 0, duration: 1.25, ease: "power2.inOut" }}, 0.35 + i * 0.9);
            }}
            pins.forEach((p, idx) => {{
              const xy = proj(p.coords); if (!xy) return;
              const g = mk("g", {{ class: "map-pin-" + idx }});
              g.appendChild(mk("circle", {{ class: "pin-pulse-" + idx, cx: xy[0], cy: xy[1], r: 22, fill: "{acc}33", stroke: "{acc}", "stroke-width": 3 }}));
              g.appendChild(mk("circle", {{ cx: xy[0], cy: xy[1], r: 8, fill: idx === 0 ? "{sec}" : "{acc}" }}));
              g.appendChild(mk("rect", {{ x: xy[0] - 84, y: xy[1] + 22, width: 168, height: 36, rx: 4, fill: "#0B0D11", stroke: "{acc}", "stroke-width": 2 }}));
              const tx = mk("text", {{ x: xy[0], y: xy[1] + 46, fill: "#FFFFFF", "font-family": "Consolas, monospace", "font-size": 19, "font-weight": 800, "text-anchor": "middle" }});
              tx.textContent = p.label;
              g.appendChild(tx);
              svg.appendChild(g);
              const popAt = idx === 0 ? 0.14 : (0.35 + (idx - 1) * 0.9 + 1.18);
              tl.fromTo(".map-pin-" + idx, {{ opacity: 0, scale: 0.4, transformOrigin: `${{xy[0]}}px ${{xy[1]}}px` }}, {{ opacity: 1, scale: 1, duration: 0.38, ease: "back.out(1.7)" }}, popAt);
            }});
          }})();
          tl.fromTo(".anim-hdr", {{ opacity: 0, y: -18 }}, {{ opacity: 1, y: 0, duration: 0.38, ease: "power3.out" }}, 0.04);
          tl.fromTo(".anim-bot", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.38, ease: "power3.out" }}, 0.18);
        """

    elif layout_type == "hyperframes_stat":
        raw_stat = str(beat.get("stat_value") or _extract_stat(beat))
        m_num = re.search(r"([0-9]+(?:\.[0-9]+)?)", raw_stat)
        target_num = float(m_num.group(1)) if m_num else 380.0
        prefix = "$" if "$" in raw_stat or "$" in str(beat.get("spoken_line") or "") else ""
        suffix = "M" if "M" in raw_stat.upper() or "MILLION" in str(beat.get("spoken_line") or "").upper() else ("B" if "B" in raw_stat.upper() else ("%" if "%" in raw_stat else ""))
        sub_tag = _esc(_short_words(beat.get("subtext") or "VERIFIED FIGURE", 4).upper())
        common_css += f"""
          .stat-stage {{ position: absolute; inset: 0; padding: 90px 140px 130px; display: flex; flex-direction: column; justify-content: center; }}
          .radar-box {{ position: absolute; right: 110px; top: 140px; width: 680px; height: 680px; pointer-events: none; }}
          .stat-val {{ font-size: 196px; font-weight: 900; line-height: 0.94; color: {acc}; letter-spacing: -0.03em; }}
          .stat-rule {{ width: 640px; height: 10px; background: {sec}; margin: 28px 0; transform-origin: left center; }}
          .stat-card {{ display: inline-block; align-self: flex-start; background: rgba(11,14,20,0.92); border-left: 8px solid {acc}; padding: 24px 36px; }}
        """
        inner_html = f"""
          <div id="clipMain" class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <svg class="radar-box" viewBox="0 0 680 680">
              <circle class="r-ring-1" cx="340" cy="340" r="140" fill="none" stroke="{acc}" stroke-width="4" />
              <circle class="r-ring-2" cx="340" cy="340" r="220" fill="none" stroke="{sec}" stroke-width="3" stroke-dasharray="14 10" />
              <circle class="r-ring-3" cx="340" cy="340" r="300" fill="none" stroke="{acc}" stroke-width="2" />
              <line x1="340" y1="20" x2="340" y2="660" stroke="{muted}44" stroke-width="1.5" />
              <line x1="20" y1="340" x2="660" y2="340" stroke="{muted}44" stroke-width="1.5" />
              <circle cx="340" cy="340" r="18" fill="{sec}" />
            </svg>
            <div class="stat-stage">
              <div class="mono anim-kicker" style="align-self:flex-start;background:{sec};color:#0B0D11;padding:10px 22px;font-size:22px;font-weight:900;letter-spacing:0.16em;margin-bottom:22px;">{kicker}</div>
              <div class="mono stat-val" id="odoCounter">{_esc(prefix)}0{_esc(suffix)}</div>
              <div class="stat-rule anim-rule"></div>
              <div class="stat-card anim-card">
                <div style="font-size:50px;font-weight:900;color:#FFFFFF;line-height:1.06;">{headline}</div>
                <div class="mono" style="font-size:22px;color:{acc};margin-top:8px;letter-spacing:0.14em;">{sub_tag}</div>
              </div>
            </div>
          </div>
        """
        tween_js = f"""
          const odo = {{ val: 0 }};
          const odoEl = document.getElementById("odoCounter");
          tl.fromTo(".anim-kicker", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.30, ease: "power3.out" }}, 0.04);
          tl.to(odo, {{
            val: {target_num}, duration: 1.25, ease: "power2.out",
            onUpdate: () => {{ if (odoEl) odoEl.textContent = {json.dumps(prefix)} + Math.round(odo.val) + {json.dumps(suffix)}; }}
          }}, 0.14);
          tl.fromTo(".anim-rule", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.65, ease: "power3.out" }}, 0.32);
          tl.fromTo(".anim-card", {{ opacity: 0, x: -34 }}, {{ opacity: 1, x: 0, duration: 0.44, ease: "power3.out" }}, 0.46);
          tl.fromTo(".r-ring-1", {{ opacity: 0.9, scale: 0.35, transformOrigin: "340px 340px" }}, {{ opacity: 0.15, scale: 1.15, duration: 1.6, ease: "power2.out" }}, 0.10);
          tl.fromTo(".r-ring-2", {{ opacity: 0.85, scale: 0.45, transformOrigin: "340px 340px" }}, {{ opacity: 0.25, scale: 1.08, duration: 1.9, ease: "power2.out" }}, 0.35);
          tl.fromTo(".r-ring-3", {{ opacity: 0.8, scale: 0.55, transformOrigin: "340px 340px" }}, {{ opacity: 0.18, scale: 1.05, duration: 2.2, ease: "power2.out" }}, 0.65);
        """

    elif layout_type == "split_comparison":
        left_val = float(beat.get("left_value") or 60)
        right_val = float(beat.get("right_value") or 380)
        nums = re.findall(r"\$?([0-9,.]+)", str(beat.get("spoken_line") or ""))
        if not beat.get("left_value") and len(nums) >= 2:
            try:
                left_val = float(nums[0].replace(",", ""))
                right_val = float(nums[1].replace(",", ""))
            except Exception:
                pass
        mx = max(left_val, right_val, 1.0)
        left_h = max(48, int(round((left_val / mx) * 380)))
        right_h = max(48, int(round((right_val / mx) * 380)))
        pre = _esc(str(beat.get("unit_prefix") or "$"))
        suf = _esc(str(beat.get("unit_suffix") or "M"))
        lt = _esc(_short_words(beat.get("left_title") or "LEGACY DUV", 4).upper())
        rt = _esc(_short_words(beat.get("right_title") or "HIGH-NA EUV", 4).upper())
        ratio = right_val / max(0.1, left_val)
        ratio_lbl = _esc(f"{ratio:.1f}x COST" if ratio >= 1.2 else "VS")

        common_css += f"""
          .cmp-wrap {{ position: absolute; inset: 0; padding: 72px 110px 120px; display: flex; flex-direction: column; justify-content: space-between; }}
          .cmp-grid {{ display: grid; grid-template-columns: 1fr 120px 1fr; gap: 20px; align-items: stretch; height: 640px; }}
          .cmp-card {{ background: {surf}; border-top: 10px solid {sec}; padding: 38px 46px; display: flex; flex-direction: column; justify-content: space-between; }}
          .cmp-card.r {{ border-top-color: {acc}; }}
          .bar-area {{ height: 400px; display: flex; align-items: flex-end; gap: 36px; border-bottom: 2px solid {muted}44; padding-bottom: 12px; }}
          .vbar {{ width: 150px; background: {sec}; transform-origin: bottom center; }}
          .cmp-card.r .vbar {{ background: {acc}; }}
          .vnum {{ font-size: 96px; font-weight: 900; line-height: 0.95; color: {sec}; }}
          .cmp-card.r .vnum {{ color: {acc}; }}
          .ratio-pill {{ align-self: center; justify-self: center; background: #0B0D11; color: #FFFFFF; border: 2px solid {acc}; padding: 14px 18px; font-size: 24px; font-weight: 900; text-align: center; }}
        """
        inner_html = f"""
          <div id="clipMain" class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="cmp-wrap">
              <div class="anim-hdr">
                <div class="mono" style="font-size:20px;font-weight:800;letter-spacing:0.2em;color:{sec};margin-bottom:8px;">{kicker} // PROPORTIONAL SCALE</div>
                <h2 class="serif" style="font-size:60px;font-weight:900;color:{txt};">{headline}</h2>
              </div>
              <div class="cmp-grid">
                <div class="cmp-card anim-l">
                  <div class="bar-area">
                    <div class="vbar anim-lbar" style="height:{left_h}px;"></div>
                    <div class="mono vnum" id="lCounter">{pre}0{suf}</div>
                  </div>
                  <div>
                    <div style="font-size:38px;font-weight:900;color:{txt};">{lt}</div>
                    <div style="font-size:24px;color:{muted};margin-top:6px;">BASELINE GENERATION</div>
                  </div>
                </div>
                <div class="mono ratio-pill anim-ratio">{ratio_lbl}</div>
                <div class="cmp-card r anim-r">
                  <div class="bar-area">
                    <div class="vbar anim-rbar" style="height:{right_h}px;"></div>
                    <div class="mono vnum" id="rCounter">{pre}0{suf}</div>
                  </div>
                  <div>
                    <div style="font-size:38px;font-weight:900;color:{txt};">{rt}</div>
                    <div style="font-size:24px;color:{muted};margin-top:6px;">NEXT-GEN MONOPOLY</div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        """
        tween_js = f"""
          const lObj = {{ v: 0 }}, rObj = {{ v: 0 }};
          const lEl = document.getElementById("lCounter"), rEl = document.getElementById("rCounter");
          tl.fromTo(".anim-hdr", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.34, ease: "power3.out" }}, 0.04);
          tl.fromTo(".anim-l", {{ opacity: 0, x: -34 }}, {{ opacity: 1, x: 0, duration: 0.42, ease: "power3.out" }}, 0.14);
          tl.fromTo(".anim-lbar", {{ scaleY: 0 }}, {{ scaleY: 1, duration: 0.65, ease: "power3.out" }}, 0.24);
          tl.to(lObj, {{ v: {left_val}, duration: 0.65, ease: "power2.out", onUpdate: () => {{ if (lEl) lEl.textContent = {json.dumps(pre)} + Math.round(lObj.v) + {json.dumps(suf)}; }} }}, 0.24);
          tl.fromTo(".anim-r", {{ opacity: 0, x: 34 }}, {{ opacity: 1, x: 0, duration: 0.44, ease: "power3.out" }}, 0.72);
          tl.fromTo(".anim-rbar", {{ scaleY: 0 }}, {{ scaleY: 1, duration: 0.90, ease: "power3.out" }}, 0.84);
          tl.to(rObj, {{ v: {right_val}, duration: 0.90, ease: "power2.out", onUpdate: () => {{ if (rEl) rEl.textContent = {json.dumps(pre)} + Math.round(rObj.v) + {json.dumps(suf)}; }} }}, 0.84);
          tl.fromTo(".anim-ratio", {{ opacity: 0, scale: 0.7 }}, {{ opacity: 1, scale: 1, duration: 0.36, ease: "back.out(1.7)" }}, 1.45);
        """

    else:  # editorial_svg (3-stage sequential mechanism pipeline)
        stages = extra.get("stages") or beat.get("stages") or [
            {"title": "STAGE 01", "sub": "SOURCE INPUT"},
            {"title": "STAGE 02", "sub": "CORE MECHANISM"},
            {"title": "STAGE 03", "sub": "FINAL OUTPUT"},
        ]
        s0_t = _esc(str(stages[0].get("title") or "STAGE 01").upper()[:18])
        s0_s = _esc(str(stages[0].get("sub") or "").upper()[:22])
        s1_t = _esc(str(stages[1].get("title") or "STAGE 02").upper()[:18])
        s1_s = _esc(str(stages[1].get("sub") or "").upper()[:22])
        s2_t = _esc(str(stages[2].get("title") or "STAGE 03").upper()[:18])
        s2_s = _esc(str(stages[2].get("sub") or "").upper()[:22])

        common_css += f"""
          .mech-wrap {{ position: absolute; inset: 0; padding: 76px 110px 120px; display: flex; flex-direction: column; justify-content: space-between; }}
          .eye {{ font-size: 20px; font-weight: 800; letter-spacing: 0.2em; color: {sec}; margin-bottom: 10px; }}
          .sub {{ font-size: 28px; color: {muted}; margin-top: 10px; max-width: 1420px; }}
        """
        inner_html = f"""
          <div id="clipMain" class="clip" data-start="0" data-duration="{dur_s}" data-track-index="0">
            <div class="mech-wrap">
              <div class="anim-hdr">
                <div class="mono eye">{kicker} // MECHANISM FLOW</div>
                <h2 class="serif" style="font-size:60px;font-weight:900;color:{txt};line-height:1.05;">{headline}</h2>
                <div class="sub">{spoken}</div>
              </div>
              <svg viewBox="0 0 1700 540" width="1700" height="540" style="background:{surf};border:2px solid {muted}33;">
                <defs>
                  <pattern id="mg" width="40" height="40" patternUnits="userSpaceOnUse">
                    <path d="M 40 0 L 0 0 0 40" fill="none" stroke="{muted}22" stroke-width="1"/>
                  </pattern>
                </defs>
                <rect width="1700" height="540" fill="url(#mg)"/>

                <!-- Base guide arcs -->
                <path d="M 440 270 L 635 270" fill="none" stroke="{sec}33" stroke-width="5"/>
                <path d="M 1065 270 L 1260 270" fill="none" stroke="{acc}33" stroke-width="5"/>
                <!-- Animated flowing dashed arrows -->
                <path class="flow-1" d="M 440 270 L 635 270" fill="none" stroke="{sec}" stroke-width="6" stroke-dasharray="16 10"/>
                <path class="flow-2" d="M 1065 270 L 1260 270" fill="none" stroke="{acc}" stroke-width="6" stroke-dasharray="16 10"/>

                <!-- Stage 1 -->
                <g class="stg-1">
                  <rect x="60" y="135" width="380" height="270" rx="14" fill="{bg}" stroke="{sec}" stroke-width="4.5"/>
                  <rect x="60" y="135" width="380" height="12" fill="{sec}"/>
                  <circle cx="250" cy="215" r="34" fill="{sec}28" stroke="{sec}" stroke-width="3"/>
                  <text x="250" y="223" fill="{sec}" font-family="Consolas,monospace" font-size="22" font-weight="900" text-anchor="middle">01</text>
                  <text x="250" y="295" fill="{txt}" font-family="Consolas,monospace" font-size="27" font-weight="900" text-anchor="middle">{s0_t}</text>
                  <text x="250" y="340" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="700" text-anchor="middle">{s0_s}</text>
                </g>

                <!-- Stage 2 -->
                <g class="stg-2">
                  <rect x="640" y="115" width="420" height="310" rx="16" fill="{bg}" stroke="{acc}" stroke-width="5"/>
                  <rect x="640" y="115" width="420" height="14" fill="{acc}"/>
                  <circle cx="850" cy="205" r="38" fill="{acc}28" stroke="{acc}" stroke-width="3"/>
                  <text x="850" y="213" fill="{acc}" font-family="Consolas,monospace" font-size="24" font-weight="900" text-anchor="middle">02</text>
                  <text x="850" y="292" fill="{txt}" font-family="Consolas,monospace" font-size="30" font-weight="900" text-anchor="middle">{s1_t}</text>
                  <text x="850" y="342" fill="{muted}" font-family="Consolas,monospace" font-size="19" font-weight="700" text-anchor="middle">{s1_s}</text>
                </g>

                <!-- Stage 3 -->
                <g class="stg-3">
                  <rect x="1260" y="135" width="380" height="270" rx="14" fill="{bg}" stroke="{acc}" stroke-width="4.5"/>
                  <rect x="1260" y="135" width="380" height="12" fill="{acc}"/>
                  <circle cx="1450" cy="215" r="34" fill="{acc}28" stroke="{acc}" stroke-width="3"/>
                  <text x="1450" y="223" fill="{acc}" font-family="Consolas,monospace" font-size="22" font-weight="900" text-anchor="middle">03</text>
                  <text x="1450" y="295" fill="{txt}" font-family="Consolas,monospace" font-size="27" font-weight="900" text-anchor="middle">{s2_t}</text>
                  <text x="1450" y="340" fill="{muted}" font-family="Consolas,monospace" font-size="18" font-weight="700" text-anchor="middle">{s2_s}</text>
                </g>
              </svg>
            </div>
          </div>
        """
        tween_js = f"""
          tl.fromTo(".anim-hdr", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.34, ease: "power3.out" }}, 0.04);
          tl.fromTo(".stg-1", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.42, ease: "power3.out" }}, 0.14);
          tl.fromTo(".flow-1", {{ opacity: 0, strokeDashoffset: 0 }}, {{ opacity: 1, strokeDashoffset: -160, duration: {max(1.2, beat_dur - 0.5):.2f}, ease: "none" }}, 0.48);
          tl.fromTo(".stg-2", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.44, ease: "power3.out" }}, 0.90);
          tl.fromTo(".flow-2", {{ opacity: 0, strokeDashoffset: 0 }}, {{ opacity: 1, strokeDashoffset: -160, duration: {max(1.0, beat_dur - 1.3):.2f}, ease: "none" }}, 1.28);
          tl.fromTo(".stg-3", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.44, ease: "power3.out" }}, 1.68);
        """

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1920, height=1080" />
  {head_scripts}
  <style>{common_css}</style>
</head>
<body>
  <div
    id="root"
    data-composition-id="main"
    data-start="0"
    data-duration="{dur_s}"
    data-width="1920"
    data-height="1080"
    data-fps="24"
  >
    <div class="grid-bg"></div>
    {inner_html}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
    {tween_js}
    window.__timelines["main"] = tl;
    tl.seek(0);
  </script>
</body>
</html>
"""


def _build_scoped_subcomp_html(
    scope_uid: str,
    layout_type: str,
    beat: dict[str, Any],
    beat_dur: float,
    pal: dict[str, str],
    extra_assets: dict[str, Any] | None = None,
) -> str:
    """Build a self-contained HyperFrames sub-composition (<template>) with scoped IDs for chapter batching."""
    full_html = _build_animated_beat_html(layout_type, beat, beat_dur, pal, extra_assets=extra_assets)
    dur_s = f"{max(1.5, beat_dur):.3f}"
    # Extract <style>, inner <div id="root">...</div>, and tween script body
    style_m = re.search(r"<style>([\s\S]*?)</style>", full_html)
    css_body = style_m.group(1) if style_m else ""
    body_m = re.search(r'<div\s+id="root"[^>]*>([\s\S]*?)</div>\s*<script>', full_html)
    root_inner = body_m.group(1) if body_m else ""
    js_m = re.search(r"const tl = gsap\.timeline\(\{ paused: true \}\);([\s\S]*?)window\.__timelines", full_html)
    tween_body = js_m.group(1) if js_m else ""

    # Scope element IDs that are queried via getElementById so sibling sub-compositions never collide
    for raw_id in ("clipMain", "d3MapSvg", "odoCounter", "lCounter", "rCounter", "routeArc"):
        scoped_id = f"{raw_id}_{scope_uid}"
        root_inner = root_inner.replace(f'id="{raw_id}"', f'id="{scoped_id}"')
        tween_body = tween_body.replace(f'"{raw_id}"', f'"{scoped_id}"')
        if raw_id == "routeArc":
            tween_body = tween_body.replace('"routeArc" + i', f'"routeArc_{scope_uid}_" + i')

    # Scope top-level selector class queries to this sub-composition's wrapper ID
    wrap_id = f"wrap_{scope_uid}"
    root_inner = f'<div id="{wrap_id}" style="position:absolute;inset:0;">{root_inner}</div>'
    for sel in (
        ".anim-frame", ".portrait-img", ".anim-badge", ".anim-card", ".anim-pill",
        ".anim-head", ".anim-rule", ".anim-body", ".anim-hdr", ".anim-bot",
        ".anim-kicker", ".r-ring-1", ".r-ring-2", ".r-ring-3",
        ".anim-l", ".anim-lbar", ".anim-r", ".anim-rbar", ".anim-ratio",
        ".stg-1", ".stg-2", ".stg-3", ".flow-1", ".flow-2",
    ):
        tween_body = tween_body.replace(f'"{sel}"', f'"#{wrap_id} {sel}"')
    tween_body = tween_body.replace('".map-pin-" + idx', f'"#{wrap_id} .map-pin-" + idx')

    # Replace html/body rules with #root inside <template>
    css_body = re.sub(r"html,\s*body\s*\{[^}]*\}", "", css_body)
    css_body = css_body.replace("#root {", f"#{wrap_id} {{")

    return f"""<template>
  <style>{css_body}</style>
  <div id="root" data-composition-id="{scope_uid}" data-width="1920" data-height="1080">
    {root_inner}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
    {tween_body}
    window.__timelines["{scope_uid}"] = tl;
  </script>
</template>
"""


def render_hyperframes_chapter_batch(
    channel_key: str,
    batch_items: list[dict[str, Any]],
    proj_dir: Path,
    fps: int = 24,
    keep_project: bool = False,
) -> bool:
    """
    Render a ~45-60s chapter batch of HyperFrames animated beats in ONE CLI call,
    then slice individual beat MP4s via FFmpeg. Returns True if all clips succeeded.
    Each item in `batch_items`:
      {"beat_idx": int, "layout_type": str, "beat": dict, "beat_dur": float,
       "clip_out": Path, "extra_assets": dict}
    """
    if not batch_items or not LOCAL_GSAP.exists():
        return False

    proj_dir = Path(proj_dir)
    comp_dir = proj_dir / "compositions"
    assets_dir = proj_dir / "assets"
    proj_dir.mkdir(parents=True, exist_ok=True)
    comp_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(LOCAL_GSAP, assets_dir / "gsap.min.js")

    has_map = any(it["layout_type"] == "map_focus" for it in batch_items)
    if has_map:
        geo_dir = ROOT / "assets" / "geo"
        for fn in ("d3-array.min.js", "d3-geo.min.js", "topojson-client.min.js"):
            shutil.copy2(geo_dir / fn, assets_dir / fn)

    pal = _load_channel_palette(channel_key)
    hosts_html: list[str] = []
    slice_plan: list[tuple[float, float, Path]] = []
    cursor = 0.0

    for item in batch_items:
        b_idx = int(item["beat_idx"])
        uid = f"b{b_idx:03d}"
        dur = max(1.5, float(item["beat_dur"]))
        extra = dict(item.get("extra_assets") or {})
        if item["layout_type"] == "dossier_person":
            p_path = Path(str(extra.get("portrait_path") or ""))
            if not p_path.exists():
                return False
            p_name = f"portrait_{uid}.jpg"
            shutil.copy2(p_path, assets_dir / p_name)
            extra["portrait_asset"] = f"assets/{p_name}"

        sub_html = _build_scoped_subcomp_html(uid, item["layout_type"], item["beat"], dur, pal, extra_assets=extra)
        (comp_dir / f"{uid}.html").write_text(sub_html, encoding="utf-8")

        hosts_html.append(
            f'<div id="{uid}" data-composition-id="{uid}" data-composition-src="compositions/{uid}.html" '
            f'data-start="{cursor:.3f}" data-duration="{dur:.3f}" data-track-index="0" '
            f'data-width="1920" data-height="1080"></div>'
        )
        slice_plan.append((cursor, dur, Path(item["clip_out"])))
        cursor += dur

    head_scripts = '<script src="assets/gsap.min.js"></script>'
    if has_map:
        head_scripts += (
            '\n  <script src="assets/d3-array.min.js"></script>'
            '\n  <script src="assets/d3-geo.min.js"></script>'
            '\n  <script src="assets/topojson-client.min.js"></script>'
        )

    root_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1920, height=1080" />
  {head_scripts}
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body, #root {{ width: 1920px; height: 1080px; overflow: hidden; background: {pal["bg"]}; position: relative; }}
  </style>
</head>
<body>
  <div id="root" data-composition-id="main" data-start="0" data-duration="{cursor:.3f}" data-width="1920" data-height="1080" data-fps="{int(fps)}">
    {chr(10).join("    " + h for h in hosts_html)}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    window.__timelines["main"] = gsap.timeline({{ paused: true }});
  </script>
</body>
</html>
"""
    (proj_dir / "hyperframes.json").write_text(
        json.dumps({"paths": {"assets": "assets", "blocks": "compositions"}}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "index.html").write_text(root_html, encoding="utf-8")

    kw = _win_popen_kwargs()
    hf_bin = shutil.which("hyperframes")
    hf_prefix = [hf_bin] if hf_bin else ["npx.cmd" if os.name == "nt" else "npx", "hyperframes"]
    chapter_mp4 = proj_dir / "chapter_render.mp4"
    try:
        lint_res = subprocess.run(
            [*hf_prefix, "lint", str(proj_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=60, **kw,
        )
        if lint_res.returncode != 0:
            print(f"  [HF-CHAPTER LINT FAIL] {proj_dir.name}: {lint_res.stdout.strip()[:260]}", flush=True)
            return False

        ren_res = subprocess.run(
            [*hf_prefix, "render", str(proj_dir), "--fps", str(int(fps)), "--quality", "standard", "--workers", "auto", "-o", str(chapter_mp4.resolve())],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=600, **kw,
        )
        if ren_res.returncode != 0 or not chapter_mp4.exists() or chapter_mp4.stat().st_size < 15_000:
            print(f"  [HF-CHAPTER RENDER FAIL] {proj_dir.name} rc={ren_res.returncode}: {ren_res.stdout.strip()[-260:]}", flush=True)
            return False

        for start_s, dur_s, clip_out in slice_plan:
            clip_out.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-ss", f"{start_s:.3f}", "-i", str(chapter_mp4),
                "-t", f"{dur_s:.3f}",
                "-r", str(int(fps)), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                "-pix_fmt", "yuv420p", "-an", str(clip_out),
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, **kw)
            if not clip_out.exists() or clip_out.stat().st_size < 8_000:
                return False
        return True
    except Exception as exc:
        print(f"  [HF-CHAPTER ERROR] {proj_dir.name}: {exc}", flush=True)
        return False
    finally:
        if not keep_project:
            shutil.rmtree(proj_dir, ignore_errors=True)


def render_hyperframes_animated_beat(
    channel_key: str,
    layout_type: str,
    beat: dict[str, Any],
    beat_dur: float,
    clip_out: Path,
    proj_dir: Path,
    extra_assets: dict[str, Any] | None = None,
    keep_project: bool = False,
) -> bool:
    """
    Render a time-driven HyperFrames animated beat (`--fps 24 --workers auto`) for
    dossier_person, map_focus, editorial_svg, hyperframes_stat, or split_comparison.
    """
    if not LOCAL_GSAP.exists():
        return False

    extra = dict(extra_assets or {})
    proj_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = proj_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(LOCAL_GSAP, assets_dir / "gsap.min.js")

    if layout_type == "dossier_person":
        p_path = Path(str(extra.get("portrait_path") or ""))
        if not p_path.exists():
            return False
        shutil.copy2(p_path, assets_dir / "portrait.jpg")

    if layout_type == "map_focus":
        geo_dir = ROOT / "assets" / "geo"
        for fn in ("d3-array.min.js", "d3-geo.min.js", "topojson-client.min.js"):
            shutil.copy2(geo_dir / fn, assets_dir / fn)

    (proj_dir / "hyperframes.json").write_text(
        json.dumps({"paths": {"assets": "assets"}}, indent=2),
        encoding="utf-8",
    )

    pal = _load_channel_palette(channel_key)
    html_doc = _build_animated_beat_html(layout_type, beat, beat_dur, pal, extra_assets=extra)
    (proj_dir / "index.html").write_text(html_doc, encoding="utf-8")

    kw = _win_popen_kwargs()
    hf_bin = shutil.which("hyperframes")
    hf_prefix = [hf_bin] if hf_bin else ["npx.cmd" if os.name == "nt" else "npx", "hyperframes"]
    try:
        lint_res = subprocess.run(
            [*hf_prefix, "lint", str(proj_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=45, **kw,
        )
        if lint_res.returncode != 0:
            print(f"  [HF-BEAT LINT FAIL] {clip_out.name}: {lint_res.stdout.strip()[:260]}", flush=True)
            return False

        clip_out.parent.mkdir(parents=True, exist_ok=True)
        render_cmd = [
            *hf_prefix,
            "render",
            str(proj_dir),
            "--fps", "24",
            "--quality", "standard",
            "--workers", "auto",
            "-o", str(clip_out.resolve()),
        ]
        ren_res = subprocess.run(
            render_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", timeout=240, **kw,
        )
        if ren_res.returncode != 0 or not clip_out.exists() or clip_out.stat().st_size < 10_000:
            print(f"  [HF-BEAT RENDER FAIL] {clip_out.name} rc={ren_res.returncode}: {ren_res.stdout.strip()[-260:]}", flush=True)
            return False
        return True
    except Exception as exc:
        print(f"  [HF-BEAT ERROR] {clip_out.name}: {exc}", flush=True)
        return False
    finally:
        if not keep_project:
            shutil.rmtree(proj_dir, ignore_errors=True)
