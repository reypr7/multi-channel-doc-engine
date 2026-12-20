from __future__ import annotations
import os
import base64, hashlib, html, importlib.util, re, subprocess, sys
from pathlib import Path
from typing import Any
from PIL import Image, ImageStat

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
VAULT = ROOT / "VISUAL_VAULT"
VAULT_V3 = VAULT / "v3_builders"
VAULT_GUARDS = VAULT / "guards"
VAULT_REFS = VAULT / "refs"

# archival_demo templates that previously painted full-bleed photos or overlay_photo backdrops
NO_FULLBLEED_OVERRIDES = {
    "cu_torn_paper_bottom_clip",
    "cu_super8_film_gate",
    "cu_gold_year_ruins_plate",
    "cu_portrait_dossier_split",
    "cu_mystery_verdict_freeze",
}

CHANNEL_ALLOWED_EXPLICIT: dict[str, set[str]] = {
    "archival_demo": {
        "cu_dark_relief_date_map", "cu_torn_paper_bottom_clip", "cu_parchment_walnut_desk",
        "cu_super8_film_gate", "cu_gold_year_ruins_plate", "cu_crt_vhs_broadcast",
        "cu_torn_polaroid_board", "cu_portrait_dossier_split", "cu_3d_tilted_press_spotlight",
        "cu_multi_nation_smuggle_map", "cu_mixed_media_smoke_collage", "cu_mystery_verdict_freeze",
        "framed_media_beat",
    },
    "noir_telemetry_demo": {
        "otb_redacted_case_slam", "otb_shell_web_cascade", "otb_double_ledger_glitch",
        "otb_offshore_money_map", "otb_swift_wire_ticker", "otb_waterfall_vanish_chart",
        "otb_3d_document_loupe", "otb_ponzi_collapse_ecg", "otb_corkboard_red_string",
        "otb_kinetic_indictment_wall", "otb_seized_forfeiture_grid", "otb_case_closed_finale",
        "framed_media_beat",
    },
}

CHANNEL_PALETTES: dict[str, dict[str, str]] = {
    "archival_demo": {
        "bg": "#140D09", "bg_alt": "#1B110B", "card": "#EFE7D6", "card_alt": "#EAE0C7",
        "ink": "#F6EEDC", "ink_alt": "#241B13", "accent": "#D9A441", "accent2": "#8F2626",
        "danger": "#8F2626", "font_h": "Bahnschrift, Georgia, serif",
        "font_b": "Georgia, 'Times New Roman', serif", "label": "ARCHIVAL DEMO",
    },
    "noir_telemetry_demo": {
        "bg": "#07090D", "bg_alt": "#0A0E16", "card": "#111622", "card_alt": "#DDE3EC",
        "ink": "#E2E8F0", "ink_alt": "#0F172A", "accent": "#DC2626", "accent2": "#10B981",
        "danger": "#EF4444", "font_h": "Bahnschrift, 'Segoe UI', Arial, sans-serif",
        "font_b": "Consolas, 'Courier New', monospace", "label": "NOIR TELEMETRY",
    },
}

_MOD_CACHE: dict[str, Any] = {}


def _load_file_module(mod_key: str, path: Path):
    if mod_key in _MOD_CACHE:
        return _MOD_CACHE[mod_key]
    if not path.exists():
        raise FileNotFoundError(f"VISUAL_VAULT_MISSING: {path}")
    spec = importlib.util.spec_from_file_location(mod_key, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load vault module spec: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[mod_key] = mod
    return mod


def load_vault_v3_module(py_name: str):
    """Strictly imports channel builder from Admin-sealed VISUAL_VAULT\\v3_builders\\."""
    return _load_file_module(f"vault_v3_{Path(py_name).stem}", VAULT_V3 / py_name)


def relock_durations_to_total(durs: list[float], target_total: float, fps: int = 24) -> list[float]:
    """Scales and cumulatively rounds durations to eliminate multi-minute AV drift (<= 1 frame)."""
    if not durs:
        return durs
    cur_sum = sum(max(0.05, float(d)) for d in durs)
    target_frames = max(len(durs), int(round(max(0.5, float(target_total)) * fps)))
    cum_ideal = 0.0
    cum_frames = 0
    out: list[float] = []
    for i, d in enumerate(durs):
        cum_ideal += (max(0.05, float(d)) / cur_sum) * target_frames
        if i == len(durs) - 1:
            fr = max(1, target_frames - cum_frames)
        else:
            max_here = target_frames - cum_frames - (len(durs) - 1 - i)
            fr = max(1, min(max_here, int(round(cum_ideal)) - cum_frames))
        cum_frames += fr
        out.append(round(fr / float(fps), 6))
    return out


def validate_vault_beat(raw: dict[str, Any], idx: int, total: int, channel_key: str) -> dict[str, Any]:
    allowed = CHANNEL_ALLOWED_EXPLICIT.get(channel_key, CHANNEL_ALLOWED_EXPLICIT["noir_telemetry_demo"])
    req = str(raw.get("module") or raw.get("template") or "framed_media_beat").strip().lower()
    chosen = req if req in allowed else "framed_media_beat"
    narr = re.sub(r"\s+", " ", str(raw.get("narration") or "")).strip()
    hl = re.sub(r"\s+", " ", str(raw.get("headline") or "")).strip() or f"BEAT {idx+1}"
    kicker = re.sub(r"\s+", " ", str(raw.get("kicker") or "")).strip().upper()[:26] or CHANNEL_PALETTES.get(channel_key, {}).get("label", "ARCHIVE")
    mq = str(raw.get("media_query") or hl).strip()
    amq = str(raw.get("alt_media_query") or mq).strip()
    stat_val = str(raw.get("stat_value") or raw.get("stat_number") or "").strip()
    stat_lbl = str(raw.get("stat_label") or "").strip()
    pqs = []
    for q in (mq, amq, *(raw.get("photo_queries") or [])):
        qs = str(q or "").strip()
        if qs and qs not in pqs:
            pqs.append(qs)
    out = dict(raw)
    out.update({
        "id": f"{idx+1:02d}_{chosen}",
        "module": chosen,
        "template": chosen,
        "visual_type": chosen,
        "headline": hl[:48],
        "kicker": kicker,
        "narration": narr,
        "subtitle": narr,
        "media_query": mq,
        "alt_media_query": amq,
        "photo_queries": pqs or [hl],
        "person_name": str(raw.get("person_name") or "").strip(),
        "stat_number": stat_val,
        "stat_value": stat_val,
        "stat_label": stat_lbl,
        "props": raw.get("props") if isinstance(raw.get("props"), dict) else {},
    })
    return out


def dhash64(img_path: Path) -> int:
    im = Image.open(img_path).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(im.getdata())
    bits = 0
    for r in range(8):
        base = r * 9
        for c in range(8):
            bits = (bits << 1) | (1 if px[base + c] > px[base + c + 1] else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _is_dhash_dupe(h: int, used_dhashes: set[int], max_dist: int = 8) -> bool:
    return any(_hamming(h, prev) <= max_dist for prev in used_dhashes)


def _fetch_unique_photo_uri(
    queries: list[str],
    cache_dir: Path,
    ep_dir: Path,
    channel_key: str,
    used_urls: set[str],
    used_hashes: set[str],
    used_dhashes: set[int],
    size: tuple[int, int] = (960, 640),
) -> str:
    try:
        import src.render.media_fetcher as media_fetcher
    except Exception:
        return ""
    for q in queries[:4]:
        q_clean = str(q or "").strip()
        if not q_clean:
            continue
        try:
            _, jpg_p = media_fetcher.fetch_documentary_image(
                [q_clean],
                cache_dir=cache_dir,
                ep_dir=ep_dir,
                channel_key=channel_key,
                used_urls=used_urls,
                used_hashes=used_hashes,
                target_size=size,
                darken=0.94,
                saturation=0.88,
                return_path=True,
            )
            if not jpg_p:
                continue
            pp = Path(jpg_p)
            if not pp.exists() or pp.stat().st_size < 4000:
                continue
            with Image.open(pp) as _chk_im:
                if ImageStat.Stat(_chk_im.convert('L')).mean[0] < 28.0:
                    continue
            dh = dhash64(pp)
            if _is_dhash_dupe(dh, used_dhashes, max_dist=8):
                continue
            used_dhashes.add(dh)
            return pp.as_uri()
        except Exception:
            continue
    return ""


def _tex_uri(ch_key: str, alt: bool) -> str:
    if ch_key == "archival_demo":
        name = "walnut_wood.png" if alt else "oxblood_felt.png"
        cand = VAULT_REFS / "archival_v3_locked" / "assets" / "tex" / name
        if cand.exists():
            return cand.as_uri()
    return ""


def _grain_uri() -> str:
    cand = VAULT_REFS / "archival_v3_locked" / "assets" / "tex" / "grain_tile.png"
    return cand.as_uri() if cand.exists() else ""


def _build_framed_html(
    sc: dict[str, Any],
    channel_key: str,
    photo_uris: list[str],
    vw: int,
    vh: int,
    frame_style: str,
    variant: str,
    beat_dur: float,
) -> str:
    pal = CHANNEL_PALETTES.get(channel_key, CHANNEL_PALETTES["noir_telemetry_demo"])
    alt = (variant == "alt_flip")
    hl = html.escape(str(sc.get("headline") or "").strip()[:56])
    kicker = html.escape(str(sc.get("kicker") or pal["label"]).strip().upper()[:30])
    narr = html.escape(str(sc.get("narration") or "").strip()[:150])
    stat_v = html.escape(str(sc.get("stat_value") or sc.get("stat_number") or "").strip()[:18])
    stat_l = html.escape(str(sc.get("stat_label") or "").strip().upper()[:26])
    tmpl = str(sc.get("template") or "framed_media_beat")
    sx = vw / 1280.0
    sy = vh / 720.0

    # Tactile backgrounds per channel (ZERO full-bleed photos on archival_demo!)
    if channel_key == "archival_demo":
        tex = _tex_uri("archival_demo", alt or ("walnut" in frame_style) or (tmpl == "cu_gold_year_ruins_plate"))
        bg_css = (
            f"background: radial-gradient(circle at 60% 48%, rgba(45,20,12,0.18) 0%, rgba(12,7,4,0.86) 100%), "
            f"url('{tex}') center/cover no-repeat #140d09;"
            if tex else f"background: radial-gradient(circle at 55% 45%, #24160e 0%, #100b08 82%);"
        )
        fg = pal["ink"]
        paper_card = "#efe7d6"
        card_ink = "#241b13"
        border_col = "rgba(217,164,65,0.38)"
    elif channel_key == "noir_telemetry_demo":
        bg_css = (
            "background: "
            "linear-gradient(rgba(226,232,240,0.036) 1px, transparent 1px) 0 0 / 24px 24px, "
            "linear-gradient(90deg, rgba(226,232,240,0.036) 1px, transparent 1px) 0 0 / 24px 24px, "
            "linear-gradient(rgba(220,38,38,0.07) 1px, transparent 1px) 0 0 / 120px 120px, "
            "linear-gradient(90deg, rgba(220,38,38,0.07) 1px, transparent 1px) 0 0 / 120px 120px, "
            "radial-gradient(circle at 50% 45%, #0d1320 0%, #07090d 72%, #030407 100%);"
        )
        fg = pal["ink"]
        paper_card = pal["card_alt"] if alt else pal["card"]
        card_ink = pal["ink_alt"] if alt else pal["ink"]
        border_col = "rgba(220,38,38,0.45)"
    elif channel_key == "archival_demo":
        if alt:
            bg_css = "background: radial-gradient(circle at 50% 45%, #f0efe9 0%, #e0ded7 100%);"
            fg = pal["ink_alt"]
            paper_card = "#16171b"
            card_ink = "#f4f3ef"
        else:
            bg_css = "background: radial-gradient(circle at 50% 45%, #17171c 0%, #0c0c0f 85%);"
            fg = pal["ink"]
            paper_card = "#eceae3"
            card_ink = "#1f242a"
        border_col = "rgba(224,142,69,0.45)"
    elif channel_key == "noir_telemetry_demo":
        bg_css = (
            "background: radial-gradient(circle at 18% 20%, rgba(244,63,94,0.12) 0%, transparent 42%), "
            "radial-gradient(circle at 86% 78%, rgba(37,99,235,0.13) 0%, transparent 44%), #f6f3ee;"
        )
        fg = pal["ink"]
        paper_card = "#ffffff"
        card_ink = "#0f172a"
        border_col = "rgba(37,99,235,0.28)"
    else:  # archival_demo
        bg_css = (
            "background: linear-gradient(rgba(184,241,53,0.03) 1px, transparent 1px) 0 0 / 56px 56px, "
            "linear-gradient(90deg, rgba(184,241,53,0.03) 1px, transparent 1px) 0 0 / 56px 56px, #0b0d11;"
        )
        fg = pal["ink"]
        paper_card = pal["card"]
        card_ink = pal["ink"]
        border_col = "rgba(184,241,53,0.34)"

    # Determine left vs right orientation (never mirror text!)
    flip_side = alt or ("left" in frame_style)
    p1 = photo_uris[0] if len(photo_uris) >= 1 else ""
    p2 = photo_uris[1] if len(photo_uris) >= 2 else ""

    # Photo filter tuned to channel DNA
    img_filter = (
        "sepia(0.24) contrast(1.08) brightness(0.92)" if channel_key == "archival_demo" else
        ("grayscale(0.55) contrast(1.18) brightness(0.88)" if channel_key == "noir_telemetry_demo" else "contrast(1.04) saturate(0.96)")
    )

    is_super8 = (tmpl == "cu_super8_film_gate")
    is_oval = ("oval" in frame_style) or (tmpl == "cu_portrait_dossier_split")
    is_diptych = ("diptych" in frame_style or "polaroid" in frame_style) and bool(p1 and p2)

    if p1 and is_diptych:
        visual_html = f"""
        <div class="dip-wrap" id="viz">
          <div class="card-frame" style="width:295px;transform:rotate(-3.2deg);margin-right:-24px;z-index:1;">
            <img src="{p1}" style="height:260px;filter:{img_filter};"/>
            <div class="cap mono"><span>EXHIBIT A</span><span>{kicker[:14]}</span></div>
          </div>
          <div class="card-frame" style="width:295px;transform:rotate(2.8deg);margin-top:68px;z-index:2;">
            <img src="{p2}" style="height:260px;filter:{img_filter};"/>
            <div class="cap mono"><span>EXHIBIT B</span><span>ARCHIVE</span></div>
          </div>
        </div>"""
    elif p1 and is_super8:
        sprockets = "".join('<span class="sp"></span>' for _ in range(7))
        visual_html = f"""
        <div class="s8-wrap" id="viz">
          <div class="s8-rail">{sprockets}</div>
          <div class="s8-gate"><img src="{p1}" style="filter:{img_filter};"/></div>
          <div class="s8-rail">{sprockets}</div>
          <div class="s8-lbl mono">16MM ARCHIVE REEL &middot; {kicker[:16]}</div>
        </div>"""
    elif p1 and is_oval:
        visual_html = f"""
        <div class="oval-wrap" id="viz">
          <div class="oval-ring"><img src="{p1}" style="filter:{img_filter};"/></div>
          <div class="oval-cap mono">{kicker[:24]}</div>
        </div>"""
    elif p1:
        tape_html = '<div class="tape tl"></div><div class="tape tr"></div>' if channel_key == "archival_demo" else ""
        tilt = "-2.2deg" if flip_side else "2.1deg"
        visual_html = f"""
        <div class="single-wrap" id="viz" style="transform:rotate({tilt});">
          {tape_html}
          <img src="{p1}" style="filter:{img_filter};"/>
          <div class="cap mono"><span>{kicker[:16]}</span><span>{'PLATE II' if alt else 'PLATE I'}</span></div>
        </div>"""
    else:
        # Clean typographic / stat evidence plate (zero recycled images!)
        big_txt = stat_v if stat_v else hl.split(" ")[0]
        sub_txt = stat_l if stat_l else kicker
        visual_html = f"""
        <div class="plate-wrap" id="viz">
          <div class="plate-k mono">{sub_txt}</div>
          <div class="plate-big">{big_txt}</div>
          <div class="plate-rule"></div>
          <div class="plate-n">{narr[:96]}</div>
        </div>"""

    text_order = "order:2;" if flip_side else "order:1;"
    viz_order = "order:1;" if flip_side else "order:2;"
    stat_badge = f'<div class="stat-pill mono"><b>{stat_v}</b> {stat_l}</div>' if stat_v else ""
    grain_div = f'<div class="grain" style="background-image:url(\'{_grain_uri()}\');"></div>' if (channel_key == "archival_demo" and _grain_uri()) else ""

    return f"""<!doctype html>
<html><head><meta charset="utf-8"/>
<style>
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  html,body {{ width:{vw}px; height:{vh}px; overflow:hidden; background:{pal['bg']}; color:{fg}; font-family:{pal['font_b']}; }}
  .canvas {{ width:1280px; height:720px; transform:scale({sx:.6f},{sy:.6f}); transform-origin:0 0; position:relative; overflow:hidden; {bg_css} }}
  .frame-border {{ position:absolute; inset:26px; border:1px solid {border_col}; opacity:0.55; pointer-events:none; }}
  .layout {{ position:absolute; inset:64px 72px; display:flex; align-items:center; justify-content:space-between; gap:52px; }}
  .txt {{ flex:1; max-width:560px; {text_order} }}
  .viz-slot {{ flex:1; display:flex; align-items:center; justify-content:center; {viz_order} }}
  .bar {{ width:78px; height:4px; background:{pal['accent']}; margin-bottom:18px; transform-origin:left center; }}
  .kicker {{ font-family:Consolas,monospace; font-size:13.5px; letter-spacing:0.2em; color:{pal['accent']}; margin-bottom:14px; text-transform:uppercase; }}
  .title {{ font-family:{pal['font_h']}; font-size:56px; line-height:1.02; font-weight:700; letter-spacing:0.015em; margin-bottom:18px; }}
  .narr {{ font-size:21px; line-height:1.45; opacity:0.86; }}
  .stat-pill {{ display:inline-block; margin-top:24px; padding:8px 14px; border:1px solid {pal['accent']}; font-size:13px; letter-spacing:0.1em; color:{pal['accent']}; background:rgba(0,0,0,0.22); }}
  .stat-pill b {{ color:{fg}; font-size:15px; margin-right:6px; }}
  .single-wrap, .card-frame {{
    position:relative; width:468px; background:{paper_card}; color:{card_ink};
    padding:14px 14px 44px 14px; border:1px solid rgba(0,0,0,0.22);
    box-shadow:0 28px 60px rgba(0,0,0,0.52);
  }}
  .single-wrap img, .card-frame img {{ width:100%; height:365px; object-fit:cover; display:block; border:1px solid rgba(0,0,0,0.2); }}
  .cap {{ position:absolute; left:16px; right:16px; bottom:13px; font-size:11.5px; letter-spacing:0.12em; display:flex; justify-content:space-between; opacity:0.8; }}
  .tape {{ position:absolute; width:82px; height:24px; top:-11px; background:rgba(218,194,146,0.58); box-shadow:0 2px 5px rgba(0,0,0,0.2); }}
  .tape.tl {{ left:24px; transform:rotate(-15deg); }} .tape.tr {{ right:24px; transform:rotate(14deg); }}
  .dip-wrap {{ display:flex; align-items:flex-start; justify-content:center; }}
  .s8-wrap {{ background:#110d0b; padding:12px 14px; border:1px solid {border_col}; box-shadow:0 28px 60px rgba(0,0,0,0.68); width:490px; }}
  .s8-rail {{ display:flex; justify-content:space-between; padding:4px 2px; }}
  .sp {{ width:22px; height:12px; border-radius:2px; background:#050303; border:1px solid #3c2b1f; }}
  .s8-gate img {{ width:100%; height:310px; object-fit:cover; display:block; border-radius:8px; }}
  .s8-lbl {{ margin-top:8px; font-size:11px; letter-spacing:0.18em; color:{pal['accent']}; text-align:center; }}
  .oval-wrap {{ display:flex; flex-direction:column; align-items:center; gap:14px; }}
  .oval-ring {{ width:350px; height:420px; border-radius:50%; padding:10px; border:3px solid {pal['accent']}; background:{paper_card}; box-shadow:0 28px 60px rgba(0,0,0,0.58); overflow:hidden; }}
  .oval-ring img {{ width:100%; height:100%; object-fit:cover; border-radius:50%; display:block; }}
  .oval-cap {{ font-size:12px; letter-spacing:0.2em; color:{pal['accent']}; }}
  .plate-wrap {{ width:470px; min-height:330px; background:{paper_card}; color:{card_ink}; border:1px solid {border_col}; border-top:5px solid {pal['accent']}; padding:38px 36px; box-shadow:0 28px 60px rgba(0,0,0,0.48); display:flex; flex-direction:column; justify-content:center; }}
  .plate-k {{ font-size:12.5px; letter-spacing:0.18em; color:{pal['accent']}; margin-bottom:12px; }}
  .plate-big {{ font-family:{pal['font_h']}; font-size:66px; line-height:1; font-weight:700; margin-bottom:16px; }}
  .plate-rule {{ width:64px; height:3px; background:{pal['accent']}; margin-bottom:16px; }}
  .plate-n {{ font-size:17px; line-height:1.45; opacity:0.82; }}
  .mono {{ font-family:Consolas, 'Courier New', monospace; }}
  .grain {{ position:absolute; inset:0; opacity:0.08; mix-blend-mode:overlay; pointer-events:none; }}
  .vig {{ position:absolute; inset:0; pointer-events:none; background:radial-gradient(circle at 50% 48%, transparent 56%, rgba(0,0,0,0.42) 100%); }}
</style></head>
<body>
<div class="canvas">
  <div class="frame-border"></div>
  <div class="layout">
    <div class="txt" id="txt">
      <div class="bar" id="bar"></div>
      <div class="kicker">{kicker}</div>
      <div class="title">{hl}</div>
      <div class="narr">{narr}</div>
      {stat_badge}
    </div>
    <div class="viz-slot">{visual_html}</div>
  </div>
  {'<div class="vig"></div>' if channel_key in ('archival_demo','noir_telemetry_demo','archival_demo') else ''}
  {grain_div}
</div>
<script>
  const dur = {max(0.5, beat_dur):.4f};
  const clamp = (x,a=0,b=1)=>Math.max(a,Math.min(b,x));
  const easeOut = x => 1 - Math.pow(1 - x, 3);
  window.renderAt = function(t) {{
    const p = clamp(t / dur);
    const pin = easeOut(clamp(t / 0.55));
    const txt = document.getElementById('txt');
    const bar = document.getElementById('bar');
    const viz = document.getElementById('viz');
    const bpin = easeOut(clamp(t / 0.28));
    if (bar) bar.style.transform = `scaleX(${{(0.18 + 0.82 * bpin).toFixed(4)}})`;
    if (txt) {{ txt.style.opacity = pin.toFixed(4); txt.style.transform = `translateY(${{(16*(1-pin)).toFixed(1)}}px)`; }}
    if (viz) {{
      const sc = 0.96 + 0.055 * p;
      const baseRot = viz.style.transform.match(/rotate\\([^)]+\\)/);
      const rStr = baseRot ? baseRot[0] + ' ' : '';
      viz.style.opacity = easeOut(clamp((t - 0.04) / 0.55)).toFixed(4);
      viz.style.transform = `${{rStr}}translateY(${{(18*(1-pin)).toFixed(1)}}px) scale(${{sc.toFixed(4)}})`;
    }}
  }};
  window.renderAt(0);
</script>
</body></html>"""


def render_framed_media_beat(
    ctx,
    sc: dict[str, Any],
    beat_dur: float,
    clip_out: Path,
    cache_dir: Path,
    ep_dir: Path,
    channel_key: str,
    used_urls: set[str],
    used_hashes: set[str],
    used_dhashes: set[int],
    fps: int = 24,
    vw: int = 1920,
    vh: int = 1080,
) -> None:
    pqs = [str(q).strip() for q in (sc.get("photo_queries") or []) if str(q).strip()]
    for q in (sc.get("media_query"), sc.get("alt_media_query"), sc.get("headline")):
        qs = str(q or "").strip()
        if qs and qs not in pqs:
            pqs.append(qs)

    frame_style = str(sc.get("media_frame") or "framed_right_card")
    variant = str(sc.get("visual_variant") or "primary")
    want_two = ("diptych" in frame_style) or ("polaroid" in frame_style)

    photo_uris: list[str] = []
    u1 = _fetch_unique_photo_uri(pqs, cache_dir, ep_dir, channel_key, used_urls, used_hashes, used_dhashes)
    if u1:
        photo_uris.append(u1)
        if want_two and len(pqs) >= 2:
            u2 = _fetch_unique_photo_uri(pqs[1:], cache_dir, ep_dir, channel_key, used_urls, used_hashes, used_dhashes)
            if u2:
                photo_uris.append(u2)

    html_doc = _build_framed_html(sc, channel_key, photo_uris, vw, vh, frame_style, variant, beat_dur)
    html_p = cache_dir / f"{clip_out.stem}_framed.html"
    html_p.write_text(html_doc, encoding="utf-8")

    total_frames = max(12, int(round(beat_dur * fps)))
    ff = subprocess.Popen(
        [
            "ffmpeg", "-y",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", str(fps), "-i", "-",
            "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-g", str(fps * 2), "-bf", "0", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
            str(clip_out),
        ],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    assert ff.stdin is not None
    page = ctx.new_page()
    try:
        page.goto(html_p.as_uri(), wait_until="load")
        page.wait_for_timeout(120)
        for f in range(total_frames):
            page.evaluate(f"window.renderAt({f / float(fps):.5f})")
            ff.stdin.write(page.screenshot(type="jpeg", quality=88))
    finally:
        page.close()
        ff.stdin.close()
        ff.wait()