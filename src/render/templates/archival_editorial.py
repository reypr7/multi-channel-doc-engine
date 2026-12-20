from __future__ import annotations

import base64
import html
import json
import math
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import src.render.media_fetcher as media_fetcher
CU_WORLD_A_CINEMA = (
    "cu_dark_relief_date_map",
    "cu_super8_film_gate",
    "cu_gold_year_ruins_plate",
    "cu_crt_vhs_broadcast",
    "cu_multi_nation_smuggle_map",
    "cu_mystery_verdict_freeze",
    "archival_photo_zoom",
    "cinematic_broll",
)

CU_WORLD_B_PAPER = (
    "cu_torn_paper_bottom_clip",
    "cu_parchment_walnut_desk",
    "cu_torn_polaroid_board",
    "cu_portrait_dossier_split",
    "cu_3d_tilted_press_spotlight",
    "cu_mixed_media_smoke_collage",
)

CU_LOCKED_TEMPLATES = (
    "cu_dark_relief_date_map",
    "cu_torn_paper_bottom_clip",
    "cu_parchment_walnut_desk",
    "cu_super8_film_gate",
    "cu_gold_year_ruins_plate",
    "cu_crt_vhs_broadcast",
    "cu_torn_polaroid_board",
    "cu_portrait_dossier_split",
    "cu_3d_tilted_press_spotlight",
    "cu_multi_nation_smuggle_map",
    "cu_mixed_media_smoke_collage",
    "cu_mystery_verdict_freeze",
)

# Prevent back-to-back dense map or document-reading templates
CU_DENSE_DOCS_MAPS = {
    "cu_dark_relief_date_map",
    "cu_multi_nation_smuggle_map",
    "cu_parchment_walnut_desk",
    "cu_3d_tilted_press_spotlight",
}

CU_ALL_ALLOWED = set(CU_WORLD_A_CINEMA) | set(CU_WORLD_B_PAPER)

WORLD_MAP_CU = {
    **{t: "world_a" for t in CU_WORLD_A_CINEMA},
    **{t: "world_b" for t in CU_WORLD_B_PAPER},
}


def cu_template_family(tmpl: str) -> str:
    if tmpl in CU_DENSE_DOCS_MAPS:
        return "chart"
    if tmpl in ("cu_super8_film_gate", "cu_gold_year_ruins_plate", "cu_crt_vhs_broadcast", "cu_mystery_verdict_freeze", "archival_photo_zoom", "cinematic_broll"):
        return "photo"
    return "editorial"


def cu_template_world(tmpl: str) -> str:
    return WORLD_MAP_CU.get(tmpl, "world_a")


def _esc(val: Any, default: str = "") -> str:
    s = str(val or default or "").strip()
    return html.escape(s)


def _win_popen_kwargs() -> dict:
    kw = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000
    return kw


def _base_css(vw: int = 1920) -> str:
    scale_css = f"html {{ zoom: {vw / 1920.0:.6f}; }}" if vw != 1920 else ""
    return f"""
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{ width: 1920px; height: 1080px; overflow: hidden; font-family: Georgia, 'Times New Roman', serif; background:#120F0D; color:#F5F0E6; }}
    {scale_css}
    .font-cond {{ font-family: 'Bahnschrift Condensed', 'Bahnschrift', 'Impact', sans-serif; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; }}
    .font-serif {{ font-family: Georgia, 'Times New Roman', serif; }}
    .font-mono {{ font-family: 'Consolas', 'Courier New', monospace; font-variant-numeric: tabular-nums; }}
    """


def _js_rt() -> str:
    return """
    window.__clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    window.__easeOut = (x) => 1 - Math.pow(1 - window.__clamp(x, 0, 1), 3.6);
    window.__easeIO = (x) => { const c = window.__clamp(x, 0, 1); return c < 0.5 ? 4*c*c*c : 1 - Math.pow(-2*c+2, 3)/2; };
    """


def _short_punch(txt: Any, max_words: int = 5, default: str = "archival_demo ARCHIVE") -> str:
    words = re.sub(r"[^A-Za-z0-9$%.\-+&/ ]+", " ", str(txt or "")).split()
    return " ".join(words[:max_words]).strip() or default


def _first_year_or_date(sc: dict, fallback: str = "") -> str:
    yt = str(sc.get("year_tag") or "").strip()
    if yt and any(c.isdigit() for c in yt):
        return yt.upper()[:20]
    blob = f"{sc.get('headline', '')} {sc.get('narration', '')}"
    m = re.search(r"(\b\d{1,2}\s+(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\s+\d{4}\b|\b(?:1[4-9]\d{2}|20[0-2]\d)\b)", blob, re.I)
    return m.group(1).upper()[:20] if m else fallback


def _extract_hl(sc: dict, fallback: str = "recorded in the archival dispatch log") -> str:
    for h in (sc.get("highlight_phrases") or []):
        hs = str(h or "").strip()
        if 4 <= len(hs) <= 46:
            return hs
    narr = str(sc.get("narration") or sc.get("subtext") or "").strip()
    m = re.search(r"([A-Za-z0-9$][A-Za-z0-9$,.\-\s]{6,38})", narr)
    return m.group(1).strip()[:42] if m else fallback


def _pick_cu_photo_queries(sc: dict) -> list[str]:
    out = [str(q).strip() for q in (sc.get("photo_queries") or []) if str(q).strip()]
    hl = _short_punch(sc.get("headline") or "", 4, "")
    if hl and len(out) < 3:
        out.append(f"{hl} historical archive")
    for fb in (
        "Brihadeeswarar Temple Thanjavur",
        "Hampi stone chariot temple",
        "Metropolitan Museum of Art",
        "Ellora Caves stone temple",
        "Library of Congress reading room",
    ):
        if fb not in out:
            out.append(fb)
    return out


def _fetch_wiki_portrait_local(name: str, cache_dir: Path, tag: str) -> str:
    slug_safe = re.sub(r"[^A-Za-z0-9_]", "_", name)[:28]
    out_p = cache_dir / f"cu_port_{tag}_{slug_safe}.jpg"
    if out_p.exists() and out_p.stat().st_size > 8_000:
        return "data:image/jpeg;base64," + base64.b64encode(out_p.read_bytes()).decode("ascii")
    try:
        q = urllib.parse.quote(name.strip().replace(" ", "_"))
        data = media_fetcher._http_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{q}", timeout=10)
        src = str(((data.get("originalimage") or {}).get("source")) or ((data.get("thumbnail") or {}).get("source")) or "")
        if src:
            raw = media_fetcher._http_bytes(src, timeout=12)
            if len(raw) > 8_000:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(raw)
                return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        pass
    return ""


_CU_MONTH_RE = __import__("re").compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"(?:\s+\d{1,2},?)?\s+(?:1[0-9]{3}|20[0-9]{2})\b"
    r"|\b\d{1,2}\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(?:1[0-9]{3}|20[0-9]{2})\b",
    __import__("re").I,
)
_CU_YEAR_RE = __import__("re").compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")

# (regex_label, display_name, lon, lat, [min_lon, min_lat, max_lon, max_lat] | None)
_CU_GAZETTEER = [
    ("north atlantic", "NORTH ATLANTIC", -36.0, 38.0, [-78, 20, 8, 56]),
    ("atlantic ocean", "ATLANTIC OCEAN", -36.0, 36.0, [-78, 16, 10, 56]),
    ("atlantic", "ATLANTIC OCEAN", -36.0, 36.0, [-78, 18, 10, 56]),
    ("pacific ocean", "PACIFIC OCEAN", -155.0, 12.0, [-170, -25, -105, 50]),
    ("indian ocean", "INDIAN OCEAN", 74.0, -8.0, [40, -32, 110, 26]),
    ("mediterranean", "MEDITERRANEAN SEA", 17.0, 35.5, [-8, 29, 38, 46]),
    ("north sea", "NORTH SEA", 3.5, 56.0, [-10, 49, 15, 62]),
    ("caribbean", "CARIBBEAN SEA", -73.0, 15.5, [-90, 6, -56, 28]),
    ("north atlantic", "NORTH ATLANTIC", -7.587, 58.288, [-18, 50, 8, 63]),
    ("north atlantic", "NORTH ATLANTIC", -7.587, 58.288, [-18, 50, 8, 63]),
    ("mary celeste", "NORTH ATLANTIC", -17.25, 38.33, [-78, 24, 6, 52]),
    ("strait of gibraltar", "GIBRALTAR", -5.35, 36.14, [-24, 26, 14, 48]),
    ("gibraltar", "GIBRALTAR", -5.35, 36.14, [-24, 26, 14, 48]),
    ("azores", "AZORES", -25.67, 37.74, [-48, 26, 2, 49]),
    ("bermuda", "BERMUDA", -64.75, 32.31, [-84, 18, -45, 44]),
    ("new york", "NEW YORK", -74.006, 40.713, [-92, 28, -52, 52]),
    ("san francisco", "SAN FRANCISCO", -122.419, 37.775, [-140, 24, -100, 50]),
    ("miami", "MIAMI", -80.192, 25.762, [-96, 14, -62, 38]),
    ("london", "LONDON", -0.128, 51.507, [-18, 42, 18, 60]),
    ("scotland", "SCOTLAND", -4.202, 56.491, [-18, 49, 10, 63]),
    ("paris", "PARIS", 2.352, 48.857, [-14, 39, 20, 57]),
    ("lisbon", "LISBON", -9.139, 38.722, [-26, 28, 10, 49]),
    ("rome", "ROME", 12.496, 41.903, [-4, 32, 28, 52]),
    ("berlin", "BERLIN", 13.405, 52.52, [-4, 43, 30, 60]),
    ("zurich", "ZURICH", 8.542, 47.377, [-8, 38, 25, 56]),
    ("geneva", "GENEVA", 6.143, 46.204, [-10, 37, 22, 55]),
    ("moscow", "MOSCOW", 37.617, 55.756, [18, 44, 58, 64]),
    ("cairo", "CAIRO", 31.236, 30.044, [12, 18, 50, 42]),
    ("alexandria", "ALEXANDRIA", 29.919, 31.20, [10, 20, 48, 42]),
    ("dubai", "DUBAI", 55.271, 25.205, [36, 12, 74, 37]),
    ("mumbai", "MUMBAI", 72.878, 19.076, [58, 4, 98, 38]),
    ("bombay", "MUMBAI", 72.878, 19.076, [58, 4, 98, 38]),
    ("new delhi", "NEW DELHI", 77.209, 28.614, [58, 4, 98, 38]),
    ("delhi", "DELHI", 77.209, 28.614, [58, 4, 98, 38]),
    ("chennai", "CHENNAI", 80.271, 13.083, [58, 4, 98, 38]),
    ("kolkata", "KOLKATA", 88.364, 22.573, [58, 4, 98, 38]),
    ("hyderabad", "HYDERABAD", 78.487, 17.385, [58, 4, 98, 38]),
    ("bangalore", "BENGALURU", 77.595, 12.972, [58, 4, 98, 38]),
    ("bengaluru", "BENGALURU", 77.595, 12.972, [58, 4, 98, 38]),
    ("pazhuvur", "PAZHUVUR", 79.115, 11.055, [58, 4, 98, 38]),
    ("bangkok", "BANGKOK", 100.502, 13.756, [72, 2, 118, 34]),
    ("phnom penh", "PHNOM PENH", 104.928, 11.556, [72, 2, 118, 34]),
    ("thailand", "THAILAND", 100.502, 15.20, [72, 2, 118, 34]),
    ("cambodia", "CAMBODIA", 104.928, 12.60, [72, 2, 118, 34]),
    ("singapore", "SINGAPORE", 103.82, 1.352, [76, -12, 122, 24]),
    ("hong kong", "HONG KONG", 114.169, 22.32, [90, 8, 132, 36]),
    ("tokyo", "TOKYO", 139.692, 35.69, [118, 22, 155, 48]),
    ("japan", "JAPAN", 138.253, 36.205, [118, 22, 155, 48]),
    ("beijing", "BEIJING", 116.407, 39.904, [92, 20, 138, 52]),
    ("china", "CHINA", 104.195, 35.862, [74, 15, 132, 52]),
    ("cayman", "CAYMAN ISLANDS", -81.25, 19.313, [-98, 6, -60, 32]),
    ("panama", "PANAMA", -79.52, 8.982, [-96, -4, -62, 24]),
    ("iceland", "ICELAND", -19.02, 64.963, [-38, 52, 6, 72]),
    ("greenland", "GREENLAND", -42.604, 71.707, [-72, 52, -8, 78]),
    ("india", "INDIA", 78.963, 21.594, [58, 3, 106, 39]),
    ("britain", "BRITAIN", -2.0, 54.0, [-18, 46, 16, 62]),
    ("england", "ENGLAND", -1.5, 52.5, [-18, 46, 16, 62]),
    ("europe", "EUROPE", 14.0, 50.0, [-16, 34, 42, 63]),
    ("africa", "AFRICA", 20.0, 6.0, [-20, -35, 54, 38]),
    ("russia", "RUSSIA", 65.0, 58.0, [20, 40, 135, 70]),
    ("united states", "UNITED STATES", -96.0, 39.0, [-130, 20, -64, 52]),
    ("egypt", "EGYPT", 30.802, 26.821, [12, 16, 48, 38]),
]


def _cu_fmt_latlon(lon: float, lat: float) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.2f}\u00b0{ns}, {abs(lon):.2f}\u00b0{ew}"


def _cu_extract_date_label(sc: dict) -> str:
    for raw in (sc.get("year"), sc.get("date"), sc.get("kicker"), sc.get("headline"), sc.get("narration")):
        s = str(raw or "").strip()
        if not s:
            continue
        m = _CU_MONTH_RE.search(s)
        if m:
            return m.group(0).upper()
    for raw in (sc.get("year"), sc.get("date"), sc.get("kicker"), sc.get("headline"), sc.get("narration")):
        s = str(raw or "").strip()
        if not s:
            continue
        m = _CU_YEAR_RE.search(s)
        if m:
            return m.group(1)
    return _short_punch(str(sc.get("headline") or "ARCHIVE RECORD"), 3).upper()


def _cu_resolve_places(sc: dict, city_coords: dict[str, list[float]]) -> list[dict]:
    _re = __import__("re")
    found: list[dict] = []
    seen: set[str] = set()

    def _add(label: str, lon: float, lat: float, bbox=None) -> None:
        key = label.upper().strip()
        if key and key not in seen:
            seen.add(key)
            found.append({"label": key[:18], "xy": [float(lon), float(lat)], "bbox": bbox})

    for c in (sc.get("cities") or []):
        ck = str(c).strip().upper()
        if ck in city_coords:
            lon, lat = city_coords[ck]
            _add(ck, lon, lat, None)

    text_blob = " ".join(
        str(sc.get(k) or "") for k in ("location", "headline", "kicker", "narration", "media_query", "alt_media_query")
    ).lower()

    matches: list[tuple[int, int, str, float, float, object]] = []
    for pat, label, lon, lat, bbox in _CU_GAZETTEER:
        m = _re.search(r"\b" + _re.escape(pat) + r"\b", text_blob)
        if m:
            matches.append((m.start(), -len(pat), label, lon, lat, bbox))
    matches.sort()
    for _, _, label, lon, lat, bbox in matches:
        _add(label, lon, lat, bbox)

    if not found:
        for ck, coords in city_coords.items():
            ck_l = ck.lower()
            if len(ck_l) >= 4 and _re.search(r"\b" + _re.escape(ck_l) + r"\b", text_blob):
                _add(ck, coords[0], coords[1], None)
                if len(found) >= 3:
                    break
    return found


def _html_cu_dark_relief_date_map(sc: dict, geo: dict[str, str], city_coords: dict[str, list[float]], vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "CASE ARCHIVE // GEOGRAPHY", 4).upper())
    date_lbl = _esc(_cu_extract_date_label(sc))
    places = _cu_resolve_places(sc, city_coords)
    has_pin = bool(places)
    if has_pin:
        p0 = places[0]
        pin_name = p0["label"]
        pin_xy = p0["xy"]
        pin_bbox = p0["bbox"]
        sub_loc = _esc(f"{pin_name} ARCHIVE \u00b7 {_cu_fmt_latlon(pin_xy[0], pin_xy[1])}")
        if pin_bbox:
            frame_pts = [[pin_bbox[0], pin_bbox[1]], [pin_bbox[2], pin_bbox[3]]]
        else:
            lon, lat = pin_xy
            frame_pts = [[max(-170.0, lon - 24.0), max(-50.0, lat - 14.0)], [min(170.0, lon + 24.0), min(70.0, lat + 14.0)]]
    else:
        pin_name = ""
        pin_xy = [10.0, 22.0]
        sub_loc = _esc(_short_punch(sc.get("headline") or "GLOBAL ARCHIVE RECORD", 5).upper())
        frame_pts = [[-132.0, -36.0], [148.0, 64.0]]

    html_tpl = """<!doctype html><html><head><meta charset="utf-8"><style>
    __BASE_CSS__
    body { background:radial-gradient(circle at 55% 48%, #1d2830 0%, #10161b 55%, #0d0a08 100%); }
    .hdr { position:absolute; top:56px; left:88px; z-index:6; pointer-events:none; }
    .eye { font-size:18px; letter-spacing:0.24em; color:#EAB308; font-weight:700; margin-bottom:8px; }
    .date-big { font-size:96px; line-height:0.94; color:#FFFFFF; text-shadow:0 8px 34px rgba(234,179,8,0.32), 0 12px 32px rgba(0,0,0,0.92); }
    .loc-sub { font-size:21px; color:#D6CEC0; margin-top:12px; letter-spacing:0.14em; }
    .vignette { position:absolute; inset:0; background:radial-gradient(circle at 58% 50%, transparent 46%, rgba(10,7,6,0.82) 100%); pointer-events:none; z-index:4; }
    </style></head><body>
    <div class="hdr" id="hdr">
      <div class="font-mono eye">__KICKER__</div>
      <div class="font-cond date-big">__DATE_LBL__</div>
      <div class="font-mono loc-sub">__SUB_LOC__</div>
    </div>
    <svg id="mapSvg" viewBox="0 0 1920 1080" preserveAspectRatio="xMidYMid meet" width="1920" height="1080">
      <g id="cam"><g id="graticule"></g><g id="countries"></g><g id="indiaOverlay"></g><g id="pinG"></g></g>
    </svg>
    <div class="vignette"></div>
    <script>__D3_ARRAY__</script>
    <script>__D3_GEO__</script>
    <script>__TOPO__</script>
    <script>__JS_RT__
    const SVG_NS = 'http://www.w3.org/2000/svg';
    const _mk = (t, a) => { const e = document.createElementNS(SVG_NS, t); for (const [k,v] of Object.entries(a||{})) e.setAttribute(k, String(v)); return e; };
    const _eIO = window.__easeIO || (x => { x = Math.max(0, Math.min(1, x)); return x < 0.5 ? 4*x*x*x : 1 - Math.pow(-2*x + 2, 3)/2; });
    const _eOut = window.__easeOut || (x => { x = Math.max(0, Math.min(1, x)); return 1 - Math.pow(1 - x, 3); });
    const WORLD = __WORLD__;
    const INDIA = __INDIA__;
    const PIN_LL = __PIN_LL__;
    const HAS_PIN = __HAS_PIN__;
    const PIN_NAME = __PIN_NAME__;
    const FRAME_PTS = { type: 'MultiPoint', coordinates: __FRAME_PTS__ };
    const proj = d3.geoMercator().fitExtent([[180, 175], [1780, 995]], FRAME_PTS);
    const pg = d3.geoPath(proj);

    document.getElementById('graticule').appendChild(_mk('path', {
      d: pg(d3.geoGraticule().step([10, 10])()) || '',
      fill:'none', stroke:'rgba(217,164,65,0.13)', 'stroke-width':1.1
    }));

    const cg = document.getElementById('countries');
    topojson.feature(WORLD, WORLD.objects.countries).features.filter(f => String(f.id) !== '010' && String(f.id) !== '356').forEach(f => {
      const dStr = pg(f);
      if (dStr) cg.appendChild(_mk('path', { d: dStr, fill:'#26211d', stroke:'#6e5e46', 'stroke-width':1.05 }));
    });

    const ig = document.getElementById('indiaOverlay');
    if (INDIA && INDIA.features) INDIA.features.forEach(f => {
      const dStr = pg(f);
      if (dStr) ig.appendChild(_mk('path', { d: dStr, fill:'rgba(180,83,9,0.52)', stroke:'#F59E0B', 'stroke-width':2.2 }));
    });

    const [px, py] = proj(PIN_LL) || [960, 540];
    let pulse = null, pulse2 = null, lblG = null;
    if (HAS_PIN) {
      const pinG = document.getElementById('pinG');
      pinG.appendChild(_mk('line', { x1:px-42, y1:py, x2:px+42, y2:py, stroke:'rgba(234,179,8,0.45)', 'stroke-width':1.5, 'stroke-dasharray':'5 5' }));
      pinG.appendChild(_mk('line', { x1:px, y1:py-42, x2:px, y2:py+42, stroke:'rgba(234,179,8,0.45)', 'stroke-width':1.5, 'stroke-dasharray':'5 5' }));
      pulse = _mk('circle', { cx:px, cy:py, r:16, fill:'none', stroke:'#F59E0B', 'stroke-width':3.5 });
      pulse2 = _mk('circle', { cx:px, cy:py, r:16, fill:'none', stroke:'#EAB308', 'stroke-width':2.0 });
      pinG.appendChild(pulse);
      pinG.appendChild(pulse2);
      pinG.appendChild(_mk('circle', { cx:px, cy:py, r:10, fill:'#EAB308', stroke:'#120F0D', 'stroke-width':2.5 }));
      const flipLeft = px > 1420;
      const rx = flipLeft ? (px - 246) : (px + 20);
      lblG = _mk('g', { opacity: '1' });
      const bw = Math.max(190, Math.min(280, PIN_NAME.length * 14 + 44));
      lblG.appendChild(_mk('rect', { x:rx, y:py-22, width:bw, height:44, rx:4, fill:'rgba(14,10,8,0.92)', stroke:'#EAB308', 'stroke-width':1.8 }));
      const lbl = _mk('text', { x:rx+bw/2, y:py+7, fill:'#FFFFFF', 'font-family':'Consolas,monospace', 'font-size':19, 'font-weight':700, 'text-anchor':'middle' });
      lbl.textContent = PIN_NAME;
      lblG.appendChild(lbl);
      pinG.appendChild(lblG);
    }

    const hdrEl = document.getElementById('hdr');
    window.renderAt = function(t, dur) {
      const D = (Number(dur) > 0) ? Number(dur) : 4.0;
      const T = Math.max(0, Number(t) || 0);
      const p = _eIO(T / D);
      const s = 1.0 + 0.18 * p;
      const tx = (960 - px) * (s - 1) * 0.42, ty = (560 - py) * (s - 1) * 0.42;
      document.getElementById('cam').setAttribute('transform', `translate(${tx.toFixed(1)}, ${ty.toFixed(1)}) scale(${s.toFixed(4)})`);
      const hp = _eOut(T / 0.45);
      hdrEl.style.opacity = hp.toFixed(3);
      hdrEl.style.transform = `translateY(${(14 * (1 - hp)).toFixed(1)}px)`;
      if (pulse && pulse2) {
        const rp = (T * 0.9) % 1.0;
        const rp2 = ((T * 0.9) + 0.5) % 1.0;
        pulse.setAttribute('r', (14 + rp * 54).toFixed(1));
        pulse.setAttribute('opacity', (1 - rp).toFixed(2));
        pulse2.setAttribute('r', (14 + rp2 * 54).toFixed(1));
        pulse2.setAttribute('opacity', (0.85 * (1 - rp2)).toFixed(2));
      }
      if (lblG) lblG.setAttribute('opacity', _eOut((T - 0.15) / 0.45).toFixed(2));
    };
    window.renderAt(0, 4.0);
    </script></body></html>"""

    return (
        html_tpl
        .replace("__BASE_CSS__", _base_css(vw))
        .replace("__KICKER__", kicker)
        .replace("__DATE_LBL__", date_lbl)
        .replace("__SUB_LOC__", sub_loc)
        .replace("__D3_ARRAY__", geo["d3-array.min.js"])
        .replace("__D3_GEO__", geo["d3-geo.min.js"])
        .replace("__TOPO__", geo["topojson-client.min.js"])
        .replace("__JS_RT__", _js_rt())
        .replace("__WORLD__", geo["world-110m.json"])
        .replace("__INDIA__", geo["india_soi.geojson"])
        .replace("__PIN_LL__", json.dumps(pin_xy))
        .replace("__HAS_PIN__", "true" if has_pin else "false")
        .replace("__PIN_NAME__", json.dumps(pin_name))
        .replace("__FRAME_PTS__", json.dumps(frame_pts))
    )


def _html_cu_torn_paper_bottom_clip(sc: dict, photo_uri: str, vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "ARCHIVAL RECORD · DOSSIER", 4).upper())
    narr = str(sc.get("narration") or "Archival records document the event in the primary dispatch log.").strip()[:190]
    hl = _extract_hl(sc, "vanished overnight")
    idx = narr.lower().find(hl.lower())
    if idx >= 0 and len(hl) <= 44:
        quote_html = (
            f"{_esc(narr[:idx])}"
            f'<span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(narr[idx:idx+len(hl)])}</span></span>'
            f"{_esc(narr[idx+len(hl):])}"
        )
    else:
        quote_html = (
            f'{_esc(narr)} — <span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(hl)}</span></span>'
        )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .photo-box {{ position:absolute; inset:0 0 220px 0; overflow:hidden; }}
    .photo-box img {{ width:100%; height:100%; object-fit:cover; filter:contrast(1.12) brightness(0.84) sepia(0.16); transform-origin:center center; }}
    .fade {{ position:absolute; inset:0; background:linear-gradient(180deg, rgba(18,15,13,0.18) 0%, rgba(18,15,13,0.72) 100%); }}
    .clip-wrap {{
      position:absolute; left:0; right:0; bottom:-12px; height:365px; z-index:5;
      filter:drop-shadow(0 -16px 36px rgba(0,0,0,0.68));
    }}
    .paper {{
      position:absolute; inset:0; background:#F4EFE6; color:#1C1917; padding:78px 130px 44px;
      clip-path:polygon(
        0% 18%, 4% 9%, 9% 16%, 14% 7%, 19% 15%, 25% 8%, 31% 17%, 37% 6%, 43% 15%, 49% 8%,
        55% 17%, 61% 7%, 67% 16%, 73% 9%, 79% 17%, 85% 6%, 91% 15%, 96% 8%, 100% 16%,
        100% 100%, 0% 100%
      );
    }}
    .mast {{ font-size:16px; letter-spacing:0.22em; color:#991B1B; font-weight:800; margin-bottom:12px; border-bottom:2px solid #D6CFC2; padding-bottom:8px; display:inline-block; }}
    .quote {{ font-size:32px; line-height:1.42; color:#1C1917; }}
    .hl-wrap {{ position:relative; display:inline-block; white-space:nowrap; padding:1px 6px; }}
    .hl-bg {{ position:absolute; inset:0; background:#FFE033; transform-origin:left center; transform:scaleX(0); z-index:0; }}
    .hl-t {{ position:relative; z-index:1; font-weight:700; }}
    </style></head><body>
    <div class="photo-box"><img id="bg" src="{photo_uri}"/><div class="fade"></div></div>
    <div class="clip-wrap" id="cw">
      <div class="paper">
        <div class="font-mono mast">{kicker}</div>
        <div class="font-serif quote">{quote_html}</div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      document.getElementById('bg').style.transform = `scale(${{(1.02 + 0.08 * window.__easeIO(t/dur)).toFixed(4)}})`;
      const ps = window.__easeOut(t / 0.70);
      document.getElementById('cw').style.transform = `translateY(${{((1-ps)*180).toFixed(1)}}px)`;
      document.getElementById('hl').style.transform = `scaleX(${{window.__easeOut((t - 0.85)/0.95).toFixed(4)}})`;
    }};
    </script></body></html>"""


def _html_cu_parchment_walnut_desk(sc: dict, vw: int, vh: int) -> str:
    cat = _esc(_short_punch(sc.get("kicker") or "PROVENANCE AUDIT // EXHIBIT", 4).upper())
    head = _esc(_short_punch(sc.get("headline") or "CUSTOMS CLEARANCE LEDGER", 5).upper())
    narr = str(sc.get("narration") or "Provenance records cited an export certificate signed three years after the issuing customs desk closed.").strip()[:220]
    hl = _extract_hl(sc, "export certificate")
    idx = narr.lower().find(hl.lower())
    if idx >= 0 and len(hl) <= 42:
        body_html = (
            f"{_esc(narr[:idx])}"
            f'<span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(narr[idx:idx+len(hl)])}</span></span>'
            f"{_esc(narr[idx+len(hl):])}"
        )
    else:
        body_html = f'{_esc(narr)} — <span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(hl)}</span></span>'
    stamp = _esc(_short_punch(sc.get("stamp") or "PRIMARY RECORD VERIFIED", 4).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{
      background:
        repeating-linear-gradient(90deg, rgba(0,0,0,0.22) 0px, rgba(0,0,0,0.22) 2px, transparent 2px, transparent 140px),
        radial-gradient(circle at 50% 45%, #342014 0%, #24160E 56%, #120B07 100%);
    }}
    .desk {{ position:absolute; inset:0; display:flex; align-items:center; justify-content:center; }}
    .parchment {{
      width:1280px; background:#EDE1C8; color:#1F1A14; padding:74px 92px;
      border:1px solid #C8B58E; box-shadow:0 36px 90px rgba(0,0,0,0.78), inset 0 0 80px rgba(139,98,48,0.18);
      transform-origin:center center;
    }}
    .cat {{ font-size:16px; letter-spacing:0.22em; color:#6B5B45; margin-bottom:10px; }}
    .crim {{ font-size:24px; color:#991B1B; font-weight:800; letter-spacing:0.12em; margin-bottom:26px; border-bottom:2px solid #C8B58E; padding-bottom:14px; }}
    .body-t {{ font-size:32px; line-height:1.58; color:#1F1A14; }}
    .hl-wrap {{ position:relative; display:inline-block; white-space:nowrap; padding:1px 6px; }}
    .hl-bg {{ position:absolute; inset:0; background:#FFE033; transform-origin:left center; transform:scaleX(0); z-index:0; }}
    .hl-t {{ position:relative; z-index:1; font-weight:700; }}
    .seal {{ margin-top:34px; font-size:17px; color:#991B1B; font-weight:700; letter-spacing:0.16em; }}
    </style></head><body>
    <div class="desk">
      <div class="parchment" id="doc">
        <div class="font-mono cat">{cat}</div>
        <div class="font-cond crim">{head}</div>
        <div class="font-serif body-t">{body_html}</div>
        <div class="font-mono seal">STATUS: {stamp}</div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const s = 1.0 + 0.06 * window.__easeIO(t / dur);
      document.getElementById('doc').style.transform = `scale(${{s.toFixed(4)}})`;
      document.getElementById('hl').style.transform = `scaleX(${{window.__easeOut((t - 0.70)/0.95).toFixed(4)}})`;
    }};
    </script></body></html>"""


def _html_cu_super8_film_gate_overlay(sc: dict, vw: int, vh: int) -> str:
    tag = _esc(_short_punch(sc.get("kicker") or "REEL 04 // 16MM ARCHIVE GATE", 4).upper())
    motes = "".join(
        f'<div class="mote" id="mt{i}" style="left:{180 + i*260}px; top:{180 + ((i*173)%580)}px;"></div>'
        for i in range(6)
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    html, body {{ background: transparent !important; }}
    .gate {{
      position:absolute; inset:64px; border-radius:42px;
      box-shadow:0 0 0 90px #090807, inset 0 0 85px rgba(9,8,7,0.82);
      border:2px solid rgba(234,179,8,0.18);
    }}
    .warm-grade {{ position:absolute; inset:64px; border-radius:42px; background:radial-gradient(circle at 50% 50%, rgba(234,179,8,0.06) 0%, rgba(18,15,13,0.45) 100%); }}
    .mote {{ position:absolute; width:4px; height:4px; border-radius:50%; background:rgba(255,244,214,0.45); }}
    .tag {{ position:absolute; right:104px; bottom:94px; font-size:17px; letter-spacing:0.20em; color:rgba(245,240,230,0.82); background:rgba(9,8,7,0.65); padding:8px 16px; border-radius:6px; }}
    </style></head><body>
    <div class="warm-grade"></div>
    <div class="gate"></div>
    {motes}
    <div class="font-mono tag">{tag}</div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      for (let i=0; i<6; i++) {{
        const el = document.getElementById('mt' + i);
        el.style.transform = `translate(${{(Math.sin(t*3 + i)*12).toFixed(1)}}px, ${{(Math.cos(t*2.4 + i)*14).toFixed(1)}}px)`;
        el.style.opacity = ((Math.sin(t*4 + i) + 1) * 0.35).toFixed(2);
      }}
    }};
    </script></body></html>"""


def _html_cu_gold_year_ruins_overlay(sc: dict, vw: int, vh: int) -> str:
    yr = _esc(_first_year_or_date(sc, "2008"))
    sub = _esc(_short_punch(sc.get("headline") or "THE VANISHED VAULT", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    html, body {{ background: transparent !important; }}
    .beam {{
      position:absolute; inset:-120px;
      background:linear-gradient(125deg, transparent 30%, rgba(234,179,8,0.16) 48%, transparent 64%);
      pointer-events:none;
    }}
    .vignette {{ position:absolute; inset:0; background:linear-gradient(180deg, rgba(18,15,13,0.18) 0%, rgba(18,15,13,0.88) 100%); }}
    .lock {{ position:absolute; left:0; right:0; bottom:84px; text-align:center; padding:0 80px; }}
    .yr {{
      font-size:158px; line-height:0.86;
      background:linear-gradient(180deg, #FDE047 0%, #EAB308 55%, #A16207 100%);
      -webkit-background-clip:text; -webkit-text-fill-color:transparent;
      filter:drop-shadow(0 16px 38px rgba(0,0,0,0.92));
    }}
    .sub {{ font-size:56px; color:#FFFFFF; letter-spacing:0.12em; margin-top:10px; text-shadow:0 10px 28px rgba(0,0,0,0.92); }}
    </style></head><body>
    <div class="beam" id="bm"></div>
    <div class="vignette"></div>
    <div class="lock" id="lk">
      <div class="font-cond yr">{yr}</div>
      <div class="font-cond sub">{sub}</div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / 0.75);
      document.getElementById('lk').style.opacity = String(p);
      document.getElementById('lk').style.transform = `translateY(${{((1-p)*24).toFixed(1)}}px)`;
      document.getElementById('bm').style.transform = `translateX(${{((t/dur)*60).toFixed(1)}}px)`;
    }};
    </script></body></html>"""


def _html_cu_crt_vhs_broadcast(sc: dict, photo_uri: str, vw: int, vh: int) -> str:
    chyron = _esc(str(sc.get("headline") or "CUSTOMS SEIZE STOLEN ANTIQUITIES CACHE").upper()[:54])
    kicker = _esc(_short_punch(sc.get("kicker") or "SPECIAL REPORT", 3).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{ background:#090808; display:flex; align-items:center; justify-content:center; }}
    .bezel {{
      width:1760px; height:960px; border-radius:46px; padding:26px;
      background:linear-gradient(145deg, #27272A, #121214);
      box-shadow:0 40px 100px rgba(0,0,0,0.9), inset 0 0 24px rgba(255,255,255,0.08);
    }}
    .crt {{
      position:relative; width:100%; height:100%; border-radius:32px; overflow:hidden; background:#0F1115;
      box-shadow:inset 0 0 90px rgba(0,0,0,0.85);
    }}
    .crt img {{ width:100%; height:100%; object-fit:cover; filter:contrast(1.18) saturate(0.86) brightness(0.76); }}
    .scanlines {{
      position:absolute; inset:0; pointer-events:none;
      background:repeating-linear-gradient(0deg, rgba(0,0,0,0.28) 0px, rgba(0,0,0,0.28) 2px, transparent 2px, transparent 5px);
    }}
    .hud-tl {{ position:absolute; top:42px; left:52px; font-size:32px; font-weight:800; color:#F8FAFC; text-shadow:2px 0 #EF4444, -2px 0 #3B82F6; }}
    .hud-bl {{ position:absolute; bottom:126px; left:52px; font-size:28px; font-weight:800; color:#F8FAFC; text-shadow:2px 0 #EF4444, -2px 0 #3B82F6; }}
    .chyron {{
      position:absolute; left:0; right:0; bottom:0; height:98px;
      background:linear-gradient(90deg, #991B1B 0%, #7F1D1D 28%, #18181B 28%, #18181B 100%);
      display:flex; align-items:center; padding:0 48px; gap:38px; border-top:3px solid #EAB308;
    }}
    .brk {{ font-size:28px; color:#FFFFFF; letter-spacing:0.12em; width:390px; }}
    .ctext {{ font-size:32px; color:#F8FAFC; letter-spacing:0.06em; }}
    </style></head><body>
    <div class="bezel">
      <div class="crt">
        <img id="tvimg" src="{photo_uri}"/>
        <div class="scanlines"></div>
        <div class="font-mono hud-tl">PLAY &#9655;</div>
        <div class="font-mono hud-bl">SP &nbsp; <span id="tc">00:03:44</span></div>
        <div class="chyron">
          <span class="font-cond brk">{kicker}</span>
          <span class="font-cond ctext">{chyron}</span>
        </div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      document.getElementById('tvimg').style.transform = `scale(${{(1.02 + 0.04 * window.__easeIO(t/dur)).toFixed(4)}})`;
      const secs = 44 + Math.floor(t);
      document.getElementById('tc').textContent = '00:03:' + String(secs).padStart(2, '0');
    }};
    </script></body></html>"""


def _html_cu_torn_polaroid_board(sc: dict, board_photos: list[dict[str, str]], vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "FIELD EXHIBITS // CHAIN OF CUSTODY", 5).upper())
    title = _esc(_short_punch(sc.get("headline") or "THREE SITES. ONE MISSING TRAIL.", 6).upper())
    layout = [
        (165, 220, -6.0, "FIG 01 · ARCHIVE"),
        (720, 170, 3.2, "FIG 02 · EVIDENCE"),
        (1275, 240, -2.8, "FIG 03 · ARCHIVE"),
    ]
    cards_html = ""
    for i, (lx, ly, rot, cap) in enumerate(layout):
        uri = board_photos[i]["uri"] if i < len(board_photos) else ""
        lbl = _esc((board_photos[i].get("label") or cap)[:22]) if i < len(board_photos) else cap
        cards_html += f"""
        <div class="pol" id="p{i}" style="left:{lx}px; top:{ly}px;">
          <div class="pin"></div>
          <div class="frame"><img src="{uri}"/></div>
          <div class="font-mono cap">{lbl}</div>
        </div>
        """
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{ background:radial-gradient(circle at 50% 45%, #231D19 0%, #120F0D 84%); }}
    .hdr {{ position:absolute; top:48px; left:96px; z-index:8; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#EAB308; font-weight:700; margin-bottom:6px; }}
    h1 {{ font-size:50px; color:#F5F0E6; }}
    .pol {{
      position:absolute; width:470px; background:#F4EFE6; padding:20px 20px 30px;
      box-shadow:0 32px 72px rgba(0,0,0,0.75);
      clip-path:polygon(0% 1%, 14% 0%, 28% 1.5%, 45% 0%, 63% 1.2%, 82% 0%, 100% 1.4%, 99% 35%, 100% 70%, 99% 100%, 72% 99%, 44% 100%, 18% 99%, 0% 100%, 1% 52%);
      opacity:0;
    }}
    .pin {{ position:absolute; left:50%; top:-10px; width:22px; height:22px; margin-left:-11px; border-radius:50%; background:radial-gradient(circle at 35% 35%, #FCA5A5, #991B1B); box-shadow:0 4px 10px rgba(0,0,0,0.65); }}
    .frame {{ width:430px; height:490px; overflow:hidden; background:#1C1917; }}
    .frame img {{ width:100%; height:100%; object-fit:cover; filter:contrast(1.12) sepia(0.18); }}
    .cap {{ color:#292524; font-size:18px; font-weight:800; margin-top:16px; letter-spacing:0.08em; text-align:center; }}
    </style></head><body>
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{title}</h1></div>
    {cards_html}
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      [0,1,2].forEach(i => {{
        const p = window.__easeOut((t - i*0.28)/0.65);
        const el = document.getElementById('p' + i);
        const rot = [-6.0, 3.2, -2.8][i];
        el.style.opacity = String(p);
        el.style.transform = `translateY(${{((1-p)*45).toFixed(1)}}px) rotate(${{rot}}deg) scale(${{(0.95 + 0.05*p).toFixed(4)}})`;
      }});
    }};
    </script></body></html>"""


def _html_cu_portrait_dossier_split(sc: dict, portrait_uri: str, bg_uri: str, subj_name: str, vw: int, vh: int) -> str:
    """POLISHED V3: Uses single-line inline-block .hl-wrap + real Wikipedia portrait so highlight always renders crisply."""
    eye = _esc(_short_punch(sc.get("kicker") or "ARCHIVAL SUBJECT · PROVENANCE RECORD", 5).upper())
    d_title = _esc(_short_punch(sc.get("headline") or "CROSS-REFERENCING EVERY CATALOG", 6).upper())
    narr = str(sc.get("narration") or "Matching temple archive negatives against international museum catalogs identified stolen Chola bronzes across four continents.").strip()[:190]
    hl = _extract_hl(sc, "stolen Chola bronzes")
    idx = narr.lower().find(hl.lower())
    if idx >= 0 and len(hl) <= 34:
        copy_html = (
            f"{_esc(narr[:idx])}"
            f'<span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(narr[idx:idx+len(hl)])}</span></span>'
            f"{_esc(narr[idx+len(hl):])}"
        )
    else:
        copy_html = f'{_esc(narr[:130])} — <span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(hl[:28])}</span></span>'

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .bg {{ position:absolute; inset:-40px; width:2000px; height:1160px; object-fit:cover; filter:brightness(0.28) sepia(0.25); }}
    .stage {{ position:absolute; inset:0; display:grid; grid-template-columns:0.95fr 1.15fr; align-items:center; padding:84px 110px; gap:64px; }}
    .pframe {{
      width:100%; height:840px; border-radius:10px; overflow:hidden; position:relative;
      border:2px solid rgba(234,179,8,0.45); box-shadow:0 40px 90px rgba(0,0,0,0.85);
    }}
    .pframe img {{ width:100%; height:100%; object-fit:cover; filter:grayscale(85%) contrast(1.22) sepia(0.18); }}
    .name-bar {{ position:absolute; left:0; right:0; bottom:0; padding:28px 34px; background:linear-gradient(180deg, transparent, rgba(12,9,8,0.92) 60%); }}
    .dossier {{
      background:#EDE1C8; color:#1F1A14; padding:64px 70px;
      box-shadow:0 36px 84px rgba(0,0,0,0.75);
      clip-path:polygon(0% 2%, 8% 0%, 17% 2.2%, 27% 0.4%, 38% 2%, 51% 0%, 64% 2.1%, 77% 0.3%, 90% 2.2%, 100% 0%, 99% 98%, 84% 100%, 66% 98.2%, 45% 100%, 24% 98%, 0% 100%);
    }}
    .d-eye {{ font-size:17px; letter-spacing:0.20em; color:#991B1B; font-weight:800; margin-bottom:12px; }}
    .d-title {{ font-size:54px; color:#1C1917; line-height:0.96; margin-bottom:24px; }}
    .d-copy {{ font-size:30px; line-height:1.52; color:#292524; }}
    .hl-wrap {{ position:relative; display:inline-block; white-space:nowrap; padding:1px 6px; }}
    .hl-bg {{ position:absolute; inset:0; background:#FFE033; transform-origin:left center; transform:scaleX(0); z-index:0; }}
    .hl-t {{ position:relative; z-index:1; font-weight:700; }}
    </style></head><body>
    <img class="bg" src="{bg_uri}"/>
    <div class="stage">
      <div class="pframe" id="pf">
        <img src="{portrait_uri}"/>
        <div class="name-bar">
          <div class="font-mono" style="font-size:16px;color:#EAB308;letter-spacing:0.18em;">ARCHIVE SUBJECT // DOSSIER</div>
          <div class="font-cond" style="font-size:48px;color:#FFFFFF;">{_esc(subj_name.upper())}</div>
        </div>
      </div>
      <div class="dossier" id="dos">
        <div class="font-mono d-eye">{eye}</div>
        <div class="font-cond d-title">{d_title}</div>
        <div class="font-serif d-copy">{copy_html}</div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / 0.65);
      document.getElementById('pf').style.opacity = String(p);
      document.getElementById('dos').style.transform = `translateX(${{((1-p)*36).toFixed(1)}}px)`;
      document.getElementById('hl').style.transform = `scaleX(${{window.__easeOut((t - 0.70)/0.95).toFixed(4)}})`;
    }};
    </script></body></html>"""


def _html_cu_3d_tilted_press_spotlight(sc: dict, vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "FEDERAL COURT ARCHIVE", 4).upper())
    yr = _esc(_first_year_or_date(sc, "14 OCTOBER 2016"))
    head = _esc(_short_punch(sc.get("headline") or "RECORD ANTIQUITIES FORFEITURE CONFIRMED", 6).upper())
    narr = str(sc.get("narration") or "Investigators raided bonded warehouses after customs invoices failed forensic metallurgical testing, seizing over $100M in looted art.").strip()[:210]
    hl = _extract_hl(sc, "over $100M in looted art")
    idx = narr.lower().find(hl.lower())
    if idx >= 0 and len(hl) <= 38:
        col2 = (
            f"{_esc(narr[:idx])}"
            f'<span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(narr[idx:idx+len(hl)])}</span></span>'
            f"{_esc(narr[idx+len(hl):])}"
        )
    else:
        col2 = f'Court filings confirmed <span class="hl-wrap"><span class="hl-bg" id="hl"></span><span class="hl-t">{_esc(hl[:34])}</span></span> pending repatriation.'
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{ background:#0B0908; perspective:1400px; display:flex; align-items:center; justify-content:center; }}
    .plate {{
      width:1280px; background:#EAE4D6; color:#181512; padding:64px 76px;
      border:1px solid #B8AD98; box-shadow:0 48px 120px rgba(0,0,0,0.9);
      transform-origin:center center;
    }}
    .mast {{ display:flex; justify-content:space-between; border-top:4px solid #181512; border-bottom:2px solid #181512; padding:12px 0; font-size:18px; letter-spacing:0.18em; margin-bottom:26px; }}
    .headline {{ font-size:64px; line-height:0.96; color:#181512; margin-bottom:26px; }}
    .cols {{ display:grid; grid-template-columns:1fr 1.3fr; gap:36px; font-size:24px; line-height:1.58; color:#292524; }}
    .hl-wrap {{ position:relative; display:inline-block; white-space:nowrap; padding:1px 6px; }}
    .hl-bg {{ position:absolute; inset:0; background:#FFE033; transform-origin:left center; transform:scaleX(0); z-index:0; }}
    .hl-t {{ position:relative; z-index:1; font-weight:700; }}
    .spotlight {{
      position:absolute; inset:0; pointer-events:none;
      background:radial-gradient(circle at 52% 48%, transparent 32%, rgba(9,7,6,0.88) 78%);
    }}
    </style></head><body>
    <div class="plate" id="pl">
      <div class="font-mono mast"><span>{kicker}</span><span>{yr}</span></div>
      <div class="font-cond headline">{head}</div>
      <div class="font-serif cols">
        <div>{_esc(narr[:115])}</div>
        <div>{col2}</div>
      </div>
    </div>
    <div class="spotlight"></div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeIO(t / dur);
      const sc = 1.0 + 0.09 * p;
      document.getElementById('pl').style.transform = `rotateZ(-4deg) rotateX(8deg) scale(${{sc.toFixed(4)}}) translateY(${{(-p*16).toFixed(1)}}px)`;
      document.getElementById('hl').style.transform = `scaleX(${{window.__easeOut((t - 0.70)/0.95).toFixed(4)}})`;
    }};
    </script></body></html>"""


def _html_cu_multi_nation_smuggle_map(sc: dict, geo: dict[str, str], city_coords: dict[str, list[float]], vw: int, vh: int) -> str:
    """Dynamic upright Web Mercator route map with official India SOI boundary (zero hardcoded topic routes)."""
    kicker = _esc(_short_punch(sc.get("kicker") or "GEOGRAPHIC TRACE // ARCHIVE", 5).upper())
    places = _cu_resolve_places(sc, city_coords)[:4]
    raw_head = str(sc.get("headline") or "").strip()
    if raw_head:
        head = _esc(_short_punch(raw_head, 5).upper())
    elif places:
        head = _esc(" \u00b7 ".join(p["label"] for p in places[:3]))
    else:
        head = "GLOBAL ARCHIVE TRACE"

    if len(places) >= 2:
        lons = [p["xy"][0] for p in places]
        lats = [p["xy"][1] for p in places]
        pl = max(9.0, (max(lons) - min(lons)) * 0.28)
        pa = max(6.0, (max(lats) - min(lats)) * 0.30)
        frame_pts = [[max(-170.0, min(lons) - pl), max(-50.0, min(lats) - pa)], [min(170.0, max(lons) + pl), min(70.0, max(lats) + pa)]]
    elif len(places) == 1:
        b = places[0]["bbox"]
        if b:
            frame_pts = [[b[0], b[1]], [b[2], b[3]]]
        else:
            lon, lat = places[0]["xy"]
            frame_pts = [[max(-170.0, lon - 24.0), max(-50.0, lat - 14.0)], [min(170.0, lon + 24.0), min(70.0, lat + 14.0)]]
    else:
        frame_pts = [[-132.0, -36.0], [148.0, 64.0]]

    hubs_payload = [{"name": p["label"], "ll": p["xy"]} for p in places]

    html_tpl = """<!doctype html><html><head><meta charset="utf-8"><style>
    __BASE_CSS__
    body { background:radial-gradient(circle at 55% 48%, #1d2830 0%, #10161b 55%, #0d0a08 100%); }
    .hdr { position:absolute; top:48px; left:88px; z-index:6; }
    .eye { font-size:17px; letter-spacing:0.22em; color:#EAB308; font-weight:700; margin-bottom:6px; }
    h1 { font-size:52px; color:#FFFFFF; }
    </style></head><body>
    <div class="hdr"><div class="font-mono eye">__KICKER__</div><h1 class="font-cond">__HEAD__</h1></div>
    <svg id="mapSvg" viewBox="0 0 1920 1080" preserveAspectRatio="xMidYMid meet" width="1920" height="1080">
      <g id="cam"><g id="graticule"></g><g id="countries"></g><g id="indiaOverlay"></g><g id="routes"></g><g id="tags"></g></g>
    </svg>
    <script>__D3_ARRAY__</script>
    <script>__D3_GEO__</script>
    <script>__TOPO__</script>
    <script>__JS_RT__
    const SVG_NS = 'http://www.w3.org/2000/svg';
    const _mk = (t, a) => { const e = document.createElementNS(SVG_NS, t); for (const [k,v] of Object.entries(a||{})) e.setAttribute(k, String(v)); return e; };
    const _eIO = window.__easeIO || (x => { x = Math.max(0, Math.min(1, x)); return x < 0.5 ? 4*x*x*x : 1 - Math.pow(-2*x + 2, 3)/2; });
    const _eOut = window.__easeOut || (x => { x = Math.max(0, Math.min(1, x)); return 1 - Math.pow(1 - x, 3); });
    const WORLD = __WORLD__;
    const INDIA = __INDIA__;
    const HUBS = __HUBS__;
    const FRAME_PTS = { type: 'MultiPoint', coordinates: __FRAME_PTS__ };
    const proj = d3.geoMercator().fitExtent([[180, 155], [1760, 985]], FRAME_PTS);
    const pg = d3.geoPath(proj);

    document.getElementById('graticule').appendChild(_mk('path', { d: pg(d3.geoGraticule().step([10, 10])()) || '', fill:'none', stroke:'rgba(245,158,11,0.12)', 'stroke-width':1 }));

    const cg = document.getElementById('countries');
    topojson.feature(WORLD, WORLD.objects.countries).features.filter(f => String(f.id) !== '010' && String(f.id) !== '356').forEach(f => {
      const dStr = pg(f);
      if (dStr) cg.appendChild(_mk('path', { d: dStr, fill:'#26211d', stroke:'#6e5e46', 'stroke-width':1.05 }));
    });

    const ig = document.getElementById('indiaOverlay');
    if (INDIA && INDIA.features) INDIA.features.forEach(f => {
      const dStr = pg(f);
      if (dStr) ig.appendChild(_mk('path', { d: dStr, fill:'rgba(180,83,9,0.52)', stroke:'#F59E0B', 'stroke-width':2.2 }));
    });

    const palette = ['#EAB308', '#CF3838', '#D97706', '#9BB3BC'];
    const tagsG = document.getElementById('tags');
    const pts = HUBS.map(h => ({ name: h.name, xy: proj(h.ll) || [960, 540] }));
    pts.forEach((h, idx) => {
      const [hx, hy] = h.xy;
      const col = palette[idx % palette.length];
      const w = Math.max(128, Math.min(240, h.name.length * 13 + 34));
      tagsG.appendChild(_mk('circle', { cx:hx, cy:hy, r:7, fill:col, stroke:'#120F0D', 'stroke-width':2 }));
      tagsG.appendChild(_mk('rect', { x:hx-w/2, y:hy-48, width:w, height:32, rx:4, fill:'rgba(14,10,8,0.92)', stroke:col, 'stroke-width':1.8 }));
      const tx = _mk('text', { x:hx, y:hy-26, fill:'#F5F0E6', 'font-family':'Consolas,monospace', 'font-size':17, 'font-weight':700, 'text-anchor':'middle' });
      tx.textContent = h.name;
      tagsG.appendChild(tx);
    });

    const rg = document.getElementById('routes'), arcs = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const [x1, y1] = pts[i].xy, [x2, y2] = pts[i+1].xy;
      const mx = (x1+x2)/2, my = Math.min(y1, y2) - Math.hypot(x2-x1, y2-y1)*0.24;
      const pEl = _mk('path', { d:`M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`, fill:'none', stroke:'#DC2626', 'stroke-width':4.2, 'stroke-dasharray':'12 8' });
      rg.appendChild(pEl);
      arcs.push(pEl);
    }

    window.renderAt = function(t, dur) {
      const D = (Number(dur) > 0) ? Number(dur) : 4.0;
      const T = Math.max(0, Number(t) || 0);
      const s = 1.0 + 0.14 * _eIO(T / D);
      document.getElementById('cam').setAttribute('transform', `translate(${((960-980)*(s-1)).toFixed(1)}, 0) scale(${s.toFixed(4)})`);
      arcs.forEach((a, i) => {
        const p = _eOut((T - i*0.45)/0.75);
        a.style.opacity = String(p);
        a.setAttribute('stroke-dashoffset', String(-T * 52));
      });
    };
    window.renderAt(0, 4.0);
    </script></body></html>"""

    return (
        html_tpl
        .replace("__BASE_CSS__", _base_css(vw))
        .replace("__KICKER__", kicker)
        .replace("__HEAD__", head)
        .replace("__D3_ARRAY__", geo["d3-array.min.js"])
        .replace("__D3_GEO__", geo["d3-geo.min.js"])
        .replace("__TOPO__", geo["topojson-client.min.js"])
        .replace("__JS_RT__", _js_rt())
        .replace("__WORLD__", geo["world-110m.json"])
        .replace("__INDIA__", geo["india_soi.geojson"])
        .replace("__HUBS__", json.dumps(hubs_payload))
        .replace("__FRAME_PTS__", json.dumps(frame_pts))
    )


def _html_cu_mixed_media_smoke_collage(sc: dict, portrait_uri: str, vw: int, vh: int) -> str:
    tag = _esc(_short_punch(sc.get("kicker") or "DOSSIER COLLAGE // SHADOW NETWORK", 4).upper())
    big = _esc(_short_punch(sc.get("headline") or "THE SILENT TRAFFICKER", 4).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{
      background-color:#EAE4D7;
      background-image:radial-gradient(rgba(31,26,20,0.06) 1px, transparent 0);
      background-size:24px 24px;
      color:#181512;
    }}
    .blk-red {{ position:absolute; left:180px; top:120px; width:640px; height:840px; background:#B91C1C; }}
    .blk-ochre {{ position:absolute; right:160px; bottom:110px; width:760px; height:360px; background:#C27832; opacity:0.90; }}
    .cutout {{
      position:absolute; left:420px; top:150px; width:680px; height:780px; overflow:hidden;
      box-shadow:0 36px 80px rgba(0,0,0,0.45);
      clip-path:polygon(3% 0%, 96% 2%, 100% 97%, 2% 100%, 0% 42%);
    }}
    .cutout img {{ width:100%; height:100%; object-fit:cover; filter:grayscale(100%) contrast(1.32) sepia(0.24); }}
    .smoke {{
      position:absolute; inset:-60px; pointer-events:none;
      background:
        radial-gradient(circle at 30% 40%, rgba(255,255,255,0.42) 0%, transparent 45%),
        radial-gradient(circle at 72% 58%, rgba(244,239,230,0.48) 0%, transparent 48%);
    }}
    .copy {{ position:absolute; right:180px; top:220px; width:640px; z-index:5; }}
    .tag {{ background:#181512; color:#F5F0E6; padding:10px 22px; display:inline-block; font-size:20px; letter-spacing:0.18em; margin-bottom:20px; }}
    .big {{ font-size:90px; line-height:0.92; color:#181512; }}
    </style></head><body>
    <div class="blk-red" id="br"></div>
    <div class="blk-ochre" id="bo"></div>
    <div class="cutout" id="ct"><img src="{portrait_uri}"/></div>
    <div class="copy">
      <div class="font-mono tag">{tag}</div>
      <div class="font-cond big">{big}</div>
    </div>
    <div class="smoke" id="smk"></div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / 0.75);
      document.getElementById('br').style.transform = `translateY(${{((1-p)*40).toFixed(1)}}px)`;
      document.getElementById('bo').style.transform = `translateX(${{((1-p)*45).toFixed(1)}}px)`;
      document.getElementById('ct').style.transform = `scale(${{(0.96 + 0.04*p).toFixed(4)}})`;
      document.getElementById('smk').style.transform = `translateX(${{(t * 28).toFixed(1)}}px)`;
    }};
    </script></body></html>"""


def _html_cu_mystery_verdict_overlay(sc: dict, vw: int, vh: int) -> str:
    eye = _esc(_short_punch(sc.get("kicker") or "archival_demo ARCHIVE // CASE OPEN", 4).upper())
    l1 = _esc(_short_punch(sc.get("headline") or "2,500 ARTIFACTS RECOVERED", 6).upper())
    l2 = _esc(_short_punch(sc.get("stamp") or "HUNDREDS STILL MISSING", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    html, body {{ background: transparent !important; }}
    .scrim {{ position:absolute; inset:0; background:radial-gradient(circle at 50% 50%, rgba(18,15,13,0.68) 0%, rgba(18,15,13,0.95) 85%); }}
    .stack {{ position:absolute; inset:0; display:flex; flex-direction:column; align-items:center; justify-content:center; text-align:center; padding:0 110px; gap:20px; }}
    .eye {{ font-size:20px; letter-spacing:0.26em; color:#EAB308; font-weight:700; }}
    .l1 {{ font-size:102px; line-height:0.96; color:#FFFFFF; text-shadow:0 16px 46px rgba(0,0,0,0.88); }}
    .l2 {{ font-size:74px; line-height:1.05; color:#EAB308; text-shadow:0 12px 36px rgba(0,0,0,0.88); }}
    </style></head><body>
    <div class="scrim"></div>
    <div class="stack" id="stk">
      <div class="font-mono eye">{eye}</div>
      <div class="font-cond l1">{l1}</div>
      <div class="font-cond l2">{l2}</div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / 0.70);
      document.getElementById('stk').style.opacity = String(p);
      document.getElementById('stk').style.transform = `scale(${{(1.04 - 0.04*p).toFixed(4)}})`;
    }};
    </script></body></html>"""


def pick_cu_v3_template(
    sc: dict,
    txt_part: str,
    cut_idx: int,
    recent_tmpls: list[str],
    recent_fams: list[str],
    recent_worlds: list[str],
) -> str:
    """
    12-15 Minute Anti-Repetition Director for `archival_demo`:
    - Balances ~55-60% World A (dark relief maps, Super-8 film gates, CRT broadcasts & gold plates)
      and ~40-45% World B (torn newspaper clippings, parchment dossiers, polaroid boards & mixed-media collages)
    - Enforces: >=6 scene cooldown per template, 0 consecutive repeats, 0 back-to-back dense document/map templates
    """
    low = txt_part.lower()
    last_tmpl = recent_tmpls[-1] if recent_tmpls else ""
    last_fam = recent_fams[-1] if recent_fams else ""
    recent_6 = set(recent_tmpls[-6:])

    world_b_total = sum(1 for w in recent_worlds if w == "world_b")
    # Alternate naturally toward ~58% World A / ~42% World B
    need_world_b = (last_fam == "chart") or (cut_idx > 0 and (world_b_total / float(max(1, cut_idx))) < 0.42)

    if need_world_b:
        wb_cands: list[str] = []
        if any(w in low for w in ("portrait", "scholar", "investigator", "professor", "curator", "historian", "detective")):
            wb_cands.append("cu_portrait_dossier_split")
        if any(w in low for w in ("newspaper", "headline", "federal", "court", "customs", "forfeiture", "raid")):
            wb_cands.append("cu_3d_tilted_press_spotlight")
        if any(w in low for w in ("ledger", "certificate", "forged", "museum", "archive", "record", "audit")):
            wb_cands.append("cu_parchment_walnut_desk")
        if any(w in low for w in ("three", "sites", "trail", "exhibit", "photo", "polaroid")):
            wb_cands.append("cu_torn_polaroid_board")
        if any(w in low for w in ("smuggler", "network", "dealer", "shadow", "trafficker", "sculpture")):
            wb_cands.append("cu_mixed_media_smoke_collage")
        wb_pool = list(CU_WORLD_B_PAPER)
        shift_b = (cut_idx * 2) % len(wb_pool)
        wb_cands.extend(wb_pool[shift_b:] + wb_pool[:shift_b])
        for b in wb_cands:
            if b not in recent_6 and b != last_tmpl and not (last_fam == "chart" and cu_template_family(b) == "chart"):
                return b

    # World A: Dark Archival Cinema & Relief Maps
    wa_cands: list[str] = []
    if any(w in low for w in ("corridor", "border", "thailand", "cambodia", "continent", "smuggled", "route", "shipped")):
        wa_cands.append("cu_multi_nation_smuggle_map")
    if any(w in low for w in ("village", "town", "temple", "date", "june", "province", "location", "india", "mumbai")):
        wa_cands.append("cu_dark_relief_date_map")
    if any(w in low for w in ("broadcast", "news", "report", "television", "seized", "police")):
        wa_cands.append("cu_crt_vhs_broadcast")
    if any(w in low for w in ("reel", "footage", "museum", "197", "198", "archive film")):
        wa_cands.append("cu_super8_film_gate")
    if any(w in low for w in ("year", "200", "199", "vault", "ruin", "century", "chola")):
        wa_cands.append("cu_gold_year_ruins_plate")

    wa_pool = [t for t in CU_WORLD_A_CINEMA if t != "cu_mystery_verdict_freeze"]
    shift_a = (cut_idx * 3) % len(wa_pool)
    wa_cands.extend(wa_pool[shift_a:] + wa_pool[:shift_a])

    for a in wa_cands:
        if a not in recent_6 and a != last_tmpl and not (last_fam == "chart" and cu_template_family(a) == "chart"):
            return a
    for fb in ("archival_photo_zoom", "cinematic_broll", "cu_torn_paper_bottom_clip", "cu_torn_polaroid_board", "cu_gold_year_ruins_plate"):
        if fb not in recent_6 and fb != last_tmpl:
            return fb
    return "archival_photo_zoom" if last_tmpl != "archival_photo_zoom" else "cinematic_broll"


def expand_cu_v3_subbeats(scenes: list[dict], beat_durs: list[float], split_clauses_fn, derive_headline_fn, fit_fn, fps: int = 24) -> tuple[list[dict], list[float]]:
    motions = ("push_in", "drift_right", "pull_out", "drift_left")
    out_scenes: list[dict] = []
    out_durs: list[float] = []
    recent_tmpls: list[str] = []
    recent_fams: list[str] = []
    recent_worlds: list[str] = []
    total_raw = len(scenes)
    cut_counter = 0

    for i, (sc, bd) in enumerate(zip(scenes, beat_durs)):
        full_narr = str(sc.get("narration") or "").strip()
        n_sub = max(1, math.ceil(float(bd) / 4.2))
        parts = split_clauses_fn(full_narr, n_sub)

        total_frames = max(len(parts) * 48, int(round(bd * fps)))
        w_counts = [max(4, len(p.split())) for p in parts]
        w_sum = float(sum(w_counts))
        sub_frames = [max(48, int(round(total_frames * (w / w_sum)))) for w in w_counts]
        sub_frames[-1] = max(48, sub_frames[-1] + (total_frames - sum(sub_frames)))

        for k, (txt_part, f_cnt) in enumerate(zip(parts, sub_frames)):
            sub_sc = dict(sc)
            sub_sc["_full_narration"] = full_narr
            sub_sc["narration"] = txt_part
            sub_sc["subtitle"] = txt_part
            if k > 0:
                sub_sc["headline"] = derive_headline_fn(txt_part, sc.get("headline") or "")
                sub_sc["subtext"] = fit_fn(txt_part, 175)
            else:
                sub_sc["subtext"] = sc.get("subtext") or fit_fn(txt_part, 175)

            if i == 0 and k == 0:
                pick = "cu_dark_relief_date_map"
            elif i == total_raw - 1 and k == len(parts) - 1 and "cu_mystery_verdict_freeze" not in recent_tmpls[-6:]:
                pick = "cu_mystery_verdict_freeze"
            else:
                pick = pick_cu_v3_template(sub_sc, txt_part, cut_counter, recent_tmpls, recent_fams, recent_worlds)

            sub_sc["id"] = f"{i+1:02d}_{k+1}_{pick}"
            sub_sc["template"] = pick
            sub_sc["visual_type"] = pick
            sub_sc["world"] = cu_template_world(pick)
            sub_sc["motion"] = motions[cut_counter % len(motions)]
            sub_sc["xfade"] = "fadeblack" if (k == 0 and i in (total_raw // 3, (2 * total_raw) // 3)) else ("dissolve" if (cut_counter % 3 != 0) else "fade")

            recent_tmpls.append(pick)
            recent_fams.append(cu_template_family(pick))
            recent_worlds.append(sub_sc["world"])
            out_scenes.append(sub_sc)
            out_durs.append(round(f_cnt / float(fps), 6))
            cut_counter += 1

    return out_scenes, out_durs


def render_cu_v3_clip(
    ctx,
    sc: dict,
    beat_dur: float,
    clip_out: Path,
    cache_dir: Path,
    ep_dir: Path,
    used_urls: set[str],
    used_hashes: set[str],
    geo: dict[str, str],
    city_coords: dict[str, list[float]],
    fps: int = 24,
    vw: int = 1920,
    vh: int = 1080,
) -> None:
    tmpl = str(sc.get("template") or "")
    overlay_video: Path | None = None
    overlay_photo: Path | None = None
    p_queries = _pick_cu_photo_queries(sc)

    if tmpl == "cu_dark_relief_date_map":
        html_doc = _html_cu_dark_relief_date_map(sc, geo, city_coords, vw, vh)
    elif tmpl == "cu_multi_nation_smuggle_map":
        html_doc = _html_cu_multi_nation_smuggle_map(sc, geo, city_coords, vw, vh)
    elif tmpl == "cu_torn_paper_bottom_clip":
        uri = media_fetcher.fetch_documentary_image(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.90, saturation=0.88,
        )
        html_doc = _html_cu_torn_paper_bottom_clip(sc, uri, vw, vh)
    elif tmpl == "cu_parchment_walnut_desk":
        html_doc = _html_cu_parchment_walnut_desk(sc, vw, vh)
    elif tmpl == "cu_super8_film_gate":
        vid_p = cache_dir / f"cu_vid_{clip_out.stem}.mp4"
        v_qs = [str(q) for q in (sc.get("video_queries") or []) if str(q).strip()] + [
            "museum art", "museum sculpture", "ancient temple india", "AWE B-roll"
        ]
        v_ok, _ = media_fetcher.fetch_trimmed_video_clip(
            v_qs, vid_p, cache_dir=cache_dir, ep_dir=ep_dir, duration=beat_dur, target_size=(vw, vh), aspect_mode="16:9", used_urls=used_urls, fps=fps
        )
        if v_ok:
            overlay_video = Path(v_ok)
        else:
            _, jpg_p = media_fetcher.fetch_documentary_image(
                p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
                used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.90, saturation=0.82, return_path=True,
            )
            if jpg_p:
                overlay_photo = Path(jpg_p)
        html_doc = _html_cu_super8_film_gate_overlay(sc, vw, vh)
    elif tmpl == "cu_gold_year_ruins_plate":
        _, jpg_p = media_fetcher.fetch_documentary_image(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.78, saturation=0.86, return_path=True,
        )
        if jpg_p:
            overlay_photo = Path(jpg_p)
        html_doc = _html_cu_gold_year_ruins_overlay(sc, vw, vh)
    elif tmpl == "cu_crt_vhs_broadcast":
        crt_qs = ["Metropolitan Museum of Art", "British Museum Reading Room"] + p_queries
        uri = media_fetcher.fetch_documentary_image(
            crt_qs, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.92, saturation=0.90,
        )
        html_doc = _html_cu_crt_vhs_broadcast(sc, uri, vw, vh)
    elif tmpl == "cu_torn_polaroid_board":
        board = media_fetcher.fetch_board_photos(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            count=3, used_urls=used_urls, used_hashes=used_hashes,
        )
        html_doc = _html_cu_torn_polaroid_board(sc, board, vw, vh)
    elif tmpl == "cu_portrait_dossier_split":
        subj = str(sc.get("person_name") or "").strip() or "R. Nagaswamy"
        p_uri = _fetch_wiki_portrait_local(subj, cache_dir, f"s_{clip_out.stem}")
        if not p_uri and subj != "R. Nagaswamy":
            p_uri = _fetch_wiki_portrait_local("R. Nagaswamy", cache_dir, f"fb_{clip_out.stem}")
        if not p_uri:
            p_uri = _fetch_wiki_portrait_local("Howard Carter", cache_dir, f"hc_{clip_out.stem}")
        if not p_uri:
            p_uri = media_fetcher.fetch_documentary_image(
                p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
                used_urls=used_urls, used_hashes=used_hashes, target_size=(900, 1080), darken=0.94, saturation=0.45,
            )
        bg_uri = media_fetcher.fetch_documentary_image(
            ["Library of Congress reading room"] + p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.72, saturation=0.75,
        )
        html_doc = _html_cu_portrait_dossier_split(sc, p_uri, bg_uri, subj, vw, vh)
    elif tmpl == "cu_3d_tilted_press_spotlight":
        html_doc = _html_cu_3d_tilted_press_spotlight(sc, vw, vh)
    elif tmpl == "cu_mixed_media_smoke_collage":
        c_uri = media_fetcher.fetch_documentary_image(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(960, 1080), darken=0.96, saturation=0.25,
        )
        html_doc = _html_cu_mixed_media_smoke_collage(sc, c_uri, vw, vh)
    elif tmpl == "cu_mystery_verdict_freeze":
        _, jpg_p = media_fetcher.fetch_documentary_image(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="archival_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.78, saturation=0.88, return_path=True,
        )
        if jpg_p:
            overlay_photo = Path(jpg_p)
        html_doc = _html_cu_mystery_verdict_overlay(sc, vw, vh)
    else:
        raise ValueError(f"Unsupported cu_* template: {tmpl}")

    if tmpl in ("cu_dark_relief_date_map", "cu_multi_nation_smuggle_map"):
        import subprocess
        html_p = cache_dir / f"{clip_out.stem}_{tmpl}.html"
        html_p.write_text(html_doc, encoding="utf-8")
        total_frames = max(12, int(round(float(beat_dur) * int(fps))))
        ff = subprocess.Popen(
            [
                "ffmpeg", "-y",
                "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", str(fps), "-i", "-",
                "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-g", str(int(fps) * 2), "-bf", "0", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-an", str(clip_out),
            ],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        assert ff.stdin is not None
        page = ctx.new_page()
        try:
            page.goto(html_p.as_uri(), wait_until="load")
            page.wait_for_timeout(120)
            for f in range(total_frames):
                page.evaluate(f"if (typeof window.renderAt === 'function') window.renderAt({f / float(fps):.5f}, {float(beat_dur):.5f});")
                ff.stdin.write(page.screenshot(type="jpeg", quality=88))
        finally:
            page.close()
            ff.stdin.close()
            ff.wait()
        return

    import src.render.fast_clip_renderer as fast_clip_renderer
    fast_clip_renderer.render_keyframe_kenburns_clip(
        ctx=ctx,
        html_doc=html_doc,
        beat_dur=beat_dur,
        clip_out=clip_out,
        motion=str(sc.get("motion") or "push_in"),
        fps=fps,
        vw=vw,
        vh=vh,
        overlay_video=overlay_video,
        overlay_photo=overlay_photo,
        video_codec="h264_mf",
    )
