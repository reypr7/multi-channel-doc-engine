import sys
import os as _os_nw, subprocess as _sp, sys as _sys_nw
if _sys_nw.platform == 'win32' and not getattr(_sp.Popen, '_silent_win32_v2', False):
    _orig_popen_init = _sp.Popen.__init__
    def _silent_popen_init(self, *args, **kwargs):
        cf = kwargs.get('creationflags', 0)
        if not (cf & 0x00000010):
            kwargs['creationflags'] = cf | 0x08000000
        si = kwargs.get('startupinfo')
        if si is None:
            si = _sp.STARTUPINFO()
        si.dwFlags |= _sp.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kwargs['startupinfo'] = si
        return _orig_popen_init(self, *args, **kwargs)
    _sp.Popen.__init__ = _silent_popen_init
    _sp.Popen._silent_win32_v2 = True
    def _silent_os_system(cmd):
        return _sp.run(cmd, shell=True).returncode
    _os_nw.system = _silent_os_system

import sys as _sys, os as _os
if _sys.stdout is None:
    _sys.stdout = open(str(Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "studio_runtime.log"), 'a', encoding='utf-8', buffering=1)
if _sys.stderr is None:
    _sys.stderr = open(str(Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "studio_runtime.log"), 'a', encoding='utf-8', buffering=1)

import argparse, os, asyncio, base64, json, math, mimetypes, random, re, shutil, struct, subprocess, tempfile, time, urllib.parse, urllib.request, uuid, wave
from pathlib import Path
from playwright.async_api import async_playwright
import src.audio.audio_engine as audio_engine
from src.audio.audio_engine import synthesize_voice_wav, get_wav_duration, make_subtle_bed_and_mix


def _ckpt_ok(p, min_bytes: int = 2048) -> bool:
    try:
        pp = Path(p)
        return pp.exists() and pp.stat().st_size >= min_bytes
    except Exception:
        return False

def _wav_duration_sec(p) -> float:
    import wave, subprocess
    pp = Path(p)
    try:
        with wave.open(str(pp), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return round(frames / float(rate), 3)
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(pp)],
            text=True
        ).strip()
        return round(float(out), 3)
    except Exception:
        return 6.0

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
SEMI_AUTO = True
TPL = ROOT / "templates" / "editorial_engine.html"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) EditorialDocStudio/2.0"}

CHANNELS_PATH = ROOT / "config/demo_channels.example.json"


def load_channels() -> dict:
    if CHANNELS_PATH.exists():
        try:
            data = json.loads(CHANNELS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
        except Exception as exc:
            print(f"[CHANNELS WARN] Failed to read channels.json: {exc}", flush=True)
    return {
        "archival_demo": {"name": "Archival Atlas Demo", "language": "en", "voice": "qwen3:Serena", "tts_chain": ["qwen3", "deepgram"]},
        "noir_telemetry_demo": {"name": "Noir Telemetry Demo", "language": "en", "voice": "qwen3:Ryan", "tts_chain": ["qwen3", "deepgram"]},
    }


CHANNELS = load_channels()


def ensure_hybrid_voice():
    """Legacy no-op kept for compatibility; heavy local PyTorch/Kokoro voices are disabled."""
    return None

def load_keys():
    data = json.loads((ROOT / "api_keys.json").read_text(encoding="utf-8"))
    raw = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
    return [k if isinstance(k, str) else (k.get("key") or k.get("api_key")) for k in raw if k]

def discover_models(key):
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={key}"
    with urllib.request.urlopen(url, timeout=20) as r:
        items = json.loads(r.read().decode("utf-8")).get("models", [])
    bad = ("embedding", "image", "tts", "audio", "veo", "aqa", "robotics", "omni", "live", "translate", "decision", "computer-use", "carbon", "neon", "pro", "customtools", "2.5", "2.0", "1.5")
    valid = [m["name"].replace("models/", "") for m in items
             if "generateContent" in m.get("supportedGenerationMethods", [])
             and "gemini" in m["name"].lower() and not any(b in m["name"].lower() for b in bad)]
    def rank(name: str):
        n = name.lower()
        if "carbon" in n:   return (0, n)
        if "neon" in n:     return (1, n)
        if "hydrogen" in n: return (2, n)
        if "pro" in n and "lite" not in n: return (3, n)
        if "flash" in n and "lite" not in n: return (4, n)
        return (5, n)
    valid.sort(key=rank)
    return valid[:6]



# --- PATCHED MULTI-KEY MODEL DISCOVERY & RESILIENT GEMINI CALLER ---
def _rank_active_gemini_models(raw_models: list[str]) -> list[str]:
    preferred = [
        "gemini-4-helium",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3-flash-preview",
        "gemini-flash-latest",
    ]
    bad = (
        "embedding", "embed", "tts", "live", "transcribe", "image", "omni",
        "robotics", "aqa", "imagen", "veo", "gemma", "argon", "carbon",
        "neon", "pro", "computer-use", "customtools", "deep-research",
        "nano", "banana", "lyria", "dialog", "2.0", "1.5",
    )
    cleaned = [
        m.replace("models/", "") for m in raw_models
        if "gemini" in m.lower() and not any(b in m.lower() for b in bad)
    ]
    out = [m for m in preferred if m in cleaned]
    for m in cleaned:
        if m not in out:
            out.append(m)
    if not out:
        out = preferred[:]
    return out

_orig_discover_models = discover_models
def discover_models(first_key: str = "") -> list[str]:
    all_keys = ([first_key] if first_key else []) + [k for k in load_keys() if k != first_key]
    for k in all_keys:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models?key={k}"
            with urllib.request.urlopen(url, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                names = [
                    m["name"].replace("models/", "")
                    for m in data.get("models", [])
                    if "generateContent" in m.get("supportedGenerationMethods", [])
                ]
                if names:
                    return _rank_active_gemini_models(names)
        except Exception:
            continue
    return _rank_active_gemini_models([])

_GEMINI_KEY_IDX = 0

def call_gemini_json(prompt, keys, models):
    global _GEMINI_KEY_IDX
    for model in models:
        err_503 = 0
        err_429 = 0
        for _ in range(len(keys)):
            idx = _GEMINI_KEY_IDX
            key = keys[idx % len(keys)]
            _GEMINI_KEY_IDX += 1
            idx += 1
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            payload = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.50, "maxOutputTokens": 32768, "responseMimeType": "application/json"}
            }).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            print(f"  [API] Storyboard -> {model} (key #{(idx-1)%len(keys)+1})...", flush=True)
            try:
                with urllib.request.urlopen(req, timeout=65) as resp:
                    _raw_resp = json.loads(resp.read().decode("utf-8"))
                    _parts = ((_raw_resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    _non_thought = [pt.get("text", "") for pt in _parts if isinstance(pt, dict) and not pt.get("thought") and pt.get("text")]
                    txt = ("\n".join(_non_thought) if _non_thought else "".join(pt.get("text", "") for pt in _parts if isinstance(pt, dict))).strip()
                    m = re.search(r"```(?:json)?\s*(.*?)```", txt, flags=re.DOTALL | re.IGNORECASE)
                    _parsed = json.loads(m.group(1).strip() if m else txt)
                    if isinstance(_parsed, list):
                        if len(_parsed) == 1 and isinstance(_parsed[0], dict):
                            _parsed = _parsed[0]
                        elif _parsed and all(isinstance(x, dict) for x in _parsed) and any(
                            ("narration" in x or "template" in x or "headline" in x) for x in _parsed
                        ):
                            _parsed = {"scenes": _parsed}
                    return _parsed
            except Exception as e:
                msg = str(e)
                print(f"  [RETRY] {msg}", flush=True)
                if "404" in msg:
                    break
                if "429" in msg:
                    err_429 += 1
                    if err_429 >= 4:
                        break
                low_m = msg.lower()
                if any(tok in low_m for tok in ("503", "504", "unavailable", "high demand", "deadline", "timed out", "timeout", "overloaded")):
                    err_503 += 1
                    if err_503 >= 2:
                        break
                time.sleep(0.8)
    raise RuntimeError(f"All Gemini keys/models failed ({len(load_keys())} keys tested). Check key quota/billing or run key check.")


# --- STAGE MILESTONE ALERTS + HTML SCRIPT PREVIEW + 60S AUTO-CONTINUE GATE ---
_STAGE_TIMERS = {"start": time.time(), "s1": time.time(), "s2": 0.0, "s3": 0.0}

def _tg_creds():
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "0").strip()
    if tok and cid:
        try:
            return tok, int(cid)
        except ValueError:
            pass
    try:
        cfg = json.loads((Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "secrets/telegram_config.local.json").read_text(encoding="utf-8"))
        return str(cfg.get("bot_token") or ""), int(cfg.get("chat_id") or 0)
    except Exception:
        return "", 0

def _tg_send_text(text: str, reply_markup: dict | None = None):
    tok, cid = _tg_creds()
    if not tok or not cid:
        return
    try:
        payload_obj = {"chat_id": cid, "text": text}
        if reply_markup:
            payload_obj["reply_markup"] = reply_markup
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            data=json.dumps(payload_obj).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=20)
    except Exception as _e:
        print(f"[TG MILESTONE NOTE] {_e}", flush=True)

def _tg_send_doc(file_path: Path, caption: str = "", reply_markup: dict | None = None):
    tok, cid = _tg_creds()
    if not tok or not cid or not file_path.exists():
        return
    try:
        boundary = f"----CodexBoundary{int(time.time()*1000)}"
        parts = []
        fields = {"chat_id": str(cid), "caption": caption[:1000]}
        if reply_markup:
            fields["reply_markup"] = json.dumps(reply_markup)
        for k, v in fields.items():
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
            )
        file_bytes = file_path.read_bytes()
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{file_path.name}\"\r\nContent-Type: text/html\r\n\r\n".encode("utf-8")
            + file_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{tok}/sendDocument",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=30)
    except Exception as _e:
        print(f"[TG DOC NOTE] {_e}", flush=True)

def _fmt_eta_ist(rem_sec: float) -> tuple[str, str]:
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    ist = _tz(_td(hours=5, minutes=30))
    rem_sec = max(0, int(round(rem_sec)))
    m, s = divmod(rem_sec, 60)
    h, m = divmod(m, 60)
    dur_str = f"{h}h {m:02d}m" if h > 0 else f"{m}m {s:02d}s"
    eta_str = _dt.fromtimestamp(time.time() + rem_sec, ist).strftime("%I:%M %p IST")
    return dur_str, eta_str

def _build_script_html(ep_dir: Path) -> tuple[Path | None, int, int]:
    import html
    sb_file = ep_dir / "storyboard.json"
    if not sb_file.exists():
        return None, 0, 0
    try:
        raw = json.loads(sb_file.read_text(encoding="utf-8"))
    except Exception:
        return None, 0, 0
    scenes = raw.get("scenes") if isinstance(raw, dict) else raw
    if not isinstance(scenes, list):
        return None, 0, 0
    title = str((raw.get("title") if isinstance(raw, dict) else "") or ep_dir.name)
    total_words = 0
    cards = []
    for idx, sc in enumerate(scenes, 1):
        if not isinstance(sc, dict):
            continue
        mod = html.escape(str(sc.get("module") or "scene"))
        sc_title = html.escape(str(sc.get("title") or sc.get("kicker") or f"Scene {idx}"))
        narr = str(sc.get("narration") or sc.get("text") or "").strip()
        total_words += len(narr.split())
        cards.append(
            f"<div class='card'><div class='meta'>#{idx:02d} • {mod.upper()}</div>"
            f"<h3>{sc_title}</h3><p>{html.escape(narr)}</p></div>"
        )
    out_html = ep_dir / f"script_preview_{ep_dir.name[:28]}.html"
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;max-width:760px;margin:0 auto;padding:18px;line-height:1.55}"
        "h1{font-size:1.35rem;color:#38bdf8;margin-bottom:4px}.sub{color:#94a3b8;font-size:.9rem;margin-bottom:18px}"
        ".card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px 14px;margin-bottom:10px}"
        ".meta{font-size:.75rem;color:#38bdf8;font-weight:700;letter-spacing:.04em}h3{margin:4px 0 6px;font-size:1rem;color:#f8fafc}"
        "p{margin:0;color:#cbd5e1;font-size:.95rem}</style></head><body>"
        f"<h1>{html.escape(title)}</h1>"
        f"<div class='sub'>{len(scenes)} Scenes • ~{total_words} Words • Auto-starts in 60s</div>"
        + "".join(cards)
        + "</body></html>"
    )
    out_html.write_text(doc, encoding="utf-8")
    return out_html, len(scenes), total_words

def _on_stage_transition(stage_starting: int, ep_dir_hint=None):
    now = time.time()
    ep_dir = Path(str(ep_dir_hint)) if ep_dir_hint else None
    if not ep_dir or not ep_dir.exists():
        eps = sorted([p for p in (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "episodes").glob("*") if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
        ep_dir = eps[0] if eps else Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))

    if stage_starting == 2:
        # Stage 1 (AI Storyboard) just completed
        s1_dur = max(1.0, now - _STAGE_TIMERS.get("start", now))
        _STAGE_TIMERS["s2"] = now
        if os.environ.get("SCRIPT_APPROVED") == "1":
            print("[GATE] Script already approved via Script-First Gate — starting Stage 2.", flush=True)
            return
        html_path, n_scenes, n_words = _build_script_html(ep_dir)
        n_scenes = n_scenes or 38
        rem_sec = n_scenes * 6.5 + n_scenes * 18.0 + 75.0
        dur_str, eta_str = _fmt_eta_ist(rem_sec)
        gate_file = (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "script_gate.json")
        if gate_file.exists():
            gate_file.unlink(missing_ok=True)
        kb = {
            "inline_keyboard": [[
                {"text": "▶️ Start Voice & Render Now", "callback_data": "script_approve_now"},
                {"text": "🛑 Cancel Build", "callback_data": "script_cancel_build"},
            ]]
        }
        summary = (
            f"✅ [1/4] AI Storyboard Completed ({int(s1_dur)}s)\n"
            f"📝 {n_scenes} scenes • ~{n_words} words\n"
            f"⏳ Est. Remaining (Stages 2–4): ~{dur_str} (Finish ~{eta_str})\n\n"
            f"📄 Script preview attached below. Review window open for 60s — tap Start Now or it will auto-start automatically."
        )
        if html_path and html_path.exists():
            _tg_send_doc(html_path, summary, reply_markup=kb)
        else:
            _tg_send_text(summary, reply_markup=kb)

        print("[GATE] Waiting up to 60s for script review (auto-starting after 60s)...", flush=True)
        deadline = time.time() + 60.0
        while time.time() < deadline:
            if gate_file.exists():
                try:
                    gd = json.loads(gate_file.read_text(encoding="utf-8"))
                    act = gd.get("action")
                    if act == "approve":
                        print("[GATE] User approved script early — starting Stage 2 now.", flush=True)
                        return
                    if act == "cancel":
                        raise RuntimeError("Build cancelled by user during 60s script review.")
                except RuntimeError:
                    raise
                except Exception:
                    pass
            time.sleep(1.0)
        print("[GATE] 60s review window finished — auto-starting Stage 2.", flush=True)
        _tg_send_text("⏱️ 60s script review window complete — auto-starting [2/4] Kokoro Voiceover now...")

    elif stage_starting == 3:
        # Stage 2 (Kokoro Voiceover) just completed
        s2_dur = max(1.0, now - (_STAGE_TIMERS.get("s2") or now))
        _STAGE_TIMERS["s3"] = now
        _, n_scenes, _ = _build_script_html(ep_dir)
        n_scenes = n_scenes or 38
        rem_sec = n_scenes * 18.0 + 75.0
        dur_str, eta_str = _fmt_eta_ist(rem_sec)
        _tg_send_text(
            f"✅ [2/4] Cloud Voiceover Completed ({int(s2_dur // 60)}m {int(s2_dur % 60)}s)\n"
            f"🎬 Starting [3/4] Visuals & Motion ({n_scenes} clips)...\n"
            f"⏳ Est. Remaining: ~{dur_str} (Finish ~{eta_str})"
        )

    elif stage_starting == 4:
        # Stage 3 (Visuals & Motion) just completed
        s3_dur = max(1.0, now - (_STAGE_TIMERS.get("s3") or now))
        dur_str, eta_str = _fmt_eta_ist(75.0)
        _tg_send_text(
            f"✅ [3/4] Visuals & Motion Completed ({int(s3_dur // 60)}m {int(s3_dur % 60)}s)\n"
            f"🎞️ Starting [4/4] Final Cut, QA & 3 Google Flow Thumbnails...\n"
            f"⏳ Est. Remaining: ~{dur_str} (Finish ~{eta_str})"
        )


def fetch_entity_image(query: str, domain: str, entity_type: str, out_path: Path) -> str:
    if out_path.exists() and out_path.stat().st_size > 1200:
        return out_path.as_uri()
    if entity_type == "logo" and domain:
        try:
            u = f"https://www.google.com/s2/favicons?domain={urllib.parse.quote(domain)}&sz=256"
            with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=12) as r:
                data = r.read()
                if len(data) > 1500:
                    out_path.write_bytes(data)
                    print(f"  [ASSET] Logo fetched ({domain})", flush=True)
                    return out_path.as_uri()
        except Exception:
            pass
    if query:
        try:
            s_url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={urllib.parse.quote(query)}&limit=1&format=json"
            with urllib.request.urlopen(urllib.request.Request(s_url, headers=UA), timeout=12) as r:
                hits = json.loads(r.read().decode("utf-8"))[1]
            title = hits[0] if hits else query
            sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title.replace(' ', '_'))}"
            with urllib.request.urlopen(urllib.request.Request(sum_url, headers=UA), timeout=12) as r:
                meta = json.loads(r.read().decode("utf-8"))
            img_u = (meta.get("originalimage") or {}).get("source") or (meta.get("thumbnail") or {}).get("source")
            if img_u:
                with urllib.request.urlopen(urllib.request.Request(img_u, headers=UA), timeout=15) as r:
                    data = r.read()
                    if len(data) > 2000:
                        out_path.write_bytes(data)
                        print(f"  [ASSET] Portrait/Media fetched ({title})", flush=True)
                        return out_path.as_uri()
        except Exception as e:
            print(f"  [ASSET SKIP] {query}: {e}", flush=True)
    return ""

def clean_sub(s):
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", str(s or "").strip())

def sanitize_scene(sc, channel_key, idx=0):
    sc = dict(sc)
    narr = re.sub(r"[*_`#]", "", str(sc.get("narration") or "")).strip()
    sc["narration"] = narr
    sc["subtitle"] = clean_sub(sc.get("subtitle") or narr)

    # Normalize common LLM title/heading aliases so NO card ever renders blank
    title = (sc.get("title") or sc.get("heading") or sc.get("headline") or sc.get("chapter_label") or "").strip()
    if not title:
        words = [w for w in narr.split() if len(w) > 1]
        title = " ".join(words[:6]).rstrip(".,;:")
    sc["title"] = title

    m = (sc.get("module") or "hook").strip()
    if channel_key == "archival_demo" and m in ("terminal_sim", "web_walkthrough"):
        m = "stat_grid"
    sc["module"] = m

    if m == "hook":
        if "<em>" not in sc["title"]:
            tw = sc["title"].split()
            if len(tw) >= 3:
                tw[-2] = f"<em>{tw[-2]}"
                tw[-1] = f"{tw[-1]}</em>"
                sc["title"] = " ".join(tw)
        sc["body"] = (sc.get("body") or sc.get("subhead") or sc.get("description") or narr).strip()

    elif m == "chapter":
        sc["kicker"] = sc.get("kicker") or f"PART 0{max(1, idx // 3 + 1)}"
        sc["title"] = (sc.get("chapter_label") or sc.get("title") or "The Next Breakthrough").strip()

    elif m == "stat_grid":
        raw_cards = sc.get("cards") or sc.get("stats") or sc.get("metrics") or sc.get("items") or []
        cards = []
        for c in raw_cards:
            if isinstance(c, dict):
                v = str(c.get("value") or c.get("num") or c.get("stat") or "").strip()
                l = str(c.get("label") or c.get("text") or c.get("desc") or "").strip()
                if v or l:
                    cards.append({"value": v or "KEY", "label": l or title, "alert": bool(c.get("alert", False))})
        while len(cards) < 3:
            cards.append({"value": ["100%", "0 FEES", "LOCAL"][len(cards)], "label": narr[:54], "alert": len(cards) == 2})
        sc["cards"] = cards[:3]

    elif m == "flow":
        raw_nodes = sc.get("nodes") or sc.get("steps") or sc.get("stages") or []
        nodes = []
        for n in raw_nodes:
            if isinstance(n, dict):
                nodes.append({"title": str(n.get("title") or n.get("name") or "Stage"), "sub": str(n.get("sub") or n.get("desc") or ""), "highlight": bool(n.get("highlight", False))})
            elif isinstance(n, str):
                nodes.append({"title": n[:26], "sub": "", "highlight": False})
        if len(nodes) < 3:
            nodes = [
                {"title": "Download Runtime", "sub": "Lightweight local engine"},
                {"title": "4-Bit Weights", "sub": "Fits in standard laptop RAM", "highlight": True},
                {"title": "Local Inference", "sub": "Offline execution at 40+ tok/s"},
                {"title": "Zero API Cost", "sub": "100% private on-device", "highlight": True},
            ]
        sc["nodes"] = nodes[:4]

    elif m == "split":
        sc["leftTitle"] = sc.get("leftTitle") or "Cloud Subscriptions"
        sc["rightTitle"] = sc.get("rightTitle") or "Local Execution"
        if not sc.get("leftItems"):
            sc["leftItems"] = ["Recurring monthly fees", "Strict rate limits & queues", "Data sent to external servers"]
        if not sc.get("rightItems"):
            sc["rightItems"] = ["$0 per token forever", "Unlimited 24/7 automation", "100% private offline control"]

    elif m == "web_walkthrough":
        u = str(sc.get("url") or "").strip()
        if not u.startswith("http"):
            low = (title + " " + narr).lower()
            if "lm studio" in low or "lmstudio" in low:
                u = "https://lmstudio.ai"
            elif "llama.cpp" in low or "gerganov" in low:
                u = "https://github.com/ggerganov/llama.cpp"
            elif "hugging" in low:
                u = "https://huggingface.co/models"
            else:
                u = "https://github.com/ollama/ollama"
        sc["url"] = u
        if not sc.get("steps"):
            sc["steps"] = ["Open the official project page", "Grab the lightweight desktop release", "Run models offline with zero API keys"]

    elif m == "terminal_sim":
        sc["command"] = sc.get("command") or "$ ollama run deepseek-r1:8b"
        sc["doneLine"] = sc.get("doneLine") or "Model loaded in RAM — 44.8 tokens/sec offline"
        if not sc.get("metrics"):
            sc["metrics"] = [
                {"label": "MEMORY", "value": "4.7 GB"},
                {"label": "SPEED", "value": "44.8 tok/s"},
                {"label": "CLOUD COST", "value": "$0.00"}
            ]

    elif m == "quote":
        h = str(sc.get("html") or title or narr)
        if "id='hl1'" not in h and 'id="hl1"' not in h:
            words = h.split()
            if len(words) > 6:
                h = " ".join(words[:3]) + " <span class='hl' id='hl1'>" + " ".join(words[3:7]) + "</span> " + " ".join(words[7:])
        sc["html"] = h

    elif m == "chart":
        pts = [float(x) for x in (sc.get("points") or [25, 48, 72, 54, 88]) if str(x).replace(".","",1).replace("-","",1).isdigit()]
        if len(pts) < 3: pts = [20, 48, 76, 88, 96]
        sc["points"] = pts
        if not sc.get("labels") or len(sc["labels"]) != len(pts):
            sc["labels"] = [f"202{i+2}" for i in range(len(pts))]
    return sc

def build_rich_sfx_wav(out_wav: Path, total_dur: float, scenes: list[dict], is_tech: bool):
    """
    Discrete Spot-Foley Sound Engine (Zero Continuous Bed / Zero Hum):
    - Pure digital silence (0.0 samples, < -80 dBFS) between short discrete foley hits.
    - Subtle shutter, paper rustle, marker swipe, mechanical key clicks, mouse click, and cut whoosh/boom.
    """
    import numpy as _np
    sr = 44100
    n_samples = max(sr, int(math.ceil(total_dur * sr)))
    left = _np.zeros(n_samples, dtype=_np.float32)
    right = _np.zeros(n_samples, dtype=_np.float32)

    rng = _np.random.default_rng(2026)

    def _mix(t0: float, sig_l: _np.ndarray, sig_r: _np.ndarray | None = None):
        s0 = int(t0 * sr)
        if s0 >= n_samples or s0 + len(sig_l) <= 0:
            return
        a = max(0, s0)
        b = min(n_samples, s0 + len(sig_l))
        sa = a - s0
        sb = sa + (b - a)
        left[a:b] += sig_l[sa:sb]
        right[a:b] += (sig_l if sig_r is None else sig_r)[sa:sb]

    def add_soft_whoosh(t0: float, gain: float = 0.28, dur: float = 0.24):
        ns = int(dur * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        noise = rng.uniform(-1.0, 1.0, ns).astype(_np.float32)
        k = _np.exp(-_np.arange(32, dtype=_np.float32) / 8.0)
        k /= k.sum()
        lp = _np.convolve(noise, k, mode="same")
        env = _np.sin(_np.clip(t / dur, 0.0, 1.0) * _np.pi) * _np.exp(-t * 4.8)
        f_sw = (155.0 if is_tech else 120.0) * _np.exp(-t * 11.0) + 46.0
        tone = _np.sin(_np.cumsum(2.0 * _np.pi * f_sw / sr)) * _np.exp(-t * 14.0)
        sig = (lp * env * 1.1 + tone * 0.25) * gain
        _mix(t0, sig * 0.96, sig * 1.04)

    def add_boom(t0: float, gain: float = 0.48, dur: float = 0.52):
        ns = int(dur * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        f = 90.0 * _np.exp(-t * 6.5) + 34.0
        body = _np.sin(_np.cumsum(2.0 * _np.pi * f / sr)) * _np.exp(-t * 5.2)
        punch = _np.sin(2.0 * _np.pi * 140.0 * t) * _np.exp(-t * 36.0) * 0.35
        sig = (body + punch) * gain
        _mix(t0, sig, sig)

    def add_soft_tick(t0: float, pitch: float = 1120.0, gain: float = 0.18):
        ns = int(0.036 * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        sig = (_np.sin(2.0 * _np.pi * pitch * t) * 0.65 + _np.sin(2.0 * _np.pi * (pitch * 0.5) * t) * 0.35) * _np.exp(-t * 95.0) * gain
        _mix(t0, sig, sig)

    def add_shutter_click(t0: float, gain: float = 0.22):
        ns = int(0.055 * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        snap1 = rng.uniform(-1.0, 1.0, ns).astype(_np.float32) * _np.exp(-t * 160.0)
        snap2 = _np.sin(2.0 * _np.pi * 1850.0 * t) * _np.exp(-t * 140.0) * 0.45
        s2_shift = int(0.024 * sr)
        sig = (snap1 * 0.65 + snap2) * gain
        _mix(t0, sig, sig)
        if s2_shift < ns:
            _mix(t0 + 0.024, sig[:ns - s2_shift] * 0.65, sig[:ns - s2_shift] * 0.65)

    def add_paper_rustle(t0: float, dur: float = 0.18, gain: float = 0.20):
        ns = int(dur * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        noise = rng.uniform(-1.0, 1.0, ns).astype(_np.float32)
        k1 = _np.exp(-_np.arange(8, dtype=_np.float32) / 2.0); k1 /= k1.sum()
        k2 = _np.exp(-_np.arange(22, dtype=_np.float32) / 6.0); k2 /= k2.sum()
        hp = _np.convolve(noise, k1, mode="same") - _np.convolve(noise, k2, mode="same")
        env = _np.sin(_np.clip(t / dur, 0.0, 1.0) * _np.pi) * (0.7 + 0.3 * _np.sin(2.0 * _np.pi * 24.0 * t))
        sig = hp * env * gain * 1.9
        _mix(t0, sig * 1.04, sig * 0.96)

    def add_key_burst(t0: float, count: int = 8, gain: float = 0.14):
        for ki in range(count):
            pitch = 980.0 + float(rng.integers(-130, 170))
            add_soft_tick(t0 + ki * 0.085, pitch=pitch, gain=gain)

    def add_mouse_click(t0: float, gain: float = 0.20):
        add_soft_tick(t0, pitch=1520.0, gain=gain)
        add_soft_tick(t0 + 0.032, pitch=990.0, gain=gain * 0.72)

    def add_marker_swipe(t0: float, dur: float = 0.22, gain: float = 0.22):
        ns = int(dur * sr)
        t = _np.arange(ns, dtype=_np.float32) / sr
        noise = rng.uniform(-1.0, 1.0, ns).astype(_np.float32)
        k_lo = _np.exp(-_np.arange(16, dtype=_np.float32) / 3.5); k_lo /= k_lo.sum()
        k_hi = _np.exp(-_np.arange(44, dtype=_np.float32) / 11.0); k_hi /= k_hi.sum()
        bp = _np.convolve(noise, k_lo, mode="same") - _np.convolve(noise, k_hi, mode="same")
        env = _np.sin(_np.clip(t / dur, 0.0, 1.0) * _np.pi)
        sig = bp * env * gain * 1.8
        _mix(t0, sig * 1.03, sig * 0.97)

    for i, sc in enumerate(scenes):
        st = float(sc.get("start", 0.0))
        m = str(sc.get("visual_type") or sc.get("module") or sc.get("template") or "hook").lower()
        dur = float(sc.get("dur") or sc.get("duration") or 0.0)
        if dur <= 0.1:
            dur = (float(scenes[i + 1]["start"]) - st) if (i + 1 < len(scenes)) else max(2.0, total_dur - st)

        n_sub = 1 if dur <= 10.0 else (2 if dur <= 19.0 else 3)
        step = dur / float(n_sub)

        for s_idx in range(n_sub):
            t_cut = st + step * s_idx
            if s_idx == 0 and m in ("cold_open", "closing_punch", "chapter", "text_match_cut"):
                add_boom(t_cut + 0.02, gain=0.46)
                if m == "text_match_cut":
                    for fi in range(6):
                        add_shutter_click(t_cut + 0.18 + fi * 0.22, gain=0.14)
            elif i > 0 or s_idx > 0:
                add_soft_whoosh(max(0.0, t_cut - 0.04), gain=0.26 if s_idx == 0 else 0.19, dur=0.23)

            if m in ("cmd_terminal", "terminal_sim") and s_idx == 0:
                add_key_burst(t_cut + 0.22, count=8, gain=0.14)
            elif m in ("browser_ui", "browser_news", "browser_search", "browser_wiki_doc", "browser_tweet_post", "browser_social_feed"):
                if m == "browser_ui":
                    add_mouse_click(t_cut + min(1.8, step * 0.40), gain=0.21)
                else:
                    add_marker_swipe(t_cut + min(1.2, step * 0.26), dur=0.22, gain=0.20)
            elif m in ("archival_photo_zoom", "evidence_thread_board") and s_idx == 0:
                add_shutter_click(t_cut + 0.14, gain=0.20)
            elif m in ("document_highlighter", "redacted_dossier", "sec_paper_hl", "cutout_reveal"):
                add_paper_rustle(t_cut + 0.12, dur=0.18, gain=0.18)
                add_marker_swipe(t_cut + min(1.2, step * 0.28), dur=0.22, gain=0.22)
            elif m in ("pie_donut_chart", "benchmark_battle", "model_gpu_versus", "growth_curve", "odometer_stat") and s_idx == 0:
                add_soft_tick(t_cut + 0.42, pitch=1080.0, gain=0.17)
                add_soft_tick(t_cut + 0.98, pitch=1260.0, gain=0.15)
            elif m in ("pe_video_broll_badge", "pe_vintage_4x3_archive"):
                add_shutter_click(t_cut + 0.14, gain=0.22)
            elif m == "pe_grid_heatmap_500":
                for gi in range(6):
                    add_soft_tick(t_cut + 0.18 + gi * 0.28, pitch=1450.0 + gi * 70.0, gain=0.13)
            elif m in ("pe_bar_cascade_dark", "pe_candlestick_dark"):
                for bi in range(4):
                    add_soft_tick(t_cut + 0.22 + bi * 0.26, pitch=1320.0 - bi * 80.0, gain=0.16)
            elif m == "pe_filing_spotlight":
                add_paper_rustle(t_cut + 0.10, dur=0.18, gain=0.18)
                add_marker_swipe(t_cut + min(1.0, step * 0.30), dur=0.24, gain=0.22)
            elif m in ("pe_paper_line_surge", "pe_paper_pie_dial", "pe_kraft_map_pictograms"):
                add_soft_tick(t_cut + 0.32, pitch=1680.0, gain=0.16)
                add_soft_tick(t_cut + min(1.8, step * 0.52), pitch=1940.0, gain=0.17)
            elif m == "pe_divergence_split":
                add_soft_whoosh(max(0.0, t_cut + 0.05), gain=0.28, dur=0.26)
                add_soft_tick(t_cut + min(1.6, step * 0.45), pitch=1560.0, gain=0.19)
            elif m in ("pe_five_panel_strip", "pe_kinetic_verdict_flash"):
                for fi in range(5):
                    add_shutter_click(t_cut + 0.12 + fi * 0.22, gain=0.16)
                if m == "pe_kinetic_verdict_flash":
                    add_boom(t_cut + min(2.4, step * 0.55), gain=0.38)
            elif m == "nf_social_feed_zoom":
                add_soft_whoosh(t_cut + min(0.9, step * 0.18), gain=0.22, dur=0.22)
                add_mouse_click(t_cut + min(1.8, step * 0.36), gain=0.20)
                add_marker_swipe(t_cut + min(2.1, step * 0.42), dur=0.20, gain=0.18)
            elif m == "nf_interactive_prompt_ui":
                add_key_burst(t_cut + 0.35, count=10, gain=0.11)
                add_mouse_click(t_cut + min(2.35, step * 0.45), gain=0.21)
            elif m in ("nf_artificial_analysis_bars", "nf_node_architecture_canvas", "nf_three_way_split_bar"):
                for bi in range(4):
                    add_soft_tick(t_cut + 0.20 + bi * 0.22, pitch=1750.0 + bi * 95.0, gain=0.14)
            elif m in ("nf_floating_stat_modal", "nf_arxiv_paper_spotlight"):
                add_paper_rustle(t_cut + 0.12, dur=0.16, gain=0.15)
                add_marker_swipe(t_cut + min(1.1, step * 0.25), dur=0.22, gain=0.21)
            elif m == "nf_ivory_matrix_cursor":
                add_soft_whoosh(t_cut + min(0.8, step * 0.18), gain=0.19, dur=0.20)
                add_mouse_click(t_cut + min(2.2, step * 0.44), gain=0.21)
            elif m in ("nf_quota_block_card", "nf_scatter_quadrant", "nf_supply_chain_map"):
                add_soft_tick(t_cut + 0.35, pitch=1950.0, gain=0.16)
                add_mouse_click(t_cut + min(2.2, step * 0.46), gain=0.18)
            elif m in ("nf_silicon_broll_card", "nf_hardware_verdict_finale"):
                add_shutter_click(t_cut + 0.14, gain=0.20)
                if m == "nf_hardware_verdict_finale":
                    add_boom(t_cut + 0.04, gain=0.36)
            elif m == "u3_sub_bill_slash":
                add_marker_swipe(t_cut + min(0.55, step * 0.20), dur=0.22, gain=0.22)
                for si in range(4):
                    add_soft_tick(t_cut + 0.72 + si * 0.14, pitch=1640.0 - si * 110.0, gain=0.14)
            elif m in ("u3_bento_tool_overview", "u3_hardware_bento_spec", "u3_chapter_stack_summary"):
                for bi in range(4):
                    add_soft_tick(t_cut + 0.16 + bi * 0.20, pitch=1820.0 + bi * 80.0, gain=0.15)
            elif m in ("u3_paid_vs_free_duel", "u3_repo_radar_card", "u3_savings_bar_stack", "u3_supply_chain_map"):
                for di in range(3):
                    add_soft_tick(t_cut + 0.22 + di * 0.24, pitch=1700.0 + di * 90.0, gain=0.14)
                add_mouse_click(t_cut + min(1.3, step * 0.36), gain=0.19)
            elif m == "u3_app_browser_mockup":
                add_soft_whoosh(t_cut + min(0.55, step * 0.20), gain=0.20, dur=0.22)
                add_mouse_click(t_cut + min(1.15, step * 0.38), gain=0.20)
            elif m == "u3_hidden_catch_stamp":
                add_soft_tick(t_cut + 0.18, pitch=1600.0, gain=0.14)
                add_boom(t_cut + min(0.95, step * 0.32), gain=0.34)
            elif m in ("u3_desk_broll_limetag", "u3_surprising_fact_interrupt", "u3_hardware_verdict_finale"):
                add_shutter_click(t_cut + 0.14, gain=0.20)
                if m in ("u3_surprising_fact_interrupt", "u3_hardware_verdict_finale"):
                    add_boom(t_cut + 0.05, gain=0.34)
            elif m in ("cu_torn_paper_bottom_clip", "cu_parchment_walnut_desk", "cu_3d_tilted_press_spotlight", "cu_portrait_dossier_split"):
                add_paper_rustle(t_cut + 0.12, dur=0.18, gain=0.18)
                add_marker_swipe(t_cut + min(0.95, step * 0.28), dur=0.22, gain=0.21)
            elif m in ("cu_super8_film_gate", "cu_crt_vhs_broadcast", "cu_torn_polaroid_board"):
                add_shutter_click(t_cut + 0.14, gain=0.19)
                if m == "cu_torn_polaroid_board":
                    for pi in range(3):
                        add_soft_tick(t_cut + 0.22 + pi * 0.26, pitch=1180.0 + pi * 60.0, gain=0.14)
            elif m in ("cu_dark_relief_date_map", "cu_multi_nation_smuggle_map", "cu_mixed_media_smoke_collage"):
                add_soft_whoosh(t_cut + 0.06, gain=0.21, dur=0.26)
                add_soft_tick(t_cut + min(1.2, step * 0.35), pitch=1220.0, gain=0.15)
            elif m in ("cu_gold_year_ruins_plate", "cu_mystery_verdict_freeze"):
                add_shutter_click(t_cut + 0.12, gain=0.20)
                add_boom(t_cut + 0.04, gain=0.38)
            elif m in ("otb_redacted_case_slam", "otb_seized_forfeiture_grid"):
                add_paper_rustle(t_cut + 0.18, dur=0.16, gain=0.18)
                add_boom(t_cut + min(1.30, step * 0.42), gain=0.38)
            elif m in ("otb_shell_web_cascade", "otb_swift_wire_ticker", "otb_double_ledger_glitch"):
                for ti in range(4):
                    add_soft_tick(t_cut + 0.22 + ti * 0.26, pitch=1880.0 + ti * 85.0, gain=0.15)
                add_mouse_click(t_cut + min(1.25, step * 0.38), gain=0.20)
            elif m in ("otb_offshore_money_map", "otb_waterfall_vanish_chart", "otb_3d_document_loupe"):
                add_soft_whoosh(t_cut + 0.06, gain=0.22, dur=0.25)
                add_paper_rustle(t_cut + 0.32, dur=0.16, gain=0.16)
                add_soft_tick(t_cut + min(1.15, step * 0.36), pitch=1740.0, gain=0.16)
            elif m in ("otb_ponzi_collapse_ecg", "otb_kinetic_indictment_wall", "otb_case_closed_finale"):
                for ki in range(3):
                    add_soft_tick(t_cut + 0.20 + ki * 0.24, pitch=1560.0 - ki * 120.0, gain=0.16)
                add_boom(t_cut + min(1.15, step * 0.38), gain=0.40)
            elif m == "otb_corkboard_red_string":
                add_shutter_click(t_cut + 0.16, gain=0.20)
                for ci in range(3):
                    add_soft_tick(t_cut + 0.55 + ci * 0.26, pitch=1680.0, gain=0.14)

    l16 = _np.clip(_np.tanh(left) * 30500.0, -32767, 32767).astype("<i2")
    r16 = _np.clip(_np.tanh(right) * 30500.0, -32767, 32767).astype("<i2")
    stereo = _np.empty(n_samples * 2, dtype="<i2")
    stereo[0::2] = l16
    stereo[1::2] = r16
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())

def fmt_ts(sec: float) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m:02d}:{s:02d}"

async def build_workflow_pdf(browser, channel_key: str, plan: dict, scenes_out: list[dict], pdf_path: Path):
    title = (plan.get("title_ideas") or ["Complete Workflow & Command Blueprint"])[0]
    is_tech = (channel_key == "noir_telemetry_demo")
    accent = "#22D3EE" if is_tech else "#D97706"
    bg = "#070B14" if is_tech else "#FAF8F4"
    fg = "#F8FAFC" if is_tech else "#0F2547"
    card = "#0F172A" if is_tech else "#FFFFFF"

    items_html = []
    cmds, urls = [], []
    for i, sc in enumerate(scenes_out, 1):
        m = sc.get("module", "")
        if m == "chapter":
            continue
        if sc.get("command"):
            cmds.append(sc["command"])
        if sc.get("url"):
            urls.append(sc["url"])
        extra = ""
        if sc.get("command"):
            extra += f"<pre style='background:#020617;color:#38BDF8;padding:12px 16px;border-radius:10px;font-size:13px;margin-top:8px;'>{sc['command']}</pre>"
        if sc.get("url"):
            extra += f"<div style='margin-top:6px;font-size:13px;color:{accent};'>🔗 {sc['url']}</div>"
        if sc.get("steps"):
            extra += "<ul>" + "".join(f"<li>{s}</li>" for s in sc["steps"]) + "</ul>"
        if sc.get("cards"):
            extra += "<ul>" + "".join(f"<li><b>{c['value']}</b> — {c['label']}</li>" for c in sc["cards"]) + "</ul>"
        items_html.append(
            f"<div style='background:{card};border:1px solid rgba(148,163,184,0.25);border-radius:14px;padding:16px 20px;margin-bottom:14px;'>"
            f"<div style='font-size:11px;letter-spacing:2px;color:{accent};font-weight:700;'>STEP {i:02d} // {sc.get('kicker','MODULE')}</div>"
            f"<div style='font-size:18px;font-weight:700;margin:4px 0 6px;'>{re.sub(r'<[^>]+>', '', sc.get('title',''))}</div>"
            f"<div style='font-size:13.5px;line-height:1.5;opacity:0.9;'>{sc.get('narration','')}</div>{extra}</div>"
        )

    cmd_sheet = ""
    if cmds:
        cmd_sheet = (
            f"<div style='background:#020617;color:#E2E8F0;border:1.5px solid {accent};border-radius:14px;padding:18px 22px;margin-bottom:20px;'>"
            f"<div style='color:{accent};font-size:12px;letter-spacing:2px;font-weight:700;margin-bottom:8px;'>QUICK COPY-PASTE COMMANDS</div>"
            f"<pre style='font-size:13px;line-height:1.6;margin:0;'>" + "\n".join(cmds) + "</pre></div>"
        )

    doc_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
      body {{ font-family: 'Segoe UI', Arial, sans-serif; background:{bg}; color:{fg}; padding:24px; }}
      h1 {{ font-size:26px; margin-bottom:6px; }}
      .sub {{ font-size:13px; opacity:0.75; margin-bottom:20px; }}
    </style></head><body>
      <div style="font-size:12px;letter-spacing:3px;color:{accent};font-weight:700;">{CHANNELS[channel_key]['name']} // OFFICIAL WORKFLOW PDF</div>
      <h1>{title}</h1>
      <div class="sub">Complete Step-by-Step Workflow, Commands &amp; Official Links</div>
      {cmd_sheet}
      {''.join(items_html)}
    </body></html>"""

    page = await browser.new_page()
    await page.set_content(doc_html, wait_until="load")
    await page.pdf(path=str(pdf_path), format="A4", print_background=True, margin={"top": "12mm", "bottom": "12mm", "left": "12mm", "right": "12mm"})
    await page.close()
    print(f"  [PDF] Generated workflow guide -> {pdf_path.name}", flush=True)

def send_episode_to_telegram(video_path: Path, desc_path: Path, pdf_path: Path | None = None):
    if os.environ.get("SKIP_DIRECT_TG", "1") == "1":
        return
    token, chat_id = _tg_creds()
    if not token or not chat_id:
        return

    limit = 46 * 1024 * 1024
    send_file = video_path
    compressed = False
    if video_path.stat().st_size > limit:
        preview = video_path.parent / f"{video_path.stem}_tg.mp4"
        for scale, crf, ab in [("1280:720", "26", "128k"), ("960:540", "28", "96k"), ("854:480", "30", "80k")]:
            subprocess.run([
                "ffmpeg", "-y", "-i", str(video_path),
                "-vf", f"scale={scale}", "-c:v", "libx264", "-preset", "veryfast", "-crf", crf,
                "-c:a", "aac", "-b:a", ab, str(preview)
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if preview.exists() and preview.stat().st_size <= limit:
                send_file, compressed = preview, True
                break

    try:
        cap = f"✅ <b>{video_path.stem}</b>\n" + ("📱 Mobile copy sent (1080p master saved on laptop)" if compressed else "🎥 Full 1080p Master")
        boundary = f"----TGBoundary{uuid.uuid4().hex}"
        body = bytearray()
        for k, v in [("chat_id", str(chat_id)), ("caption", cap[:1020]), ("parse_mode", "HTML"), ("supports_streaming", "true")]:
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
        ctype = mimetypes.guess_type(str(send_file))[0] or "video/mp4"
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"video\"; filename=\"{send_file.name}\"\r\nContent-Type: {ctype}\r\n\r\n".encode("utf-8")
        body += send_file.read_bytes()
        body += f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendVideo",
            data=bytes(body), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            r.read()
        if pdf_path and pdf_path.exists():
            b_pdf = f"----TGDoc{uuid.uuid4().hex}"
            body_p = bytearray()
            for k, v in [("chat_id", str(chat_id)), ("caption", "📄 Complete Workflow & All Commands PDF (upload to Drive & paste link in YouTube description)")]:
                body_p += f"--{b_pdf}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
            body_p += f"--{b_pdf}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{pdf_path.name}\"\r\nContent-Type: application/pdf\r\n\r\n".encode("utf-8")
            body_p += pdf_path.read_bytes()
            body_p += f"\r\n--{b_pdf}--\r\n".encode("utf-8")
            req_p = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data=bytes(body_p), headers={"Content-Type": f"multipart/form-data; boundary={b_pdf}"}, method="POST"
            )
            with urllib.request.urlopen(req_p, timeout=90) as rp:
                rp.read()
        if desc_path.exists():
            txt = desc_path.read_text(encoding="utf-8")
            req2 = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps({"chat_id": chat_id, "text": f"<b>📋 YOUTUBE METADATA:</b>\n\n<pre>{txt[:3800]}</pre>", "parse_mode": "HTML"}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req2, timeout=35) as r2:
                r2.read()
        print("  [TELEGRAM] Sent video & metadata to @YourStudioBotPlaceholder", flush=True)
    except Exception as e:
        print(f"  [TELEGRAM WARN] {e}", flush=True)

async def render_from_plan(channel_key: str, plan: dict, ep_dir: Path, out_mp4: Path):
    t0 = time.time()
    channels_map = load_channels()
    ch = channels_map.get(channel_key, {})
    raw_scenes = [sanitize_scene(s, channel_key, i) for i, s in enumerate(plan.get("scenes", [])) if str(s.get("narration", "")).strip()]
    if len(raw_scenes) >= 2 and not any("pdf" in s["narration"].lower() for s in raw_scenes):
        term_idxs = [i for i, s in enumerate(raw_scenes) if s.get("module") == "terminal_sim" and i >= 1]
        if len(term_idxs) >= 2:
            target_idx = term_idxs[1]
        elif len(term_idxs) == 1:
            target_idx = term_idxs[0]
        else:
            target_idx = max(1, len(raw_scenes) // 2)
        callout = (
            " By the way, if you don't want to pause and copy every command manually, I've put the entire workflow and all commands into a free PDF guide linked in the description below."
            if channel_key == "noir_telemetry_demo" else
            " By the way, if you want the full data sheet, timeline, and sources from this breakdown, I've put everything into a free PDF guide linked in the description below."
        )
        raw_scenes[target_idx]["narration"] = raw_scenes[target_idx]["narration"].rstrip(".") + "." + callout
        raw_scenes[target_idx]["subtitle"] = raw_scenes[target_idx]["subtitle"] + " <b>(Free workflow &amp; commands PDF in description)</b>"
    tmp = Path(tempfile.mkdtemp(prefix="ep_v5_"))
    try:
        for idx_s, sc in enumerate(raw_scenes):
            if sc.get("module") == "profile_card":
                q = sc.get("entity_query") or sc.get("name") or ""
                dom = sc.get("domain") or ""
                etype = sc.get("entity_type") or "person"
                uri = fetch_entity_image(q, dom, etype, ep_dir / f"asset_{idx_s:02d}.img")
                if uri: sc["imgUrl"] = uri

        _on_stage_transition(2, locals().get("ep_dir") or locals().get("out_dir"))
        _tts_speed = float(ch.get("tts_speed") or ch.get("speed") or 1.0)
        print(f"[2/4] Synthesizing voiceover ({len(scenes_out or raw_scenes)} scenes @ {_tts_speed:.2f}x)...", flush=True)
        concat_files, scenes_out, chapters = [], [], [("00:00", "Introduction")]
        cursor = 0.0
        for i, sc in enumerate(raw_scenes):
            print(f"  [VOICE {i+1}/{len(raw_scenes)}] {sc['module']}", flush=True)
            clip = tmp / f"c_{i:03d}.wav"
            synthesize_voice_wav(sc["narration"], str(ch.get("voice") or "edge:en-US-AndrewNeural"), clip, speed=_tts_speed, master=True, channel_cfg=ch)
            dur = get_wav_duration(clip)
            pause = 0.18 if i < len(raw_scenes) - 1 else 0.45
            sc["start"] = round(cursor, 3)
            scenes_out.append(sc)
            if sc.get("module") == "chapter":
                chapters.append((fmt_ts(cursor), sc.get("title") or f"Part {len(chapters)}"))
            concat_files.append(clip)
            pw = tmp / f"p_{i:03d}.wav"
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", str(pause), str(pw)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            concat_files.append(pw)
            cursor += dur + pause

        total_dur = round(cursor, 2)
        lt = tmp / "concat.txt"
        lt.write_text("\n".join(f"file '{p.as_posix()}'" for p in concat_files), encoding="utf-8")
        v_wav = tmp / "voice.wav"
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lt), "-c", "copy", str(v_wav)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        subprocess.run(["ffmpeg", "-y", "-i", str(v_wav), "-c:a", "libmp3lame", "-b:a", "192k", str(ep_dir / "voiceover.mp3")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        # Master voice: subtle pitch lift + crisp presence + -13.5 LUFS broadcast loudness
        pf = ch.get("pitch", 1.03)
        v_loud = tmp / "voice_loud.wav"
        af_chain = f"asetrate=44100*{pf:.4f},aresample=44100,atempo={1.0/pf:.4f},highpass=f=85,treble=g=2.2,loudnorm=I=-13.5:TP=-1.0:LRA=7,volume=1.20,alimiter=limit=0.96"
        subprocess.run(["ffmpeg", "-y", "-i", str(v_wav), "-af", af_chain, str(v_loud)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        mixed_base = tmp / "mixed_base.m4a"
        make_subtle_bed_and_mix(v_loud, mixed_base, add_bed=True, bed_gain=0.05)
        sfx_wav = tmp / "sfx.wav"
        build_rich_sfx_wav(sfx_wav, total_dur, scenes_out, is_tech=(channel_key == "noir_telemetry_demo" or bool(ch.get("is_tech"))))
        final_audio = tmp / "final_audio.m4a"
        subprocess.run(["ffmpeg", "-y", "-i", str(mixed_base), "-i", str(sfx_wav),
                        "-filter_complex", "[0:a]volume=1.30[v];[1:a]volume=0.65[s];[v][s]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.96",
                        "-c:a", "aac", "-b:a", "192k", str(final_audio)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        desc_txt = (
            "TITLE IDEAS:\n" + "\n".join(f"- {t}" for t in plan.get("title_ideas", [])) + "\n\n"
            + "DESCRIPTION:\n" + str(plan.get("description", "")) + "\n\n"
            + "CHAPTERS:\n" + "\n".join(f"{ts} {lbl}" for ts, lbl in chapters) + "\n\n"
            + "TAGS:\n" + ", ".join(plan.get("tags", [])) + "\n"
        )
        (ep_dir / "description.txt").write_text(desc_txt, encoding="utf-8")

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            for idx_s, sc in enumerate(scenes_out):
                if sc.get("module") == "web_walkthrough" and sc.get("url"):
                    shot = ep_dir / f"walk_{idx_s:02d}.png"
                    if not shot.exists():
                        wp = await browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
                        try:
                            await wp.goto(sc["url"], wait_until="domcontentloaded", timeout=18000)
                            await wp.wait_for_timeout(1200)
                            await wp.screenshot(path=str(shot))
                            print(f"  [WEB CAPTURE] {sc['url']}", flush=True)
                        except Exception as we:
                            print(f"  [WEB SKIP] {sc['url']}: {we}", flush=True)
                        await wp.close()
                    if shot.exists() and shot.stat().st_size > 2000:
                        sc["imgUrl"] = shot.as_uri()

            cfg = {"theme": channel_key, "totalDuration": total_dur, "scenes": scenes_out}
            fps, workers = 24, 2
            total_frames = int(math.ceil(total_dur * fps))
            chunk = math.ceil(total_frames / workers)
            done_frames, last_pct = [0], [-1]
            _on_stage_transition(3, locals().get("ep_dir") or locals().get("out_dir"))
            print(f"[3/4] Rendering {total_dur/60:.1f} min ({total_frames} frames @ 24fps)...", flush=True)

            async def worker(w, fs, fe):
                seg = tmp / f"seg_{w:02d}.mp4"
                proc = subprocess.Popen(
                    ["ffmpeg", "-y", "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(fps), "-i", "-",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-crf", "18", str(seg)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                ctx = await browser.new_context(viewport={"width": 1920, "height": 1080})
                await ctx.add_init_script(f"window.VIDEO_CONFIG={json.dumps(cfg, ensure_ascii=False)};")
                page = await ctx.new_page()
                await page.goto(TPL.as_uri(), wait_until="load")
                await page.evaluate("Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 1500))])")
                cdp = await ctx.new_cdp_session(page)
                for f in range(fs, fe):
                    await page.evaluate(f"window.setTime({f / fps:.4f})")
                    snap = await cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 88})
                    proc.stdin.write(base64.b64decode(snap["data"]))
                    done_frames[0] += 1
                    pct = int(done_frames[0] * 100 / total_frames)
                    if pct >= last_pct[0] + 10:
                        last_pct[0] = (pct // 10) * 10
                        print(f"  [PROGRESS] {last_pct[0]}% ({done_frames[0]}/{total_frames}, {(time.time()-t0)/60:.1f}m)", flush=True)
                await page.close(); await ctx.close()
                proc.stdin.close(); proc.wait()
                return seg

            segs = await asyncio.gather(*[worker(w, w * chunk, min(total_frames, (w + 1) * chunk)) for w in range(workers) if w * chunk < total_frames])
            pdf_path = ep_dir / f"{out_mp4.stem}_workflow_guide.pdf"
            await build_workflow_pdf(browser, channel_key, plan, scenes_out, pdf_path)
            await browser.close()

        _on_stage_transition(4, locals().get("ep_dir") or locals().get("out_dir"))
        print("[4/4] Stitching final 1080p MP4 + pre-rendered branded outro...", flush=True)
        body_mp4 = tmp / "body_only.mp4"
        sl = tmp / "segs.txt"
        sl.write_text("\n".join(f"file '{p.as_posix()}'" for p in segs), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(sl), "-i", str(final_audio),
                        "-c:v", "copy", "-c:a", "copy", "-shortest", str(body_mp4)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        saved_outro = ROOT / "assets" / f"outro_{channel_key}.mp4"
        if saved_outro.exists():
            subprocess.run([
                "ffmpeg", "-y", "-i", str(body_mp4), "-i", str(saved_outro),
                "-filter_complex", "[0:v]fps=24,scale=1920:1080,format=yuv420p[v0];[1:v]fps=24,scale=1920:1080,format=yuv420p[v1];[0:a]aresample=44100,aformat=channel_layouts=stereo[a0];[1:a]aresample=44100,aformat=channel_layouts=stereo[a1];[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]",
                "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k", str(out_mp4)
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        else:
            shutil.copy2(body_mp4, out_mp4)

        send_episode_to_telegram(out_mp4, ep_dir / "description.txt", pdf_path)
        print(f"\n[COMPLETE in {(time.time()-t0)/60:.1f} min] -> {out_mp4}", flush=True)
        return out_mp4
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def _episode_dir_for(channel_key: str, topic: str) -> Path:
    slug_raw = re.sub(r"[^a-z0-9]+", "_", topic.lower()).strip("_")[:48] or "episode"
    return ROOT / "episodes" / f"{channel_key}_{slug_raw}"


def generate_script_stage(
    channel_key: str,
    topic: str,
    minutes: int,
    force_regenerate: bool = False,
    ep_dir_override: Path | None = None,
    max_seconds: float | None = None,
) -> dict:
    """Run deep live web research + high-retention documentary script generation before TTS/render."""
    from src.render.doc_engine_v2 import generate_documentary_storyboard as _gen_sb_v2

    ep_dir = Path(ep_dir_override) if ep_dir_override else _episode_dir_for(channel_key, topic)
    ep_dir.mkdir(parents=True, exist_ok=True)
    channels_map = load_channels()
    ch_cfg = channels_map.get(channel_key, {})
    brand = str(ch_cfg.get("name") or channel_key).upper()

    sources = []
    rs_file = ep_dir / "research_sources.json"
    if rs_file.exists() and not force_regenerate:
        try:
            sources = json.loads(rs_file.read_text(encoding="utf-8")).get("sources") or []
        except Exception:
            sources = []
    if not sources:
        try:
            from src.llm.find_topics import deep_research_topic
            sources = deep_research_topic(channel_key, topic)
            rs_file.write_text(json.dumps({"topic": topic, "channel_key": channel_key, "sources": sources}, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as _re_err:
            print(f"[RESEARCH NOTE] {_re_err}", flush=True)

    keys = load_keys()
    models = discover_models(keys[0] if keys else "")
    storyboard = _gen_sb_v2(
        channel_key,
        topic,
        int(minutes),
        call_gemini_json,
        keys,
        models,
        ep_dir,
        research_sources=sources,
        force_rerun=force_regenerate,
        max_seconds=max_seconds,
    )
    if sources and not storyboard.get("research_sources"):
        storyboard["research_sources"] = sources
    (ep_dir / "storyboard.json").write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")
    (ep_dir / "plan.json").write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")

    scenes = storyboard.get("scenes") or []
    lines = [
        f"CHANNEL: {brand} ({ch_cfg.get('handle', '')})",
        f"TITLE: {storyboard.get('title', topic)}",
        f"TARGET RUNTIME: {minutes} min | SCENES: {len(scenes)} | WORDS: {storyboard.get('word_count', 0)}",
        "",
        "=== FULL NARRATION SCRIPT ===",
        "",
    ]
    for idx_s, sc in enumerate(scenes, 1):
        lines.append(f"[{idx_s:02d}] ({sc.get('template', 'scene')}) {sc.get('headline', '')}")
        lines.append(str(sc.get("narration") or "").strip())
        lines.append("")
    if sources:
        lines.append("=== RESEARCH SOURCES ===")
        for src in sources:
            lines.append(f"- {src.get('title', '')}: {src.get('url', '')}")
        lines.append("")

    script_txt = ep_dir / "script_full.txt"
    script_txt.write_text("\n".join(lines), encoding="utf-8")
    return {
        "ep_dir": ep_dir,
        "storyboard": storyboard,
        "script_txt": script_txt,
        "sources": sources,
    }


# === LOCKED DOCUMENTARY ENGINE V2 + HUMAN STORYTELLING RUNNER ===
async def run_episode(
    channel_key: str,
    topic: str,
    minutes: int,
    visual_only: bool = False,
    max_seconds: float | None = None,
    script_file: str = "",
    out_file: str = "",
    debug_captions: bool = False,
    ep_dir_override: Path | None = None,
):
    import html as _html, math as _math, re as _re, shutil as _shutil, subprocess as _sp
    import numpy as _np
    import soundfile as _sf
    from pathlib import Path as _Path
    from playwright.sync_api import sync_playwright as _sync_pw
    from src.render.doc_engine_v2 import (
        FPS as _V2_FPS,
        PAUSE_SEC as _V2_PAUSE,
        generate_documentary_storyboard as _gen_sb_v2,
        render_synced_documentary as _render_v2,
    )

    root_dir = _Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
    channels_map = load_channels()
    ch_cfg = channels_map.get(channel_key, {})
    is_tech = (channel_key == "noir_telemetry_demo") or ("tech" in str(ch_cfg.get("niche", "")).lower())
    brand = str(ch_cfg.get("name") or channel_key).upper()
    slug_raw = _re.sub(r"[^a-z0-9]+", "_", topic.lower()).strip("_")[:48] or "episode"
    slug = f"{channel_key}_{slug_raw}"
    ep_dir = _Path(ep_dir_override) if ep_dir_override else (root_dir / "episodes" / slug)
    ep_dir.mkdir(parents=True, exist_ok=True)

    if visual_only:
        import multi_channel_hf_renderer as _mchf
        t_bench = time.time()
        print(f"[VISUAL-ONLY MODE] Channel={brand} | MaxSeconds={max_seconds or 'full'} (Skipping TTS, SFX, Mastering, Shorts, Thumbnails)", flush=True)
        res_stage1 = generate_script_stage(channel_key, topic, max(1, int(minutes)), force_regenerate=False, ep_dir_override=ep_dir, max_seconds=max_seconds)
        scenes_v = (res_stage1.get("storyboard") or {}).get("scenes") or []
        durs_v = [min(4.5, max(3.0, len(str(s.get("narration") or "").split()) / 2.6)) for s in scenes_v]
        out_silent = ep_dir / (Path(out_file).name if out_file else "visual_only_multi_channel.mp4")
        await asyncio.to_thread(
            _mchf.render_episode_with_multi_channel_hf,
            scenes=scenes_v,
            wav_durations=durs_v,
            channel_key=channel_key,
            ep_dir=ep_dir,
            out_video_mp4=out_silent,
            debug_captions=bool(debug_captions),
        )
        print(f"[VISUAL-ONLY DONE] {out_silent} in {time.time() - t_bench:.1f}s", flush=True)
        return out_silent

    wav_dir = ep_dir / "wavs"
    wav_dir.mkdir(parents=True, exist_ok=True)

    # [1/4] 5-Act Non-Repeating Storyboard + Live Research
    print(f"[1/4] Building {'60s' if max_seconds and max_seconds <= 75 else f'{minutes}-min'} V12 Multi-Channel Storyboard for {brand}...", flush=True)
    res_stage1 = generate_script_stage(channel_key, topic, int(minutes), force_regenerate=False, ep_dir_override=ep_dir, max_seconds=max_seconds)
    storyboard = res_stage1["storyboard"]

    scenes = storyboard.get("scenes") or []
    if not scenes:
        raise RuntimeError("V2 storyboard returned 0 scenes.")

    # Stage 2 Gate: Sends script_preview_*.html + 60-second review buttons to Telegram
    _on_stage_transition(2, ep_dir)
    _v_speed = float(ch_cfg.get("tts_speed") or 1.0)
    _v_spec = str(ch_cfg.get("voice") or "qwen3:Ryan")
    _pace_marker = wav_dir / ".voice_v7"
    _marker_val = f"voice={_v_spec}|speed={_v_speed:.2f}"
    if not _pace_marker.exists() or _pace_marker.read_text(encoding="utf-8", errors="ignore").strip() != _marker_val:
        for _old_w in wav_dir.glob("scene_*.wav"):
            _old_w.unlink(missing_ok=True)
        _pace_marker.write_text(_marker_val, encoding="utf-8")
    print(f"[2/4] Generating Voiceover via {_v_spec} ({len(scenes)} scenes @ {_v_speed:.2f}x)...", flush=True)

    raw_durs: list[float] = []
    beat_durs: list[float] = []
    padded_chunks: list[_np.ndarray] = []
    sr_master = 24000

    for i, sc in enumerate(scenes):
        wav_p = wav_dir / f"scene_{i:03d}.wav"
        narr = str(sc.get("narration") or sc.get("headline") or "").strip()
        if not (wav_p.exists() and wav_p.stat().st_size > 2048):
            audio_engine.synthesize_voice_wav(
                text=narr,
                voice_spec=_v_spec,
                out_wav=wav_p,
                speed=_v_speed,
                master=False,
                channel_cfg=ch_cfg,
                sample_rate=sr_master,
                channels=1,
            )
            time.sleep(0.35)
        samples, sr = _sf.read(str(wav_p), dtype="float32")
        if getattr(samples, "ndim", 1) > 1:
            samples = samples[:, 0]
        samples = _np.asarray(samples, dtype=_np.float32)
        _nz = _np.flatnonzero(_np.abs(samples) > 0.008)
        if len(_nz) > 0:
            _mg = int(0.04 * int(sr))
            samples = samples[max(0, _nz[0] - _mg):min(len(samples), _nz[-1] + _mg)]
        sr_master = int(sr)
        raw_dur = len(samples) / float(sr_master)
        # Snap beat duration to exact 1/24s frame boundary for zero audio/video drift across 10+ minutes
        beat_dur = round(_math.ceil((max(2.5, raw_dur) + _V2_PAUSE) * _V2_FPS) / _V2_FPS, 6)
        target_samples = int(round(beat_dur * sr_master))
        if len(samples) < target_samples:
            pad = _np.zeros(target_samples - len(samples), dtype=_np.float32)
            chunk = _np.concatenate([samples, pad])
        else:
            chunk = samples[:target_samples]
        padded_chunks.append(chunk)
        raw_durs.append(raw_dur)
        beat_durs.append(beat_dur)
        print(f"  [VOICE {i+1}/{len(scenes)}] {sc.get('template', 'scene')} ({beat_dur:.2f}s)", flush=True)

    voice_master = ep_dir / "voice_master.wav"
    _sf.write(str(voice_master), _np.concatenate(padded_chunks), sr_master)
    total_dur = sum(beat_durs)
    print(f"[AUDIO READY] Exact synced voice runtime: {total_dur/60:.2f} min ({total_dur:.1f}s across {len(scenes)} beats)", flush=True)

    # Chapters, Description & Ambient Tension SFX Bed
    chapters = [("00:00", "The Hidden Hook")]
    scenes_out = []
    cursor = 0.0
    for i, (sc, bd) in enumerate(zip(scenes, beat_durs)):
        if i > 0 and (i % max(4, len(scenes) // 6) == 0 or sc.get("template") == "character_dossier"):
            chapters.append((fmt_ts(cursor), sc.get("headline") or f"Beat {i+1}"))
        sc["start"] = round(cursor, 3)
        sc["end"] = round(cursor + bd, 3)
        sc["dur"] = round(bd, 3)
        scenes_out.append({
            "start": sc["start"], "end": sc["end"], "dur": bd, "duration": bd,
            "module": sc.get("template", "scene"), "visual_type": sc.get("template", "scene"),
            "title": sc.get("headline", ""), "narration": sc.get("narration", ""),
            "subtitle": sc.get("subtitle", "") or sc.get("narration", ""),
        })
        cursor += bd

    (ep_dir / "storyboard.json").write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")
    (ep_dir / "plan.json").write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")

    desc_txt = (
        f"TITLE: {storyboard.get('title', topic)}\n\n"
        f"DESCRIPTION:\n{storyboard.get('description', '')}\n\n"
        f"CHAPTERS:\n" + "\n".join(f"{ts} {lbl}" for ts, lbl in chapters) + "\n\n"
        f"TAGS: {', '.join(str(t) for t in (storyboard.get('tags') or []))}\n"
    )
    desc_file = ep_dir / "description.txt"
    desc_file.write_text(desc_txt, encoding="utf-8")

    sfx_wav = ep_dir / "sfx_bed.wav"
    has_sfx = False
    try:
        build_rich_sfx_wav(sfx_wav, total_dur, scenes_out, is_tech=is_tech)
        has_sfx = sfx_wav.exists() and sfx_wav.stat().st_size > 4096
    except Exception as _se:
        print(f"[SFX NOTE] Skipping ambient bed: {_se}", flush=True)

    # [3/4] Render 24fps Animated Documentary + Human Storytelling Visuals (Exact 1:1 Audio Sync)
    _on_stage_transition(3, ep_dir)
    print(f"[3/4] Rendering {len(scenes)} synced 24fps multi_channel HyperFrames beats (Zero Flow, Zero Watermarks)...", flush=True)
    silent_video = ep_dir / "video_v2_silent.mp4"
    # [LOCKED VISUAL VAULT GATE] Hard stop if VISUAL_VAULT is missing or altered
    import src.guards.verify_visual_vault as _vv
    _vv.verify_manifest()
    _render_v2(scenes, beat_durs, channel_key, ep_dir, silent_video, debug_captions=bool(debug_captions))

    if max_seconds is not None:
        final_out = mux_final_upload_ready(ep_dir, ep_dir / "FINAL_UPLOAD_READY.mp4")
        print(f"[60S VERIFY READY] {final_out}", flush=True)
        return final_out

    if SEMI_AUTO:
        from build_capcut_pack import build_capcut_pack
        pack_dir = build_capcut_pack(
            ep_dir=ep_dir,
            channel_key=channel_key,
            ch_cfg=ch_cfg,
            storyboard=storyboard,
            scenes_out=scenes_out,
            chapters=chapters,
        )
        print(f"[SEMI_AUTO] CAPCUT_READY pack built -> {pack_dir} (skipped mux/outro/upload)", flush=True)
        return pack_dir

    # Do NOT emit unwanted PDFs (sources_dossier.html + clickable links replace PDFs)
    out_mp4 = ep_dir / f"{slug}.mp4"
    pdf_path = ep_dir / "_no_pdf_disabled"

    # [4/4] Final Audio+Video Mix + Optional Branded Outro
    _on_stage_transition(4, ep_dir)
    print("[4/4] Mastering 1080p Documentary MP4 + Audio Sync...", flush=True)
    kw = {}
    if sys.platform == "win32":
        si = _sp.STARTUPINFO()
        si.dwFlags |= _sp.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000

    body_mp4 = ep_dir / "body_master.mp4"
    if has_sfx:
        mix_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(silent_video), "-i", str(voice_master), "-i", str(sfx_wav),
            "-filter_complex",
            f"[1:a]aresample=48000,{audio_engine.BROADCAST_FILTER}[v];"
            "[2:a]aresample=48000,volume=0.82[s];"
            "[v][s]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.96[aout]",
            "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", str(body_mp4),
        ]
    else:
        mix_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(silent_video), "-i", str(voice_master),
            "-filter_complex", "[1:a]aresample=48000,loudnorm=I=-16:TP=-1.5:LRA=11[aout]",
            "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", str(body_mp4),
        ]
    res = _sp.run(mix_cmd, stdout=_sp.DEVNULL, stderr=_sp.PIPE, **kw)
    if res.returncode != 0:
        raise RuntimeError("Final mux failed: " + res.stderr.decode("utf-8", errors="ignore")[-400:])

    saved_outro = root_dir / "assets" / f"outro_{channel_key}.mp4"
    if saved_outro.exists() and saved_outro.stat().st_size > 10_000:
        outro_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(body_mp4), "-i", str(saved_outro),
            "-filter_complex",
            f"[0:v]scale=1920:1080,fps={_V2_FPS},format=yuv420p[v0];"
            f"[1:v]scale=1920:1080,fps={_V2_FPS},format=yuv420p[v1];"
            "[0:a]aresample=48000,aformat=channel_layouts=stereo[a0];"
            "[1:a]aresample=48000,aformat=channel_layouts=stereo[a1];"
            "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]",
            "-map", "[v]", "-map", "[a]",
            "-r", str(_V2_FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-bf", "0",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_mp4),
        ]
        r2 = _sp.run(outro_cmd, stdout=_sp.DEVNULL, stderr=_sp.PIPE, **kw)
        if r2.returncode != 0:
            _shutil.copy2(body_mp4, out_mp4)
    else:
        _shutil.copy2(body_mp4, out_mp4)

    try:
        send_episode_to_telegram(out_mp4, desc_file, None)
    except Exception as _tge:
        print(f"[TG SEND NOTE] {_tge}", flush=True)
    return out_mp4


def mux_final_upload_ready(ep_dir: Path, out_mp4: Path | None = None) -> Path:
    """Muxes silent video_v2_silent.mp4 + voice_master.wav (broadcast EQ & -14 LUFS) + zero-hum spot sfx_bed.wav."""
    import subprocess as _sp
    import src.audio.audio_engine as audio_engine
    ep_dir = Path(ep_dir)
    silent_video = ep_dir / "video_v2_silent.mp4"
    voice_master = ep_dir / "voice_master.wav"
    sfx_wav = ep_dir / "sfx_bed.wav"
    if not silent_video.exists() or not voice_master.exists():
        raise FileNotFoundError(f"Missing video or voice_master in {ep_dir}")

    target_mp4 = Path(out_mp4) if out_mp4 else (ep_dir / "FINAL_UPLOAD_READY.mp4")
    target_mp4.parent.mkdir(parents=True, exist_ok=True)
    has_sfx = sfx_wav.exists() and sfx_wav.stat().st_size > 4096

    kw = {}
    if sys.platform == "win32":
        si = _sp.STARTUPINFO()
        si.dwFlags |= _sp.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000

    if has_sfx:
        fc = (
            f"[1:a]aresample=48000,{audio_engine.BROADCAST_EQ_CHAIN}[v];"
            "[2:a]aresample=48000,volume=0.82[s];"
            "[v][s]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14.0:TP=-1.8:LRA=9,alimiter=limit=0.76:level=disabled[aout]"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(silent_video), "-i", str(voice_master), "-i", str(sfx_wav),
            "-filter_complex", fc,
            "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", str(target_mp4),
        ]
    else:
        fc = f"[1:a]aresample=48000,{audio_engine.BROADCAST_FILTER}[aout]"
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(silent_video), "-i", str(voice_master),
            "-filter_complex", fc,
            "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", str(target_mp4),
        ]
    r = _sp.run(cmd, stdout=_sp.DEVNULL, stderr=_sp.PIPE, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"mux_final_upload_ready failed: {r.stderr.decode('utf-8', 'ignore')[:400]}")
    return target_mp4


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", choices=list(load_channels().keys()), required=True)
    ap.add_argument("--topic", required=True)
    ap.add_argument("--minutes", type=int, default=5)
    ap.add_argument("--visual-only", action="store_true", help="Skip Kokoro TTS, SFX, mastering, Shorts, and thumbnails")
    ap.add_argument("--debug-captions", action="store_true", help="Opt-in: burn [BEAT X/Y] debug caption bar onto visual-only renders (OFF by default)")
    ap.add_argument("--max-seconds", type=float, default=None, help="Cap visual render duration in seconds (e.g. 30)")
    ap.add_argument("--script-file", type=str, default="", help="Optional hook script JSON or text file for fast benchmark")
    ap.add_argument("--out-file", type=str, default="", help="Optional output filename in episode dir")
    ap.add_argument("--out-dir", type=str, default="", help="Optional explicit episode directory override")
    args = ap.parse_args()
    out_path = asyncio.run(
        run_episode(
            args.channel,
            args.topic,
            args.minutes,
            visual_only=args.visual_only,
            max_seconds=args.max_seconds,
            script_file=args.script_file,
            out_file=args.out_file,
            debug_captions=args.debug_captions,
            ep_dir_override=Path(args.out_dir) if args.out_dir else None,
        )
    )
    if not args.visual_only and not args.max_seconds:
        subprocess.Popen(["cmd", "/c", "start", "", str(out_path)])
