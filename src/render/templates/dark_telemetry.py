from __future__ import annotations

import html
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import src.render.media_fetcher as media_fetcher
OTB_KINETIC_MOTION = (
    "otb_shell_web_cascade",
    "otb_waterfall_vanish_chart",
    "otb_ponzi_collapse_ecg",
    "otb_kinetic_indictment_wall",
    "otb_seized_forfeiture_grid",
)

OTB_EVIDENCE_BEATS = (
    "otb_redacted_case_slam",
    "otb_3d_document_loupe",
    "otb_corkboard_red_string",
    "otb_swift_wire_ticker",
    "otb_double_ledger_glitch",
    "otb_offshore_money_map",
    "otb_case_closed_finale",
    "archival_photo_zoom",
    "cinematic_broll",
)

OTB_LOCKED_TEMPLATES = (
    "otb_redacted_case_slam",
    "otb_shell_web_cascade",
    "otb_double_ledger_glitch",
    "otb_offshore_money_map",
    "otb_swift_wire_ticker",
    "otb_waterfall_vanish_chart",
    "otb_3d_document_loupe",
    "otb_ponzi_collapse_ecg",
    "otb_corkboard_red_string",
    "otb_kinetic_indictment_wall",
    "otb_seized_forfeiture_grid",
    "otb_case_closed_finale",
)

OTB_DENSE_LEDGERS_MAPS = {
    "otb_double_ledger_glitch",
    "otb_offshore_money_map",
    "otb_swift_wire_ticker",
    "otb_3d_document_loupe",
}

OTB_ALL_ALLOWED = set(OTB_KINETIC_MOTION) | set(OTB_EVIDENCE_BEATS)

MODE_MAP_OTB = {
    **{t: "kinetic_motion" for t in OTB_KINETIC_MOTION},
    **{t: "evidence_beat" for t in OTB_EVIDENCE_BEATS},
}


def otb_template_family(tmpl: str) -> str:
    if tmpl in OTB_DENSE_LEDGERS_MAPS:
        return "chart"
    if tmpl in ("otb_corkboard_red_string", "otb_case_closed_finale", "archival_photo_zoom", "cinematic_broll"):
        return "photo"
    return "motion_code"


def otb_template_mode(tmpl: str) -> str:
    return MODE_MAP_OTB.get(tmpl, "kinetic_motion")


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
    html, body {{ width: 1920px; height: 1080px; overflow: hidden; font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; background:#07090D; color:#E2E8F0; }}
    {scale_css}
    .font-cond {{ font-family: 'Bahnschrift Condensed', 'Bahnschrift', 'Impact', sans-serif; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; }}
    .font-mono {{ font-family: 'Consolas', 'Courier New', monospace; font-variant-numeric: tabular-nums; }}
    .forensic-grid {{
      background-color: #07090D;
      background-image:
        linear-gradient(to right, rgba(226,232,240,0.055) 1px, transparent 1px),
        linear-gradient(to bottom, rgba(226,232,240,0.055) 1px, transparent 1px);
      background-size: 48px 48px;
    }}
    """


def _js_rt() -> str:
    # Smooth cubic-bezier(0.22, 1, 0.36, 1) ease-out for 1080p @ 24fps production
    return """
    window.__clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    window.__easeOut = (x) => 1 - Math.pow(1 - window.__clamp(x, 0, 1), 3.6);
    window.__easeIO = (x) => { const c = window.__clamp(x, 0, 1); return c < 0.5 ? 4*c*c*c : 1 - Math.pow(-2*c+2, 3)/2; };
    """


def _short_punch(txt: Any, max_words: int = 5, default: str = "Noir Telemetry Demo") -> str:
    words = re.sub(r"[^A-Za-z0-9$%.\-+&/ ]+", " ", str(txt or "")).split()
    return " ".join(words[:max_words]).strip() or default


def _first_money(sc: dict, fallback: str = "$4.2B") -> str:
    sv = str(sc.get("stat_value") or "").strip()
    sp = str(sc.get("stat_prefix") or "").strip()
    ss = str(sc.get("stat_suffix") or "").strip()
    if sv and any(c.isdigit() for c in sv):
        return f"{sp}{sv}{ss}"
    blob = f"{sc.get('headline', '')} {sc.get('narration', '')}"
    m = re.search(r"(\$[0-9,.]+(?:\s*[BMKT]|B|M|T)?|[0-9,.]+%)", blob, re.I)
    return m.group(1).upper().replace(" ", "")[:10] if m else fallback


def _extract_items(sc: dict, defaults: list[tuple[str, str]]) -> list[tuple[str, str]]:
    raw = sc.get("items") or []
    out: list[tuple[str, str]] = []
    for it in raw:
        if isinstance(it, dict):
            lbl = str(it.get("label") or it.get("name") or "").strip()[:24]
            val = str(it.get("value") or it.get("desc") or "").strip()[:26]
            if lbl:
                out.append((lbl, val or "$12.0M"))
    return out if len(out) >= 2 else list(defaults)


def _pick_otb_photo_queries(sc: dict) -> list[str]:
    out = [str(q).strip() for q in (sc.get("photo_queries") or []) if str(q).strip()]
    hl = _short_punch(sc.get("headline") or "", 4, "")
    if hl and len(out) < 3:
        out.append(f"{hl} financial district")
    for fb in (
        "Wall Street Manhattan skyscraper",
        "financial district building exterior",
        "Supreme Court of the United States building",
        "Federal courthouse Washington building",
        "City of London skyscrapers night",
    ):
        if fb not in out:
            out.append(fb)
    return out


def _html_otb_redacted_case_slam(sc: dict, vw: int, vh: int) -> str:
    """POLISHED V3: Stamp anchored cleanly bottom-right (padding-bottom:128px) so giant money headline never collides."""
    case_hdr = _esc(_short_punch(sc.get("kicker") or "DOJ DECLASSIFIED // CASE 24-CR-0891", 5).upper())
    money = _esc(_first_money(sc, "$4.2B"))
    big_hl = _esc(_short_punch(sc.get("headline") or f"{money} MISSING", 4).upper())
    body = _esc(str(sc.get("narration") or "Unauthorized omnibus sweep routed client reserves outside audited custody ledgers across offshore shell trusts.").strip()[:145])
    stamp = _esc(_short_punch(sc.get("stamp") or "Noir Telemetry Demo", 3).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .stage {{ width:1920px; height:1080px; display:flex; align-items:center; justify-content:center; perspective:1200px; }}
    .memo {{
      width:1280px; background:#E2E8F0; color:#0F172A; padding:68px 86px 128px; position:relative;
      box-shadow:0 44px 120px rgba(0,0,0,0.85); border-top:10px solid #DC2626;
    }}
    .top {{ display:flex; justify-content:space-between; font-size:18px; font-weight:700; color:#334155; border-bottom:2px solid #94A3B8; padding-bottom:14px; margin-bottom:32px; }}
    .row {{ position:relative; margin-bottom:28px; display:inline-block; }}
    .big-num {{ font-size:112px; line-height:0.94; color:#0F172A; }}
    .line-copy {{ font-size:32px; font-weight:700; color:#1E293B; line-height:1.35; }}
    .redact {{ position:absolute; inset:-4px -6px; background:#07090D; transform-origin:right center; z-index:4; }}
    .stamp {{
      position:absolute; right:76px; bottom:34px; border:8px solid #DC2626; color:#DC2626;
      padding:14px 30px; font-size:48px; letter-spacing:0.08em; background:rgba(226,232,240,0.95);
      transform:rotate(-6deg) scale(1.8); opacity:0; z-index:6; box-shadow:0 12px 32px rgba(220,38,38,0.28);
    }}
    </style></head><body class="forensic-grid">
    <div class="stage">
      <div class="memo" id="memo">
        <div class="font-mono top"><span>{case_hdr}</span><span>SEALED EXHIBIT A</span></div>
        <div class="row">
          <div class="font-cond big-num">{big_hl}</div>
          <div class="redact" id="r1"></div>
        </div>
        <br/>
        <div class="row">
          <div class="line-copy">{body}</div>
          <div class="redact" id="r2"></div>
        </div>
        <div class="font-cond stamp" id="stmp">{stamp}</div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p1 = window.__easeOut((t - 0.35) / 0.60);
      const p2 = window.__easeOut((t - 0.70) / 0.65);
      document.getElementById('r1').style.transform = `scaleX(${{(1 - p1).toFixed(4)}})`;
      document.getElementById('r2').style.transform = `scaleX(${{(1 - p2).toFixed(4)}})`;
      const ps = window.__easeOut((t - 1.35) / 0.45);
      const st = document.getElementById('stmp');
      st.style.opacity = String(ps);
      st.style.transform = `rotate(-6deg) scale(${{(1.75 - 0.75 * ps).toFixed(4)}})`;
      const shk = (t > 1.45 && t < 1.75) ? Math.sin(t * 75) * 7 : 0;
      document.getElementById('memo').style.transform = `translate(${{shk.toFixed(1)}}px, ${{(shk*0.5).toFixed(1)}}px)`;
    }};
    </script></body></html>"""


def _html_otb_shell_web_cascade(sc: dict, vw: int, vh: int) -> str:
    defaults = [
        ("INVESTOR FUNDS", "$4.2B INFLOW"),
        ("DELAWARE LLC", "LAYER 1 PASS-THROUGH"),
        ("ENTITY ALPHA", "HOP 01"),
        ("ENTITY BETA", "HOP 02"),
        ("NODE GAMMA", "CUSTODY"),
        ("SHELL ASSETS", "UNTRACEABLE EXIT"),
    ]
    items = _extract_items(sc, defaults)
    coords = [(130, 260), (745, 260), (1360, 260), (1360, 660), (745, 660), (130, 660)]
    nodes_html = ""
    for i, (x, y) in enumerate(coords):
        t_lbl, sub = items[i] if i < len(items) else defaults[i]
        nodes_html += (
            f'<div class="nd" id="nd{i}" style="left:{x}px; top:{y}px;">'
            f'<div class="font-mono n-num">HOP 0{i+1}</div>'
            f'<div class="font-cond n-tit">{_esc(t_lbl.upper()[:18])}</div>'
            f'<div class="font-mono n-sub">{_esc(sub.upper()[:24])}</div></div>'
        )
    kicker = _esc(_short_punch(sc.get("kicker") or "LAUNDERING TOPOLOGY // WIRE CASCADE", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "SIX-HOP OFFSHORE SIPHON TRAIL", 6).upper())
    badge = _esc(_short_punch(sc.get("stamp") or "14 SHELLS ACTIVE", 3).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; right:96px; display:flex; justify-content:space-between; align-items:flex-end; z-index:8; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    .shell-pill {{ background:#DC2626; color:#FFFFFF; padding:12px 26px; font-size:26px; letter-spacing:0.10em; }}
    .nd {{
      position:absolute; width:430px; height:180px; background:#111622; border:1.5px solid rgba(226,232,240,0.20);
      padding:26px 30px; display:flex; flex-direction:column; justify-content:space-between; z-index:4;
      box-shadow:0 24px 55px rgba(0,0,0,0.55);
    }}
    .n-num {{ font-size:15px; color:#DC2626; font-weight:800; letter-spacing:0.16em; }}
    .n-tit {{ font-size:36px; color:#FFFFFF; line-height:1.0; }}
    .n-sub {{ font-size:17px; color:#94A3B8; }}
    </style></head><body class="forensic-grid">
    <div class="hdr">
      <div><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
      <div class="font-mono shell-pill">{badge}</div>
    </div>
    <svg viewBox="0 0 1920 1080" width="1920" height="1080" style="position:absolute;inset:0;z-index:2;">
      <path d="M 560 350 L 745 350" stroke="#DC2626" stroke-width="5" fill="none"/>
      <path d="M 1175 350 L 1360 350" stroke="#DC2626" stroke-width="5" fill="none"/>
      <path d="M 1575 440 C 1575 550, 1575 550, 1575 660" stroke="#DC2626" stroke-width="5" fill="none"/>
      <path d="M 1360 750 L 1175 750" stroke="#DC2626" stroke-width="5" fill="none"/>
      <path d="M 745 750 L 560 750" stroke="#DC2626" stroke-width="5" fill="none"/>
      <circle id="pulse" cx="560" cy="350" r="12" fill="#FFFFFF" stroke="#DC2626" stroke-width="4"/>
    </svg>
    {nodes_html}
    <script>{_js_rt()}
    const PTS = [[560,350],[745,350],[1175,350],[1360,350],[1575,440],[1575,660],[1360,750],[1175,750],[745,750],[560,750]];
    window.renderAt = function(t, dur) {{
      [0,1,2,3,4,5].forEach(i => {{
        const p = window.__easeOut((t - i*0.26)/0.45);
        const el = document.getElementById('nd' + i);
        el.style.opacity = String(0.25 + 0.75 * p);
        el.style.borderColor = p > 0.5 ? '#DC2626' : 'rgba(226,232,240,0.20)';
      }});
      const fp = window.__clamp(t / (dur * 0.85), 0, 1);
      const seg = Math.min(4, Math.floor(fp * 5));
      const sf = (fp * 5) - seg;
      const a = PTS[seg*2], b = PTS[seg*2+1];
      document.getElementById('pulse').setAttribute('cx', (a[0] + (b[0]-a[0])*sf).toFixed(1));
      document.getElementById('pulse').setAttribute('cy', (a[1] + (b[1]-a[1])*sf).toFixed(1));
    }};
    </script></body></html>"""


def _html_otb_double_ledger_glitch(sc: dict, vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "FORENSIC AUDIT // PHANTOM LEDGER", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "PUBLIC BOOKS VS. ACTUAL BANK CASH", 6).upper())
    l_title = _esc(str(sc.get("left_title") or "PUBLIC BOOKS").upper()[:20])
    r_title = _esc(str(sc.get("right_title") or "ACTUAL BANK CASH").upper()[:20])
    pub_rows = [(str(x)[:28], "") for x in (sc.get("left_points") or []) if str(x).strip()][:4] or [
        ("Q1 IP Licensing", "$410M"), ("Q2 Enterprise SaaS", "$520M"), ("Q3 Asia HoldCo", "$480M"), ("Q4 Reserve Yield", "$430M")
    ]
    act_rows = [(str(x)[:28], "") for x in (sc.get("right_points") or []) if str(x).strip()][:4] or [
        ("Wire Inflow A", "$3.1M"), ("Wire Inflow B", "$4.2M"), ("Bank Sweep C", "$3.8M"), ("Cash Balance D", "$3.1M")
    ]
    lh = "".join(f'<div class="lrow"><span>{_esc(k)}</span><span class="font-mono" style="color:#10B981;">{_esc(v or "REPORTED")}</span></div>' for k, v in pub_rows)
    rh = "".join(
        f'<div class="lrow"><span>{_esc(k)}</span><div style="display:flex;gap:14px;align-items:center;"><span class="font-mono" style="color:#DC2626;">{_esc(v or "$0")}</span>'
        f'<span class="font-mono fab" id="fb{i}">FABRICATED</span></div></div>'
        for i, (k, v) in enumerate(act_rows)
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; right:96px; display:flex; justify-content:space-between; align-items:flex-end; z-index:6; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    .gauge {{ background:#111622; border:2px solid #DC2626; padding:12px 26px; font-size:28px; color:#DC2626; font-weight:800; }}
    .split {{ position:absolute; inset:186px 96px 76px; display:grid; grid-template-columns:1fr 1fr; gap:36px; }}
    .book {{ background:#111622; border:1.5px solid rgba(226,232,240,0.18); padding:38px 42px; position:relative; overflow:hidden; display:flex; flex-direction:column; gap:20px; }}
    .btop {{ display:flex; justify-content:space-between; align-items:baseline; border-bottom:2px solid rgba(226,232,240,0.14); padding-bottom:18px; }}
    .btit {{ font-size:34px; color:#FFFFFF; }}
    .btot {{ font-size:48px; font-weight:800; }}
    .lrow {{ display:flex; justify-content:space-between; align-items:center; background:#07090D; padding:22px 24px; font-size:23px; font-weight:600; border:1px solid rgba(226,232,240,0.10); }}
    .fab {{ background:#DC2626; color:#FFFFFF; padding:4px 12px; font-size:14px; font-weight:800; opacity:0; }}
    .scan {{ position:absolute; left:0; right:0; top:140px; height:6px; background:#DC2626; box-shadow:0 0 24px #DC2626; z-index:5; }}
    </style></head><body class="forensic-grid">
    <div class="hdr">
      <div><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
      <div class="font-mono gauge" id="gg">0.0% PHANTOM</div>
    </div>
    <div class="split">
      <div class="book" style="border-top:6px solid #10B981;">
        <div class="btop"><span class="font-cond btit">{l_title}</span><span class="font-mono btot" style="color:#10B981;">$1.84B</span></div>
        {lh}
      </div>
      <div class="book" style="border-top:6px solid #DC2626;">
        <div class="scan" id="scn"></div>
        <div class="btop"><span class="font-cond btit">{r_title}</span><span class="font-mono btot" style="color:#DC2626;">$14.2M</span></div>
        {rh}
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / (dur * 0.72));
      document.getElementById('scn').style.top = (150 + p * 540).toFixed(1) + 'px';
      document.getElementById('gg').textContent = (99.2 * p).toFixed(1) + '% PHANTOM';
      for (let i=0; i<{min(len(act_rows), 4)}; i++) {{
        document.getElementById('fb' + i).style.opacity = p > (i * 0.22 + 0.12) ? '1' : '0';
      }}
    }};
    </script></body></html>"""


def _html_otb_offshore_money_map(sc: dict, geo: dict[str, str], city_coords: dict[str, list[float]], vw: int, vh: int) -> str:
    """POLISHED V3: Upright Mercator MultiPoint + india_soi.geojson + exact Bezier apex dollar pills."""
    raw_c = [str(c).strip().upper() for c in (sc.get("cities") or []) if str(c).strip().upper() in city_coords]
    if len(raw_c) < 3:
        raw_c = ["CAYMAN", "LONDON", "ZURICH", "MUMBAI", "SINGAPORE"]
    amts = ["+$540M", "+$840M", "+$490M", "+$620M"]
    hubs = []
    for idx, cname in enumerate(raw_c[:5]):
        dx, dy = (-128, -38) if cname == "LONDON" else ((-136, 14) if cname == "MUMBAI" else ((-80, -34) if cname == "CAYMAN" else (18, 12)))
        hubs.append((cname, city_coords[cname], dx, dy, amts[min(idx, len(amts) - 1)]))
    kicker = _esc(_short_punch(sc.get("kicker") or "WIRE TRAILS // SECRECY JURISDICTIONS", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "GLOBAL OFFSHORE SIPHON NETWORK", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:44px; left:88px; z-index:8; pointer-events:none; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:50px; color:#E2E8F0; }}
    </style></head><body class="forensic-grid">
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
    <svg id="mapSvg" viewBox="0 0 1920 1080" preserveAspectRatio="xMidYMid meet" width="1920" height="1080">
      <g id="cam"><g id="graticule"></g><g id="countries"></g><g id="indiaOverlay"></g><g id="routes"></g><g id="pins"></g></g>
    </svg>
    <script>{geo['d3-array.min.js']}</script>
    <script>{geo['d3-geo.min.js']}</script>
    <script>{geo['topojson-client.min.js']}</script>
    <script>{_js_rt()}
    const SVG_NS = 'http://www.w3.org/2000/svg';
    const _mk = (t, a) => {{ const e = document.createElementNS(SVG_NS, t); for (const [k,v] of Object.entries(a||{{}})) e.setAttribute(k, String(v)); return e; }};
    const WORLD = {geo['world-110m.json']};
    const INDIA = {geo['india_soi.geojson']};
    const HUBS = {json.dumps(hubs)};

    const box = {{ type: 'MultiPoint', coordinates: [[-94, -10], [116, 62]] }};
    const proj = d3.geoMercator().fitExtent([[120, 155], [1810, 995]], box);
    const pg = d3.geoPath(proj);
    document.getElementById('graticule').appendChild(_mk('path', {{ d: pg(d3.geoGraticule().step([20, 20])()) || '', fill:'none', stroke:'rgba(226,232,240,0.07)', 'stroke-width':1 }}));

    const cg = document.getElementById('countries');
    topojson.feature(WORLD, WORLD.objects.countries).features.filter(f => String(f.id) !== '010' && String(f.id) !== '356').forEach(f => {{
      const dStr = pg(f);
      if (dStr) cg.appendChild(_mk('path', {{ d: dStr, fill:'#18202F', stroke:'#2A364B', 'stroke-width':1.0 }}));
    }});

    const ig = document.getElementById('indiaOverlay');
    if (INDIA && INDIA.features) INDIA.features.forEach(f => {{
      const dStr = pg(f);
      if (dStr) ig.appendChild(_mk('path', {{ d: dStr, fill:'#233047', stroke:'#94A3B8', 'stroke-width':1.6 }}));
    }});

    const pts = HUBS.map(h => ({{ name: h[0], xy: proj(h[1]), dx: h[2], dy: h[3], amt: h[4] }}));
    const rg = document.getElementById('routes'), arcs = [];
    for (let i=0; i<pts.length-1; i++) {{
      const [x1, y1] = pts[i].xy, [x2, y2] = pts[i+1].xy;
      const mx = (x1+x2)/2, my = Math.max(150, Math.min(y1, y2) - Math.hypot(x2-x1, y2-y1)*0.28);
      const pEl = _mk('path', {{ d:`M ${{x1.toFixed(1)}} ${{y1.toFixed(1)}} Q ${{mx.toFixed(1)}} ${{my.toFixed(1)}} ${{x2.toFixed(1)}} ${{y2.toFixed(1)}}`, fill:'none', stroke:'#DC2626', 'stroke-width':4.2 }});
      rg.appendChild(pEl);
      const len = pEl.getTotalLength();
      pEl.style.strokeDasharray = String(len); pEl.style.strokeDashoffset = String(len);
      const ax = 0.25*x1 + 0.5*mx + 0.25*x2;
      const ay = 0.25*y1 + 0.5*my + 0.25*y2 - 24;
      arcs.push({{ el: pEl, len, mx: ax, my: ay, amt: pts[i+1].amt }});
    }}

    const pinsG = document.getElementById('pins');
    pts.forEach((pt, idx) => {{
      const [px, py] = pt.xy, g = _mk('g', {{ id:'hub'+idx }});
      const ring = _mk('circle', {{ id:'hr'+idx, cx:px, cy:py, r:16, fill:'none', stroke:'#DC2626', 'stroke-width':2.5 }});
      g.appendChild(ring);
      g.appendChild(_mk('circle', {{ cx:px, cy:py, r:7, fill:'#DC2626', stroke:'#FFFFFF', 'stroke-width':2 }}));
      g.appendChild(_mk('rect', {{ x:px+pt.dx, y:py+pt.dy, width:118, height:30, rx:4, fill:'#07090D', stroke:'#DC2626', 'stroke-width':1.5 }}));
      const tx = _mk('text', {{ x:px+pt.dx+59, y:py+pt.dy+20, fill:'#FFFFFF', 'font-family':'Consolas,monospace', 'font-size':15, 'font-weight':700, 'text-anchor':'middle' }});
      tx.textContent = pt.name; g.appendChild(tx);
      pinsG.appendChild(g);
    }});

    arcs.forEach((a, i) => {{
      const tg = _mk('g', {{ id:'tag'+i, opacity:'0' }});
      tg.appendChild(_mk('rect', {{ x:a.mx-46, y:a.my-14, width:92, height:26, rx:4, fill:'#DC2626' }}));
      const t = _mk('text', {{ x:a.mx, y:a.my+4, fill:'#FFFFFF', 'font-family':'Consolas,monospace', 'font-size':14, 'font-weight':800, 'text-anchor':'middle' }});
      t.textContent = a.amt; tg.appendChild(t); pinsG.appendChild(tg);
    }});

    window.renderAt = function(t, dur) {{
      arcs.forEach((a, idx) => {{
        const p = window.__easeOut((t - idx * 0.28) / 0.65);
        a.el.style.strokeDashoffset = String(a.len * (1 - p));
        document.getElementById('tag' + idx).setAttribute('opacity', p > 0.55 ? '1' : '0');
      }});
      pts.forEach((_, idx) => {{
        const rp = (t * 0.85 + idx * 0.2) % 1.0;
        const r = document.getElementById('hr' + idx);
        r.setAttribute('r', (12 + rp * 26).toFixed(1));
        r.setAttribute('opacity', (1 - rp).toFixed(2));
      }});
    }};
    </script></body></html>"""


def _html_otb_swift_wire_ticker(sc: dict, vw: int, vh: int) -> str:
    defaults = [
        ("14:02:11", "EVT · $18.5M", "NODE A -> NODE B"),
        ("14:02:49", "EVT · $24.2M", "NODE B -> NODE C"),
        ("14:03:18", "EVT · $31.8M", "NODE C -> NODE D"),
        ("14:04:05", "EVT · $44.6M", "NODE D -> ENDPOINT"),
    ]
    items = _extract_items(sc, [])
    wires = []
    for i in range(4):
        if i < len(items):
            wires.append((f"14:0{i+2}:18", f"MT103 · {items[i][1]}", items[i][0].upper(), i == 2))
        else:
            wires.append((*defaults[i], i == 2))
    rows_html = "".join(
        f'<div class="wrow {"flag-row" if flg else ""}" id="wr{i}">'
        f'<span class="font-mono ts">{ts}</span>'
        f'<span class="font-mono msg">{_esc(msg)}</span>'
        f'<span class="font-mono rte">{_esc(rte)}</span></div>'
        for i, (ts, msg, rte, flg) in enumerate(wires)
    )
    kicker = _esc(_short_punch(sc.get("kicker") or "SETTLEMENT LOG // SWIFT TELEMETRY", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "INTERBANK PHANTOM TRANSFERS", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; z-index:8; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    .stage {{ position:absolute; inset:170px 96px 64px; perspective:1100px; display:flex; align-items:center; justify-content:center; }}
    .term {{
      width:1480px; background:#EDF2F7; color:#0F172A; padding:44px 52px;
      transform:rotateX(8deg); box-shadow:0 44px 110px rgba(0,0,0,0.85); border-top:10px solid #0F172A; position:relative;
    }}
    .thead {{ display:flex; justify-content:space-between; font-size:16px; color:#475569; font-weight:700; border-bottom:2px solid #CBD5E1; padding-bottom:14px; margin-bottom:22px; }}
    .wrow {{ display:grid; grid-template-columns:180px 1fr 1fr; align-items:center; padding:22px 24px; border-bottom:1.5px solid #CBD5E1; font-size:26px; font-weight:700; opacity:0; }}
    .flag-row {{ background:rgba(220,38,38,0.10); border:2.5px solid #DC2626; color:#991B1B; }}
    .stamp {{
      position:absolute; right:52px; bottom:188px; background:#DC2626; color:#FFFFFF;
      padding:12px 24px; font-size:22px; font-weight:800; letter-spacing:0.10em; opacity:0; transform:rotate(-3deg);
      box-shadow:0 12px 28px rgba(220,38,38,0.45);
    }}
    </style></head><body class="forensic-grid">
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
    <div class="stage">
      <div class="term">
        <div class="font-mono thead"><span>FIN MESSAGE QUEUE // LIVE AUDIT</span><span>CLEARING NODE: CHIPS-09</span></div>
        {rows_html}
        <div class="font-mono stamp" id="flg">FLAGGED: NO COUNTERPARTY</div>
      </div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      [0,1,2,3].forEach(i => {{
        const p = window.__easeOut((t - i*0.28)/0.45);
        document.getElementById('wr' + i).style.opacity = String(p);
      }});
      document.getElementById('flg').style.opacity = String(window.__easeOut((t - 1.25)/0.40));
    }};
    </script></body></html>"""


def _html_otb_waterfall_vanish_chart(sc: dict, vw: int, vh: int) -> str:
    cols = [
        ("RAISED", "$4,200M", 100, 0, "#10B981"),
        ("SHELL FEES", "-$1,400M", 33.3, 66.7, "#DC2626"),
        ("INSIDER LOANS", "-$980M", 23.3, 43.4, "#DC2626"),
        ("LUXURY ASSETS", "-$1,120M", 26.7, 16.7, "#DC2626"),
        ("OFFSHORE", "-$685M", 16.3, 0.4, "#DC2626"),
        ("LEFT OVER", "$15M LEFT", 2.0, 0, "#E2E8F0"),
    ]
    bars_svg = ""
    for i, (lbl, disp, h_pct, bot_pct, col) in enumerate(cols):
        x = 155 + i * 276
        base_y, max_h = 850, 560
        bh = max(14, max_h * (h_pct / 100.0))
        by = base_y - max_h * ((bot_pct + h_pct) / 100.0)
        bars_svg += (
            f'<rect id="wf{i}" x="{x}" y="{by:.1f}" width="170" height="{bh:.1f}" fill="{col}" opacity="0"/>'
            f'<text id="wt{i}" x="{x+85}" y="{by-16:.1f}" fill="{col}" font-family="Consolas,monospace" font-size="25" font-weight="800" text-anchor="middle" opacity="0">{disp}</text>'
            f'<text x="{x+85}" y="896" fill="#CBD5E1" font-family="Bahnschrift Condensed,sans-serif" font-size="28" font-weight="800" text-anchor="middle">{lbl}</text>'
        )
    kicker = _esc(_short_punch(sc.get("kicker") or "CAPITAL DEPLETION // FORENSIC WATERFALL", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "WHERE $4.2 BILLION ACTUALLY WENT", 6).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; z-index:6; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    </style></head><body class="forensic-grid">
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
    <svg viewBox="0 0 1920 1080" width="1920" height="1080">
      <line x1="120" y1="850" x2="1800" y2="850" stroke="#475569" stroke-width="2.5"/>
      {bars_svg}
    </svg>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      for (let i=0; i<6; i++) {{
        const p = window.__easeOut((t - i*0.24)/0.45);
        document.getElementById('wf' + i).setAttribute('opacity', String(p));
        document.getElementById('wt' + i).setAttribute('opacity', String(p));
      }}
    }};
    </script></body></html>"""


def _html_otb_3d_document_loupe(sc: dict, vw: int, vh: int) -> str:
    """POLISHED V3: Loupe trajectory ly = 515 + Math.sin(...) targets directly over the highlighted crimson clause."""
    kicker = _esc(_short_punch(sc.get("kicker") or "SEC FORM 10-K // NOTE 14 FOOTNOTE", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "OFF-BALANCE-SHEET CREDIT FACILITIES", 5).upper())
    narr = str(sc.get("narration") or "Note 14B discloses that subsidiary omnibus credit lines extended an unsecured $980M facility routed to an undisclosed BVI entity without board sign-off.").strip()[:190]
    callout = _esc(_short_punch(sc.get("stamp") or "UNDISCLOSED RELATED-PARTY LOAN", 4).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{ perspective:1300px; }}
    .stage {{ width:1920px; height:1080px; display:flex; align-items:center; justify-content:center; }}
    .doc {{
      width:1180px; background:#E2E8F0; color:#0F172A; padding:64px 76px;
      transform:rotateZ(-3deg) rotateX(6deg); box-shadow:0 48px 120px rgba(0,0,0,0.88);
    }}
    .dtop {{ display:flex; justify-content:space-between; border-bottom:3px solid #0F172A; padding-bottom:14px; font-size:16px; font-weight:800; margin-bottom:24px; }}
    .dhead {{ font-size:46px; margin-bottom:22px; }}
    .dbody {{ font-size:25px; line-height:1.62; color:#1E293B; }}
    .hl {{ background:rgba(220,38,38,0.22); border-bottom:3px solid #DC2626; padding:2px 6px; font-weight:800; color:#7F1D1D; }}
    .loupe {{
      position:absolute; width:240px; height:240px; border-radius:50%;
      border:6px solid #DC2626; background:radial-gradient(circle at 35% 35%, rgba(255,255,255,0.28), rgba(220,38,38,0.08));
      box-shadow:0 24px 60px rgba(0,0,0,0.65), inset 0 0 28px rgba(220,38,38,0.35);
      pointer-events:none; z-index:7;
    }}
    .callout {{
      position:absolute; right:140px; bottom:110px; background:#DC2626; color:#FFFFFF;
      padding:20px 30px; font-size:24px; font-weight:800; letter-spacing:0.06em;
      box-shadow:0 20px 48px rgba(0,0,0,0.75); opacity:0; z-index:8;
    }}
    </style></head><body class="forensic-grid">
    <div class="stage">
      <div class="doc">
        <div class="font-mono dtop"><span>{kicker}</span><span>PRIMARY FILING AUDIT</span></div>
        <div class="font-cond dhead">{head}</div>
        <div class="dbody">Audit footnote inspection confirms <span class="hl">{_esc(narr)}</span></div>
      </div>
    </div>
    <div class="loupe" id="lp"></div>
    <div class="font-mono callout" id="co">{callout}</div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeIO(t / (dur * 0.72));
      const lx = 500 + p * 600, ly = 515 + Math.sin(p * Math.PI) * 55;
      const lp = document.getElementById('lp');
      lp.style.left = (lx - 120).toFixed(1) + 'px';
      lp.style.top = (ly - 120).toFixed(1) + 'px';
      document.getElementById('co').style.opacity = String(window.__easeOut((t - 1.10)/0.50));
    }};
    </script></body></html>"""


def _html_otb_ponzi_collapse_ecg(sc: dict, vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "PROMISED VS. COLLAPSE // ECG MONITOR", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "THE 18% STEADY RETURN ILLUSION", 6).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; right:96px; display:flex; justify-content:space-between; align-items:flex-end; z-index:6; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    .loss {{ font-size:74px; color:#DC2626; font-weight:800; }}
    </style></head><body class="forensic-grid">
    <div class="hdr">
      <div><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
      <div class="font-mono loss" id="lcnt">+18.0% EST</div>
    </div>
    <svg viewBox="0 0 1920 1080" width="1920" height="1080">
      <line x1="140" y1="880" x2="1780" y2="880" stroke="#334155" stroke-width="2.5"/>
      <line x1="1160" y1="220" x2="1160" y2="880" stroke="#DC2626" stroke-width="3" stroke-dasharray="10 8" id="wall" opacity="0"/>
      <rect x="1030" y="210" width="260" height="38" fill="#DC2626" id="wtag" opacity="0"/>
      <text x="1160" y="236" fill="#FFFFFF" font-family="Consolas,monospace" font-size="19" font-weight="800" text-anchor="middle" id="wtxt" opacity="0">AUDIT DAY &middot; COLLAPSE</text>
      <path id="ecgGreen" d="M 160 760 L 420 670 L 680 565 L 940 450 L 1160 355" fill="none" stroke="#10B981" stroke-width="7"/>
      <path id="ecgRed" d="M 1160 355 L 1220 872 L 1760 872" fill="none" stroke="#DC2626" stroke-width="8"/>
      <text x="1500" y="830" fill="#DC2626" font-family="Consolas,monospace" font-size="36" font-weight="800" id="zero" opacity="0">$0.00 NAV</text>
    </svg>
    <script>{_js_rt()}
    const gEl = document.getElementById('ecgGreen'), rEl = document.getElementById('ecgRed');
    const gLen = gEl.getTotalLength(), rLen = rEl.getTotalLength();
    gEl.style.strokeDasharray = gLen; rEl.style.strokeDasharray = rLen;
    window.renderAt = function(t, dur) {{
      const pg = window.__easeOut(t / (dur * 0.45));
      gEl.style.strokeDashoffset = String(gLen * (1 - pg));
      const hit = window.__easeOut((t - 0.85) / 0.30);
      ['wall','wtag','wtxt'].forEach(id => document.getElementById(id).setAttribute('opacity', String(hit)));
      const pr = window.__easeOut((t - 1.15) / 0.65);
      rEl.style.strokeDashoffset = String(rLen * (1 - pr));
      document.getElementById('zero').setAttribute('opacity', pr > 0.6 ? '1' : '0');
      document.getElementById('lcnt').textContent = pr > 0.02 ? ('-$' + (4.2 * pr).toFixed(2) + 'B') : '+18.0% EST';
      document.getElementById('lcnt').style.color = pr > 0.02 ? '#DC2626' : '#10B981';
    }};
    </script></body></html>"""


def _html_otb_corkboard_red_string(sc: dict, board: list[dict[str, str]], vw: int, vh: int) -> str:
    kicker = _esc(_short_punch(sc.get("kicker") or "DOSSIER BOARD // CHAIN OF COMMAND", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "FOUR PRINCIPALS. ONE UNSEALED TRAIL.", 6).upper())
    defaults = [
        ("SIGNER A", "ORIGIN NODE"),
        ("SHELL DIRECTOR", "DELAWARE CORP"),
        ("AUDIT PARTNER", "OFF-BOOK LEDGER"),
        ("CUSTODIAN", "RELAY NODE"),
    ]
    pos = [(110, 240), (540, 320), (970, 220), (1400, 310)]
    c_html = ""
    for i, (cx, cy) in enumerate(pos):
        role, loc = defaults[i]
        uri = board[i]["uri"] if i < len(board) else ""
        c_html += f"""
        <div class="dcard" id="dc{i}" style="left:{cx}px; top:{cy}px;">
          <div class="pin"></div>
          <div class="cimg"><img src="{uri}"/></div>
          <div class="cfoot"><div class="font-mono rtag">{role}</div><div class="font-cond ltag">{loc}</div></div>
        </div>
        """
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    body {{ background:#0B0E14; }}
    .hdr {{ position:absolute; top:48px; left:96px; z-index:8; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:50px; color:#E2E8F0; }}
    .dcard {{
      position:absolute; width:390px; background:#111622; border:1.5px solid rgba(226,232,240,0.22);
      box-shadow:0 28px 65px rgba(0,0,0,0.8); z-index:4;
    }}
    .pin {{ position:absolute; left:50%; top:-11px; width:22px; height:22px; margin-left:-11px; border-radius:50%; background:#DC2626; border:2px solid #FFFFFF; }}
    .cimg {{ width:100%; height:360px; overflow:hidden; }}
    .cimg img {{ width:100%; height:100%; object-fit:cover; filter:grayscale(100%) contrast(1.28) brightness(0.84); }}
    .cfoot {{ padding:18px 22px; }}
    .rtag {{ font-size:15px; color:#DC2626; font-weight:800; letter-spacing:0.14em; margin-bottom:4px; }}
    .ltag {{ font-size:32px; color:#FFFFFF; }}
    </style></head><body class="forensic-grid">
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
    <svg viewBox="0 0 1920 1080" width="1920" height="1080" style="position:absolute;inset:0;z-index:6;pointer-events:none;">
      <path id="th0" d="M 305 240 Q 520 190 735 320" stroke="#DC2626" stroke-width="3.5" fill="none"/>
      <path id="th1" d="M 735 320 Q 950 180 1165 220" stroke="#DC2626" stroke-width="3.5" fill="none"/>
      <path id="th2" d="M 1165 220 Q 1380 185 1595 310" stroke="#DC2626" stroke-width="3.5" fill="none"/>
    </svg>
    {c_html}
    <script>{_js_rt()}
    const TH = ['th0','th1','th2'].map(id => {{ const e = document.getElementById(id); const l = e.getTotalLength(); e.style.strokeDasharray = l; return {{e, l}}; }});
    window.renderAt = function(t, dur) {{
      [0,1,2,3].forEach(i => {{
        const p = window.__easeOut((t - i*0.20)/0.50);
        const c = document.getElementById('dc' + i);
        c.style.opacity = String(p);
        c.style.transform = `translateY(${{((1-p)*28).toFixed(1)}}px)`;
      }});
      TH.forEach((th, i) => {{
        const p = window.__easeOut((t - 0.65 - i*0.28)/0.55);
        th.e.style.strokeDashoffset = String(th.l * (1 - p));
      }});
    }};
    </script></body></html>"""


def _html_otb_kinetic_indictment_wall(sc: dict, vw: int, vh: int) -> str:
    defaults = ["WIRE FRAUD", "CONSPIRACY TO DEFRAUD", "MONEY LAUNDERING", "OBSTRUCTION OF JUSTICE"]
    items = _extract_items(sc, [])
    counts = []
    for i in range(4):
        lbl = items[i][0].upper() if i < len(items) else defaults[i]
        counts.append((f"COUNT 0{i+1}", lbl, i % 2 == 0))
    rows = "".join(
        f'<div class="crow {"red-bar" if is_red else "wht-bar"}" id="ct{i}">'
        f'<span class="font-mono num">{c}</span><span class="font-cond tit">{_esc(t)}</span></div>'
        for i, (c, t, is_red) in enumerate(counts)
    )
    kicker = _esc(_short_punch(sc.get("kicker") or "SDNY FEDERAL INDICTMENT // UNSEALED CHARGES", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .wrap {{ position:absolute; inset:0; padding:68px 110px; display:flex; flex-direction:column; justify-content:space-between; }}
    .eye {{ font-size:19px; letter-spacing:0.24em; color:#DC2626; font-weight:800; }}
    .bars {{ display:flex; flex-direction:column; gap:20px; }}
    .crow {{ padding:28px 42px; display:flex; justify-content:space-between; align-items:center; opacity:0; }}
    .red-bar {{ background:#DC2626; color:#FFFFFF; }}
    .wht-bar {{ background:#E2E8F0; color:#07090D; }}
    .num {{ font-size:26px; font-weight:800; letter-spacing:0.14em; }}
    .tit {{ font-size:64px; line-height:0.95; }}
    .foot {{ display:flex; justify-content:space-between; align-items:baseline; border-top:2px solid rgba(226,232,240,0.22); padding-top:22px; }}
    .flbl {{ font-size:22px; color:#94A3B8; letter-spacing:0.18em; }}
    .fval {{ font-size:74px; color:#DC2626; font-weight:800; }}
    </style></head><body class="forensic-grid">
    <div class="wrap">
      <div class="font-mono eye">{kicker}</div>
      <div class="bars">{rows}</div>
      <div class="foot"><span class="font-mono flbl">STATUTORY EXPOSURE</span><span class="font-mono fval" id="yrs">0 YEARS MAX</span></div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      [0,1,2,3].forEach(i => {{
        const p = window.__easeOut((t - i*0.24)/0.45);
        const el = document.getElementById('ct' + i);
        el.style.opacity = String(p);
        el.style.transform = `translateX(${{((1-p)*-70).toFixed(1)}}px)`;
      }});
      const po = window.__easeOut((t - 0.55)/1.10);
      document.getElementById('yrs').textContent = Math.round(110 * po) + ' YEARS MAX';
    }};
    </script></body></html>"""


def _html_otb_seized_forfeiture_grid(sc: dict, vw: int, vh: int) -> str:
    defaults = [
        ("GULFSTREAM G650", "$62M"),
        ("MANHATTAN PENTHOUSE", "$41M"),
        ("LEDGER NODE", "$190M"),
        ("SWISS VAULT", "$88M"),
    ]
    items = _extract_items(sc, defaults)
    stamps = ("SEIZED", "SEIZED", "FROZEN", "FROZEN")
    tiles = "".join(
        f'<div class="tile" id="tl{i}"><div class="scan" id="sc{i}"></div>'
        f'<div class="font-mono aset">ASSET EXHIBIT 0{i+1}</div>'
        f'<div class="font-cond aname">{_esc((items[i][0] if i < len(items) else defaults[i][0]).upper())}</div>'
        f'<div class="font-mono aval">{_esc(items[i][1] if i < len(items) else defaults[i][1])}</div>'
        f'<div class="font-cond astamp" id="as{i}">{stamps[i]}</div></div>'
        for i in range(4)
    )
    kicker = _esc(_short_punch(sc.get("kicker") or "ASSET FORFEITURE // FEDERAL MARSHALS", 5).upper())
    head = _esc(_short_punch(sc.get("headline") or "SEIZED LUXURY & SHELL HOLDINGS", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    .hdr {{ position:absolute; top:48px; left:96px; z-index:8; }}
    .eye {{ font-size:17px; letter-spacing:0.22em; color:#DC2626; font-weight:800; margin-bottom:6px; }}
    h1 {{ font-size:52px; color:#E2E8F0; }}
    .grid {{ position:absolute; inset:186px 96px 72px; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:1fr 1fr; gap:26px; }}
    .tile {{ background:#111622; border:1.5px solid rgba(226,232,240,0.20); padding:42px 48px; position:relative; overflow:hidden; display:flex; flex-direction:column; justify-content:space-between; }}
    .scan {{ position:absolute; top:0; bottom:0; width:8px; background:#DC2626; box-shadow:0 0 24px #DC2626; left:-20px; }}
    .aset {{ font-size:16px; color:#94A3B8; letter-spacing:0.16em; }}
    .aname {{ font-size:44px; color:#FFFFFF; }}
    .aval {{ font-size:66px; color:#E2E8F0; font-weight:800; }}
    .astamp {{ position:absolute; right:42px; bottom:38px; border:6px solid #DC2626; color:#DC2626; padding:10px 26px; font-size:42px; transform:rotate(-7deg) scale(1.6); opacity:0; }}
    </style></head><body class="forensic-grid">
    <div class="hdr"><div class="font-mono eye">{kicker}</div><h1 class="font-cond">{head}</h1></div>
    <div class="grid">{tiles}</div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      [0,1,2,3].forEach(i => {{
        const ps = window.__easeOut((t - i*0.24)/0.50);
        document.getElementById('sc' + i).style.left = (ps * 900 - 20).toFixed(1) + 'px';
        const pt = window.__easeOut((t - 0.50 - i*0.24)/0.38);
        const st = document.getElementById('as' + i);
        st.style.opacity = String(pt);
        st.style.transform = `rotate(-7deg) scale(${{(1.55 - 0.55*pt).toFixed(4)}})`;
      }});
    }};
    </script></body></html>"""


def _html_otb_case_closed_overlay(sc: dict, vw: int, vh: int) -> str:
    l1 = _esc(_short_punch(sc.get("headline") or "$4.2 BILLION VANISHED", 5).upper())
    l2 = _esc(_short_punch(sc.get("stamp") or "CASE CLOSED // VERDICT", 5).upper())
    tel = _esc(_short_punch(sc.get("kicker") or "CASE CLOSED // EXHIBIT FINAL", 5).upper())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    {_base_css(vw)}
    html, body {{ background: transparent !important; }}
    .scrim {{ position:absolute; inset:0; background:radial-gradient(circle at 50% 50%, rgba(7,9,13,0.70) 0%, rgba(7,9,13,0.96) 86%); }}
    .center {{ position:absolute; inset:0; display:flex; flex-direction:column; align-items:center; justify-content:center; text-align:center; padding:0 110px; gap:26px; }}
    .l1 {{ font-size:104px; line-height:0.95; color:#FFFFFF; text-shadow:0 16px 46px rgba(0,0,0,0.90); }}
    .laser {{ width:1120px; height:6px; background:#DC2626; box-shadow:0 0 26px rgba(220,38,38,0.85); transform:scaleX(0); transform-origin:center; }}
    .l2 {{ font-size:74px; line-height:1.0; color:#DC2626; text-shadow:0 12px 36px rgba(0,0,0,0.90); }}
    .tel {{ position:absolute; bottom:68px; border:2px solid #DC2626; color:#E2E8F0; padding:12px 30px; font-size:20px; letter-spacing:0.22em; background:rgba(7,9,13,0.85); }}
    </style></head><body>
    <div class="scrim"></div>
    <div class="center">
      <div class="font-cond l1" id="l1">{l1}</div>
      <div class="laser" id="lsr"></div>
      <div class="font-cond l2" id="l2">{l2}</div>
      <div class="font-mono tel" id="tl">{tel}</div>
    </div>
    <script>{_js_rt()}
    window.renderAt = function(t, dur) {{
      const p = window.__easeOut(t / 0.65);
      document.getElementById('l1').style.opacity = String(p);
      document.getElementById('l2').style.opacity = String(p);
      document.getElementById('lsr').style.transform = `scaleX(${{window.__easeOut((t - 0.35)/0.65).toFixed(4)}})`;
      document.getElementById('tl').style.opacity = String(window.__easeOut((t - 0.85)/0.45));
    }};
    </script></body></html>"""


def pick_otb_v3_template(
    sc: dict,
    txt_part: str,
    cut_idx: int,
    recent_tmpls: list[str],
    recent_fams: list[str],
    recent_modes: list[str],
) -> str:
    """
    12-15 Minute Anti-Repetition Director for `noir_telemetry_demo`:
    - Enforces >=6 scene cooldown per template, 0 consecutive repeats, 0 back-to-back dense ledgers/maps
    - Alternates high-energy kinetic motion graphics with investigative evidence beats (~80% motion / ~20% composites)
    """
    low = txt_part.lower()
    last_tmpl = recent_tmpls[-1] if recent_tmpls else ""
    last_fam = recent_fams[-1] if recent_fams else ""
    last_mode = recent_modes[-1] if recent_modes else "kinetic_motion"
    recent_6 = set(recent_tmpls[-6:])

    prefer_evidence = (last_mode == "kinetic_motion") or (cut_idx % 2 == 1)
    cands: list[str] = []

    if any(w in low for w in ("cayman", "zurich", "london", "singapore", "mumbai", "offshore", "map", "haven", "jurisdiction")):
        cands.append("otb_offshore_money_map")
    if any(w in low for w in ("swift", "mt103", "wire", "interbank", "counterparty", "clearing")):
        cands.append("otb_swift_wire_ticker")
    if any(w in low for w in ("books", "reported", "actual", "cash", "phantom", "fabricated", "ledger")):
        cands.append("otb_double_ledger_glitch")
    if any(w in low for w in ("footnote", "10-k", "clause", "disclosed", "filing", "loupe", "bvi")):
        cands.append("otb_3d_document_loupe")
    if any(w in low for w in ("shell", "cascade", "hop", "delaware", "panama", "holding", "trust")):
        cands.append("otb_shell_web_cascade")
    if any(w in low for w in ("waterfall", "raised", "vanished", "fees", "loans", "left over", "spent")):
        cands.append("otb_waterfall_vanish_chart")
    if any(w in low for w in ("return", "18%", "promised", "collapse", "audit day", "ponzi", "crash")):
        cands.append("otb_ponzi_collapse_ecg")
    if any(w in low for w in ("indictment", "count", "fraud", "conspiracy", "years", "prison", "sentenced")):
        cands.append("otb_kinetic_indictment_wall")
    if any(w in low for w in ("seized", "frozen", "forfeiture", "jet", "penthouse", "vault", "assets")):
        cands.append("otb_seized_forfeiture_grid")
    if any(w in low for w in ("principals", "corkboard", "signer", "director", "partner", "trail")):
        cands.append("otb_corkboard_red_string")
    if any(w in low for w in ("sealed", "redacted", "doj", "missing", "exhibit", "Noir Telemetry Demo")):
        cands.append("otb_redacted_case_slam")

    kin_pool = list(OTB_KINETIC_MOTION)
    ev_pool = [t for t in OTB_EVIDENCE_BEATS if t != "otb_case_closed_finale"]
    sk = (cut_idx * 2) % len(kin_pool)
    se = (cut_idx * 3) % len(ev_pool)
    if prefer_evidence:
        cands.extend(ev_pool[se:] + ev_pool[:se] + kin_pool[sk:] + kin_pool[:sk])
    else:
        cands.extend(kin_pool[sk:] + kin_pool[:sk] + ev_pool[se:] + ev_pool[:se])

    for c in cands:
        if c not in recent_6 and c != last_tmpl and not (last_fam == "chart" and otb_template_family(c) == "chart"):
            return c
    for fb in ("otb_shell_web_cascade", "otb_waterfall_vanish_chart", "otb_corkboard_red_string", "otb_kinetic_indictment_wall", "otb_seized_forfeiture_grid", "archival_photo_zoom"):
        if fb not in recent_6 and fb != last_tmpl:
            return fb
    return "otb_shell_web_cascade" if last_tmpl != "otb_shell_web_cascade" else "archival_photo_zoom"


def expand_otb_v3_subbeats(scenes: list[dict], beat_durs: list[float], split_clauses_fn, derive_headline_fn, fit_fn, fps: int = 24) -> tuple[list[dict], list[float]]:
    motions = ("push_in", "drift_right", "pull_out", "drift_left")
    out_scenes: list[dict] = []
    out_durs: list[float] = []
    recent_tmpls: list[str] = []
    recent_fams: list[str] = []
    recent_modes: list[str] = []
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
                pick = "otb_redacted_case_slam"
            elif i == total_raw - 1 and k == len(parts) - 1 and "otb_case_closed_finale" not in recent_tmpls[-6:]:
                pick = "otb_case_closed_finale"
            else:
                pick = pick_otb_v3_template(sub_sc, txt_part, cut_counter, recent_tmpls, recent_fams, recent_modes)

            sub_sc["id"] = f"{i+1:02d}_{k+1}_{pick}"
            sub_sc["template"] = pick
            sub_sc["visual_type"] = pick
            sub_sc["mode"] = otb_template_mode(pick)
            sub_sc["motion"] = motions[cut_counter % len(motions)]
            sub_sc["xfade"] = "fadeblack" if (k == 0 and i in (total_raw // 3, (2 * total_raw) // 3)) else ("dissolve" if (cut_counter % 3 != 0) else "fade")

            recent_tmpls.append(pick)
            recent_fams.append(otb_template_family(pick))
            recent_modes.append(sub_sc["mode"])
            out_scenes.append(sub_sc)
            out_durs.append(round(f_cnt / float(fps), 6))
            cut_counter += 1

    return out_scenes, out_durs


def render_otb_v3_clip(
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
    overlay_photo: Path | None = None
    p_queries = _pick_otb_photo_queries(sc)

    if tmpl == "otb_redacted_case_slam":
        html_doc = _html_otb_redacted_case_slam(sc, vw, vh)
    elif tmpl == "otb_shell_web_cascade":
        html_doc = _html_otb_shell_web_cascade(sc, vw, vh)
    elif tmpl == "otb_double_ledger_glitch":
        html_doc = _html_otb_double_ledger_glitch(sc, vw, vh)
    elif tmpl == "otb_offshore_money_map":
        html_doc = _html_otb_offshore_money_map(sc, geo, city_coords, vw, vh)
    elif tmpl == "otb_swift_wire_ticker":
        html_doc = _html_otb_swift_wire_ticker(sc, vw, vh)
    elif tmpl == "otb_waterfall_vanish_chart":
        html_doc = _html_otb_waterfall_vanish_chart(sc, vw, vh)
    elif tmpl == "otb_3d_document_loupe":
        html_doc = _html_otb_3d_document_loupe(sc, vw, vh)
    elif tmpl == "otb_ponzi_collapse_ecg":
        html_doc = _html_otb_ponzi_collapse_ecg(sc, vw, vh)
    elif tmpl == "otb_corkboard_red_string":
        board = media_fetcher.fetch_board_photos(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="noir_telemetry_demo",
            count=4, used_urls=used_urls, used_hashes=used_hashes,
        )
        html_doc = _html_otb_corkboard_red_string(sc, board, vw, vh)
    elif tmpl == "otb_kinetic_indictment_wall":
        html_doc = _html_otb_kinetic_indictment_wall(sc, vw, vh)
    elif tmpl == "otb_seized_forfeiture_grid":
        html_doc = _html_otb_seized_forfeiture_grid(sc, vw, vh)
    elif tmpl == "otb_case_closed_finale":
        _, jpg_p = media_fetcher.fetch_documentary_image(
            p_queries, cache_dir=cache_dir, ep_dir=ep_dir, channel_key="noir_telemetry_demo",
            used_urls=used_urls, used_hashes=used_hashes, target_size=(vw, vh), darken=0.72, saturation=0.15, return_path=True,
        )
        if jpg_p:
            overlay_photo = Path(jpg_p)
        html_doc = _html_otb_case_closed_overlay(sc, vw, vh)
    else:
        raise ValueError(f"Unsupported otb_* template: {tmpl}")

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
        overlay_photo=overlay_photo,
        video_codec="h264_mf",
    )
