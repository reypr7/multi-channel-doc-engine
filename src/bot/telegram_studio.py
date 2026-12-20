from __future__ import annotations
import inspect, json, math, os, re, shutil, socket, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(ROOT))
CFG_PATH = ROOT / "secrets/telegram_config.local.json"
CHANNELS_PATH = ROOT / "config/demo_channels.example.json"
STATE_PATH = ROOT / "studio_v2_state.json"
STATE_TMP = ROOT / "studio_v2_state.tmp"
AUTH_DIR = ROOT / "youtube_auth"
LOCK_PORT = 47821

SHORT_MAP = {
    "archival_demo": "arch",
    "noir_telemetry_demo": "noir",
}
REV_SHORT = {v: k for k, v in SHORT_MAP.items()}

LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
_LOCK_SOCK = None
_ACTIVE_PROC: subprocess.Popen | None = None
_NO_WIN = 0x08000000 if os.name == "nt" else 0


def _load_cfg() -> tuple[str, int]:
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "0").strip()
    if tok:
        return tok, int(cid or 0)
    if CFG_PATH.exists():
        data = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        return str(data.get("bot_token", "")).strip(), int(data.get("chat_id", 0))
    return "", 0


TOKEN, OWNER_CHAT_ID = _load_cfg()


def _load_channels() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(CHANNELS_PATH.read_text(encoding="utf-8"))
        return {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("enabled", True)}
    except Exception:
        return {}


def _ch_code(ch_key: str) -> str:
    return SHORT_MAP.get(ch_key, ch_key[:4])


def _ch_from_code(code: str) -> str | None:
    if code in REV_SHORT:
        return REV_SHORT[code]
    chs = _load_channels()
    return code if code in chs else None


def _ch_name(ch_key: str) -> str:
    return str(_load_channels().get(ch_key, {}).get("name") or ch_key.replace("_", " ").title())


def _load_state() -> dict[str, Any]:
    with STATE_LOCK:
        if STATE_PATH.exists():
            try:
                return json.loads(STATE_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "selected_channel": "archival_demo",
            "short_enabled": {k: True for k in SHORT_MAP},
            "queue": [],
            "topic_cache": {},
            "active_job": None,
            "pending_review": None,
            "last_failed": None,
            "awaiting_input": None,
        }


def _save_state(mutator) -> dict[str, Any]:
    with STATE_LOCK:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
        mutator(data)
        STATE_TMP.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(str(STATE_TMP), str(STATE_PATH))
        return data


def _strip_styles(markup: Any) -> Any:
    if not isinstance(markup, dict):
        return markup
    out = dict(markup)
    if "inline_keyboard" in out:
        out["inline_keyboard"] = [
            [{k: v for k, v in b.items() if k != "style"} for b in row]
            for row in out["inline_keyboard"]
        ]
    return out


def tg_call(method: str, payload: dict[str, Any], timeout: int = 30, retry_no_style: bool = True) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        if e.code == 400 and "message is not modified" in body.lower():
            return {"ok": True, "not_modified": True}
        if e.code == 400 and retry_no_style and "style" in body.lower() and "reply_markup" in payload:
            p2 = dict(payload)
            p2["reply_markup"] = _strip_styles(payload["reply_markup"])
            return tg_call(method, p2, timeout=timeout, retry_no_style=False)
        print(f"[TG ERR {method}] HTTP {e.code}: {body[:260]}", flush=True)
        return {"ok": False, "error": body}
    except Exception as e:
        print(f"[TG ERR {method}] {e}", flush=True)
        return {"ok": False, "error": str(e)}


def tg_send_photo(photo_path: Path, caption: str, reply_markup: dict | None = None) -> dict[str, Any]:
    if not photo_path.exists() or photo_path.stat().st_size > 9_500_000:
        return tg_call("sendMessage", {"chat_id": OWNER_CHAT_ID, "text": caption[:3900], **({"reply_markup": reply_markup} if reply_markup else {})})
    boundary = f"----StudioV2{int(time.time() * 1000)}"
    parts: list[bytes] = []
    fields = {"chat_id": str(OWNER_CHAT_ID), "caption": caption[:1000]}
    if reply_markup:
        fields["reply_markup"] = json.dumps(reply_markup)
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    mime = "image/jpeg" if photo_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{photo_path.name}"\r\nContent-Type: {mime}\r\n\r\n'.encode("utf-8")
        + photo_path.read_bytes()
        + b"\r\n"
        + f"--{boundary}--\r\n".encode("utf-8")
    )
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"[TG PHOTO ERR] {e}", flush=True)
        return tg_call("sendMessage", {"chat_id": OWNER_CHAT_ID, "text": caption[:3900], **({"reply_markup": reply_markup} if reply_markup else {})})


def btn(text: str, cb: str, style: str | None = None) -> dict[str, str]:
    b = {"text": text, "callback_data": cb[:64]}
    if style in ("primary", "success", "danger"):
        b["style"] = style
    return b


def show_panel(text: str, rows: list[list[dict[str, str]]], msg_id: int | None = None) -> None:
    markup = {"inline_keyboard": rows}
    if msg_id:
        res = tg_call("editMessageText", {
            "chat_id": OWNER_CHAT_ID,
            "message_id": msg_id,
            "text": text[:3950],
            "reply_markup": markup,
        })
        if res.get("ok"):
            return
    tg_call("sendMessage", {
        "chat_id": OWNER_CHAT_ID,
        "text": text[:3950],
        "reply_markup": markup,
    })


def _free_gb() -> float:
    return shutil.disk_usage("C:\\").free / (1024 ** 3)


def _fmt_dur(minutes: float) -> str:
    m = max(0, int(round(minutes)))
    if m >= 60:
        return f"{m // 60}h {m % 60:02d}m"
    return f"{m}m"


def _bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "\u2591" * width
    filled = min(width, max(0, int(round(width * done / total))))
    return "\u2588" * filled + "\u2591" * (width - filled)


def _detect_pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            text=True, encoding="utf-8", errors="ignore", creationflags=_NO_WIN,
        )
        return str(pid) in out
    except Exception:
        return False


def _detect_external_ep() -> tuple[Path | None, str]:
    """Detects an active CLI render (e.g. run_otb_retry.py) even if started outside the bot."""
    eps = ROOT / "episodes"
    if not eps.exists():
        return None, ""
    now = time.time()
    best: tuple[float, Path] | None = None
    for d in eps.iterdir():
        if not d.is_dir():
            continue
        if (d / "FINAL_UPLOAD_READY.mp4").exists() and (d / "short_9x16_master.mp4").exists():
            continue
        latest = d.stat().st_mtime
        for sub in ("wavs", "hf_chapters", "media_cache_v2"):
            sp = d / sub
            if sp.exists():
                try:
                    latest = max(latest, sp.stat().st_mtime)
                except OSError:
                    pass
                try:
                    for item in sp.iterdir():
                        latest = max(latest, item.stat().st_mtime)
                except OSError:
                    pass
        if now - latest < 10800:  # active within last 3 hours
            if best is None or latest > best[0]:
                best = (latest, d)
    if best:
        ep = best[1]
        for ck in _load_channels():
            if ep.name.startswith(ck + "_"):
                return ep, ck
        return ep, "unknown"
    return None, ""


def _inspect_ep_progress(ep: Path, stage_hint: str = "") -> dict[str, Any]:
    sb_p = ep / "storyboard.json"
    scenes = []
    audio_sec = 0.0
    if sb_p.exists():
        try:
            sb = json.loads(sb_p.read_text(encoding="utf-8"))
            scenes = sb.get("scenes") or []
            audio_sec = sum(float(s.get("dur") or s.get("duration") or 5.2) for s in scenes)
        except Exception:
            pass
    total_beats = len(scenes) or 140
    if audio_sec <= 0:
        audio_sec = total_beats * 5.3

    wavs = [p for p in (ep / "wavs").glob("scene_*.wav") if p.stat().st_size > 2048] if (ep / "wavs").exists() else []
    photos_dir = ep / "hf_chapters" / "assets" / "photos"
    photos = list(photos_dir.glob("*")) if photos_dir.exists() else []
    est_photos = max(1, int(round(total_beats * 0.34)))

    hf_dir = ep / "hf_chapters"
    chaps_done = 0
    if hf_dir.exists():
        chap_dirs = sorted(p for p in hf_dir.glob("chap_*") if p.is_dir())
        for cd in chap_dirs:
            if any(f.stat().st_size > 100_000 for f in cd.glob("*.mp4")):
                chaps_done += 1
        top_chaps = len([f for f in hf_dir.glob("chap_*.mp4") if f.stat().st_size > 100_000])
        chaps_done = max(chaps_done, top_chaps)
    total_chaps = max(1, math.ceil(audio_sec / 52.0))

    has_silent = (ep / "video_v2_silent.mp4").exists()
    has_final = (ep / "FINAL_UPLOAD_READY.mp4").exists()
    has_short = (ep / "short_9x16_master.mp4").exists()

    # Latest file tick for stall detection
    latest = ep.stat().st_mtime
    for sub in ("wavs", "hf_chapters", "media_cache_v2"):
        sp = ep / sub
        if sp.exists():
            try:
                latest = max(latest, sp.stat().st_mtime)
                for it in sp.rglob("*"):
                    if it.is_file():
                        latest = max(latest, it.stat().st_mtime)
            except OSError:
                pass
    idle_s = max(0, int(time.time() - latest))

    # Determine exact stage + Step ETA + Full ETA till upload
    # Calibrated from real 2012 MacBook Pro i5-3210M benchmarks (8-14m vids take ~95-115m total)
    if stage_hint and ("Upload" in stage_hint or "Preflight" in stage_hint or "Packaging" in stage_hint or "Short" in stage_hint or "Mux" in stage_hint or "Auto-Repair" in stage_hint):
        stage = stage_hint
        done, total = 1, 1
        step_eta = 3.0 if "Short" in stage else 2.0
        full_eta = 5.0 if "Short" in stage else (3.0 if "Preflight" in stage else 2.0)
    elif has_final and not has_short:
        stage, done, total = "9:16 Short & Preflight", 1, 2
        step_eta, full_eta = 5.0, 7.0
    elif has_silent and not has_final:
        stage, done, total = "Muxing Final MP4", 1, 2
        step_eta, full_eta = 2.5, 10.0
    elif chaps_done > 0 or (hf_dir.exists() and any(hf_dir.glob("chap_*"))):
        stage = "Rendering Visual Chapters (HyperFrames)"
        done, total = chaps_done, total_chaps
        left = max(0, total_chaps - chaps_done)
        step_eta = left * 3.8
        full_eta = step_eta + 10.0
    elif len(wavs) >= total_beats and total_beats > 0:
        stage = "Fetching & Vision-Gating Photos"
        done, total = min(len(photos), est_photos), est_photos
        left = max(0, est_photos - len(photos))
        step_eta = max(1.0, left * 0.42)
        full_eta = step_eta + (total_chaps * 3.8) + 10.0
    elif len(wavs) > 0:
        stage = "Making Voiceover (Kokoro-82M)"
        done, total = len(wavs), total_beats
        left = max(0, total_beats - len(wavs))
        step_eta = max(0.5, left * 0.11)
        full_eta = step_eta + (est_photos * 0.42) + (total_chaps * 3.8) + 10.0
    else:
        stage = stage_hint or "Research & Writing Script"
        done, total = 0, 1
        step_eta = 3.0
        full_eta = 3.0 + (total_beats * 0.11) + (est_photos * 0.42) + (total_chaps * 3.8) + 10.0

    return {
        "stage": stage,
        "done": done,
        "total": total,
        "left": max(0, total - done),
        "step_eta": step_eta,
        "full_eta": full_eta,
        "idle_s": idle_s,
        "runtime_est_min": audio_sec / 60.0,
    }


def render_home(msg_id: int | None = None) -> None:
    st = _load_state()
    sel = st.get("selected_channel") or "archival_demo"
    aj = st.get("active_job")
    ext_ep, ext_ch = (None, "") if aj else _detect_external_ep()
    free = _free_gb()
    q_len = len(st.get("queue") or [])
    disk_icon = "\U0001F534" if free < 8 else ("\U0001F7E1" if free < 15 else "\U0001F7E2")

    if aj:
        status_line = f"\u2699\uFE0F Rendering: {_ch_name(aj['channel_key'])} ({aj.get('mode','manual').upper()})"
    elif ext_ep:
        status_line = f"\u2699\uFE0F Active CLI render: {_ch_name(ext_ch) if ext_ch != 'unknown' else ext_ep.name[:24]}"
    else:
        status_line = "\u2705 Idle — Ready to launch"

    txt = (
        "\U0001F3AC KOKORO STUDIO v2\n"
        f"Status: {status_line}\n"
        f"Selected: {_ch_name(sel)} | Queue: {q_len}\n"
        f"Disk C: {disk_icon} {free:.1f} GB free"
    )
    rows = [
        [btn("\U0001F4CA Render Status", "status", "primary"), btn("\U0001F3AC Channels", "channels")],
        [btn(f"\U0001F4CB Queue ({q_len})", "queue"), btn("\U0001F9F9 Free Disk", "clean")],
    ]
    if st.get("pending_review"):
        rows.append([btn("\U0001F5BC Pick Title & Thumb (Ready!)", "rev", "success")])
    elif st.get("last_failed") and not aj:
        rows.append([btn("\u25B6\uFE0F Resume Failed Render", "resume", "success")])
    show_panel(txt, rows, msg_id=msg_id)


def render_status(msg_id: int | None = None) -> None:
    st = _load_state()
    aj = st.get("active_job")
    free = _free_gb()
    disk_tag = f"\U0001F534 {free:.1f} GB (LOW!)" if free < 8 else f"\U0001F7E2 {free:.1f} GB"

    if aj:
        pid_ok = _detect_pid_alive(aj.get("pid"))
        ep = Path(aj["ep_dir"]) if aj.get("ep_dir") and Path(aj["ep_dir"]).exists() else None
        if ep:
            info = _inspect_ep_progress(ep, stage_hint=str(aj.get("stage") or ""))
            pct = int(round(100 * info["done"] / max(1, info["total"])))
            health = "\U0001F7E2 Active" if info["idle_s"] < 300 else ("\U0001F7E1 Slow" if info["idle_s"] < 900 else "\U0001F534 Stalled")
            txt = (
                f"\U0001F4CA RENDER STATUS — {_ch_name(aj['channel_key'])}\n"
                f"Mode: {aj.get('mode','manual').upper()} | Topic: {str(aj.get('topic',''))[:58]}\n\n"
                f"Stage: {info['stage']}\n"
                f"Progress: [{_bar(info['done'], info['total'])}] {info['done']}/{info['total']} ({pct}%)\n"
                f"Remaining: {info['left']} left in this step\n"
                f"ETA: ~{_fmt_dur(info['step_eta'])} (Full till upload: ~{_fmt_dur(info['full_eta'])})\n\n"
                f"Process: {'Running' if pid_ok else 'Exiting/Check'} | Heartbeat: {health} ({info['idle_s']}s ago)\n"
                f"Disk C: {disk_tag} | Queue: {len(st.get('queue') or [])}"
            )
        else:
            txt = (
                f"\U0001F4CA RENDER STATUS — {_ch_name(aj['channel_key'])}\n"
                f"Stage: {aj.get('stage') or 'Starting worker...'}\n"
                f"ETA: ~3m (Full till upload: ~1h 35m)\n"
                f"Disk C: {disk_tag}"
            )
        rows = [
            [btn("\U0001F504 Refresh", "status", "primary"), btn("\U0001F6D1 Stop Render", "stop", "danger")],
            [btn("\U0001F3E0 Home", "home")],
        ]
        show_panel(txt, rows, msg_id=msg_id)
        return

    # Check external CLI render (e.g. run_otb_retry.py)
    ext_ep, ext_ch = _detect_external_ep()
    if ext_ep:
        info = _inspect_ep_progress(ext_ep)
        pct = int(round(100 * info["done"] / max(1, info["total"])))
        health = "\U0001F7E2 Active" if info["idle_s"] < 300 else ("\U0001F7E1 Slow" if info["idle_s"] < 900 else "\U0001F534 Idle/Check")
        txt = (
            f"\U0001F4CA RENDER STATUS (CLI) — {_ch_name(ext_ch) if ext_ch != 'unknown' else ext_ep.name[:24]}\n"
            f"Folder: {ext_ep.name[:44]}\n\n"
            f"Stage: {info['stage']}\n"
            f"Progress: [{_bar(info['done'], info['total'])}] {info['done']}/{info['total']} ({pct}%)\n"
            f"Remaining: {info['left']} left in this step\n"
            f"ETA: ~{_fmt_dur(info['step_eta'])} (Full till upload: ~{_fmt_dur(info['full_eta'])})\n\n"
            f"Last tick: {health} ({info['idle_s']}s ago) | Disk C: {disk_tag}"
        )
        show_panel(txt, [[btn("\U0001F504 Refresh", "status", "primary"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        return

    lf = st.get("last_failed")
    pr = st.get("pending_review")
    extra = ""
    rows = [[btn("\U0001F504 Refresh", "status"), btn("\U0001F3AC Start Channel", "channels", "primary")]]
    if pr:
        extra = f"\n\n\U0001F5BC Review waiting: {_ch_name(pr['channel_key'])}"
        rows.append([btn("\U0001F5BC Pick Title & Thumb", "rev", "success")])
    elif lf:
        extra = f"\n\n\u274C Last failed: {_ch_name(lf['channel_key'])}\n{lf.get('error','')[:140]}"
        rows.append([btn("\u25B6\uFE0F Resume Failed Render", "resume", "success")])
    rows.append([btn("\U0001F3E0 Home", "home")])
    show_panel(f"\U0001F4CA RENDER STATUS\nNothing rendering right now.\nDisk C: {disk_tag}{extra}", rows, msg_id=msg_id)


def render_channels(msg_id: int | None = None) -> None:
    st = _load_state()
    chs = _load_channels()
    sel = st.get("selected_channel")
    aj = st.get("active_job")
    busy_ch = aj.get("channel_key") if aj else None

    rows: list[list[dict[str, str]]] = []
    cur: list[dict[str, str]] = []
    for ck, cfg in chs.items():
        prefix = "\U0001F512 " if ck == busy_ch else ("\u2705 " if ck == sel else "")
        b = btn(f"{prefix}{cfg.get('name', ck)}", f"ch:{_ch_code(ck)}", "primary" if ck == sel else None)
        cur.append(b)
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    rows.append([btn("\U0001F3E0 Home", "home")])
    show_panel("\U0001F3AC CHOOSE CHANNEL\nTap a channel to select & launch (rendering stays 1-at-a-time via Queue).", rows, msg_id=msg_id)


def render_channel_detail(ch_key: str, msg_id: int | None = None) -> None:
    st = _load_state()
    cfg = _load_channels().get(ch_key, {})
    code = _ch_code(ch_key)
    short_on = bool((st.get("short_enabled") or {}).get(ch_key, True))
    tok_ok = (AUTH_DIR / f"token_youtube_{ch_key}.json").exists()
    aj = st.get("active_job")
    busy_note = "\n\u26A0\uFE0F Another video is rendering — starting will add to Queue." if aj else ""

    txt = (
        f"\U0001F3AC {str(cfg.get('name') or ch_key).upper()}\n"
        f"Length: {cfg.get('min_minutes', 8)}\u2013{cfg.get('max_minutes', 14)}m (target {cfg.get('target_minutes', 10)}m)\n"
        f"Voice: {cfg.get('voice', 'Kokoro-82M')}\n"
        f"Upload OAuth: {'\u2705 Connected' if tok_ok else '\u26A0\uFE0F Local save (needs OAuth)'}\n"
        f"9:16 Short: {'ON' if short_on else 'OFF'}{busy_note}"
    )
    rows = [
        [btn("\U0001F6E0 Start Manual", f"man:{code}", "primary"), btn("\u26A1 Start Automatic", f"auto:{code}", "success")],
        [btn(f"\U0001F4F1 +9:16 Short: {'ON' if short_on else 'OFF'}", f"tg_short:{code}"), btn("\U0001F504 Switch Channel", "channels")],
        [btn("\U0001F3E0 Home", "home")],
    ]
    show_panel(txt, rows, msg_id=msg_id)


def _fetch_yt_velocity_topics(ch_key: str, query_hint: str) -> list[dict[str, str]]:
    """Optional live YouTube Data API v3 search if an API key file exists."""
    key_file = AUTH_DIR / "youtube_api_key.txt"
    yt_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not yt_key and key_file.exists():
        yt_key = key_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not yt_key:
        return []
    try:
        from datetime import timedelta, timezone
        after = (datetime.now(timezone.utc) - timedelta(days=21)).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = urllib.parse.urlencode({
            "part": "snippet", "q": query_hint, "type": "video",
            "order": "viewCount", "publishedAfter": after, "maxResults": 5, "key": yt_key,
        })
        with urllib.request.urlopen(f"https://www.googleapis.com/youtube/v3/search?{params}", timeout=8) as r:
            items = json.loads(r.read().decode("utf-8")).get("items") or []
        return [
            {"title": str((it.get("snippet") or {}).get("title") or "").strip(), "source": "YouTube 21d"}
            for it in items if (it.get("snippet") or {}).get("title")
        ]
    except Exception:
        return []


def _scout_four_topics(ch_key: str) -> list[dict[str, str]]:
    q_hints = {
        "archival_demo": "historical geography archival engineering documentary",
        "noir_telemetry_demo": "systems investigation infrastructure failure audit trail",
    }
    found: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(t: str, src: str) -> None:
        t = re.sub(r"\s+[-–—|]\s+[A-Z][A-Za-z0-9 .&]{1,32}$", "", str(t or "")).strip()
        t = re.sub(r"\s+", " ", t)
        k = re.sub(r"[^a-z0-9]+", "", t.lower())
        if len(t) >= 18 and k not in seen:
            seen.add(k)
            found.append({"title": t[:96], "source": src})

    for yt_item in _fetch_yt_velocity_topics(ch_key, q_hints.get(ch_key, ch_key)):
        _add(yt_item["title"], yt_item["source"])

    try:
        import topic_scout
        res = topic_scout.scout_topics(ch_key, top_n=12)
        for cand in (res.get("top") or []):
            _add(str(cand.get("title") or ""), str(cand.get("source") or "Web Trend"))
    except Exception as e:
        print(f"[SCOUT NOTE] {e}", flush=True)

    fallbacks = {
        "archival_demo": [
            "How Early Maritime Charts Mapped the Open Ocean",
            "Inside the Engineering of Historic Canal Locks",
        ],
        "noir_telemetry_demo": [
            "Tracing Global Subsea Cable Faults",
            "Anatomy of a Distributed Systems Outage",
        ],
    }
    for ft in fallbacks.get(ch_key, []):
        _add(ft, "Curated")
    return found[:4]


def launch_or_queue(ch_key: str, topic: str, mode: str, resume_ep: str = "") -> str:
    st = _load_state()
    include_short = bool((st.get("short_enabled") or {}).get(ch_key, True))
    job = {
        "job_id": uuid.uuid4().hex[:10],
        "channel_key": ch_key,
        "topic": topic,
        "mode": mode,
        "include_short": include_short,
        "ep_dir": resume_ep,
        "queued_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with LOCK:
        cur_st = _load_state()
        if cur_st.get("active_job"):
            _save_state(lambda d: d.setdefault("queue", []).append(job))
            return "queued"
        _save_state(lambda d: d.update({"active_job": job, "last_failed": None}))
        _spawn_worker(job["job_id"])
        return "started"


def _spawn_worker(job_id: str) -> None:
    global _ACTIVE_PROC
    log_f = (ROOT / "tg_worker.log").open("a", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "tg_worker.py"), job_id],
        cwd=str(ROOT),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WIN,
    )
    _ACTIVE_PROC = proc
    _save_state(lambda d: d.setdefault("active_job", {}).update({"pid": proc.pid, "started_ts": time.time()}))
    print(f"[WORKER SPAWNED] job={job_id} pid={proc.pid}", flush=True)


def _queue_watcher_loop() -> None:
    while True:
        time.sleep(8)
        try:
            with LOCK:
                st = _load_state()
                aj = st.get("active_job")
                if aj and aj.get("pid") and not _detect_pid_alive(aj.get("pid")):
                    # Give worker 12s grace to finalize JSON state before clearing orphan
                    if time.time() - float(aj.get("heartbeat_ts") or 0) > 15:
                        _save_state(lambda d: d.update({
                            "active_job": None,
                            "last_failed": {**aj, "error": "Worker exited unexpectedly"},
                        }))
                        aj = None
                if not aj:
                    q = st.get("queue") or []
                    if q:
                        nxt = q[0]
                        _save_state(lambda d: d.update({"queue": q[1:], "active_job": nxt}))
                        _spawn_worker(nxt["job_id"])
                        tg_call("sendMessage", {
                            "chat_id": OWNER_CHAT_ID,
                            "text": f"\u25B6\uFE0F Next queued job started: {_ch_name(nxt['channel_key'])}\nTopic: {nxt['topic']}",
                        })
        except Exception as e:
            print(f"[QUEUE WATCHER] {e}", flush=True)


def show_manual_topics(ch_key: str, msg_id: int | None = None) -> None:
    show_panel(f"\U0001F50D Scouting YouTube & web trends for {_ch_name(ch_key)}...", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
    topics = _scout_four_topics(ch_key)
    _save_state(lambda d: d.setdefault("topic_cache", {}).update({ch_key: topics}))
    cfg = _load_channels().get(ch_key, {})
    lines = [
        f"\U0001F6E0 MANUAL TOPIC PICK — {_ch_name(ch_key).upper()}",
        f"Auto length: {cfg.get('min_minutes', 8)}\u2013{cfg.get('max_minutes', 14)}m (target {cfg.get('target_minutes', 10)}m)\n",
    ]
    for i, tp in enumerate(topics, 1):
        lines.append(f"{i}. {tp['title']}\n   [{tp['source']}]")
    code = _ch_code(ch_key)
    rows = [
        [btn("1\uFE0F\u20E3 Pick 1", f"pick:{code}:0"), btn("2\uFE0F\u20E3 Pick 2", f"pick:{code}:1")],
        [btn("3\uFE0F\u20E3 Pick 3", f"pick:{code}:2"), btn("4\uFE0F\u20E3 Pick 4", f"pick:{code}:3")],
        [btn("\U0001F504 Refresh 4 More", f"man:{code}"), btn("\u270D\uFE0F Custom Topic", f"ctopic:{code}")],
        [btn("\u2B05\uFE0F Back", f"ch:{code}"), btn("\U0001F3E0 Home", "home")],
    ]
    show_panel("\n".join(lines), rows, msg_id=msg_id)


def show_queue(msg_id: int | None = None) -> None:
    st = _load_state()
    q = st.get("queue") or []
    if not q:
        show_panel("\U0001F4CB QUEUE\nQueue is empty.", [[btn("\U0001F3AC Channels", "channels", "primary"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        return
    lines = ["\U0001F4CB RENDER QUEUE"]
    rows: list[list[dict[str, str]]] = []
    for i, j in enumerate(q):
        lines.append(f"{i+1}. [{j.get('mode','man').upper()}] {_ch_name(j['channel_key'])} — {j['topic'][:48]}")
        rows.append([btn(f"\u274C Remove #{i+1}", f"q_rm:{i}", "danger")])
    rows.append([btn("\U0001F9F9 Clear All", "q_clr", "danger"), btn("\U0001F3E0 Home", "home")])
    show_panel("\n".join(lines), rows, msg_id=msg_id)


def show_review(send_new_photo: bool = True, msg_id: int | None = None) -> None:
    st = _load_state()
    pr = st.get("pending_review")
    if not pr:
        show_panel("\U0001F5BC No video waiting for review right now.", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        return
    sel_th = pr.get("selected_thumb") or "A"
    sel_ti = int(pr.get("selected_title_idx") or 0)
    sel_title = pr.get("selected_title") or ""
    thumbs = pr.get("thumbs") or {}
    scores = pr.get("scores") or {}
    titles = pr.get("titles") or []

    cap_lines = [
        f"\U0001F5BC REVIEW — {_ch_name(pr['channel_key']).upper()}",
        f"Runtime: {pr.get('runtime_sec', 0)/60:.1f}m | Preflight: {'PASS' if pr.get('preflight_ok') else 'FAIL'}",
        f"\nSelected Thumb: {sel_th}  |  Title: {sel_title}\n",
        "Titles:",
    ]
    for i, t in enumerate(titles):
        mark = "\u2705" if i == sel_ti else f"{i+1}."
        cap_lines.append(f"{mark} {t[:72]}")

    th_row = []
    for lbl in ("A", "B", "C"):
        if lbl in thumbs:
            sc_s = f" ({scores[lbl]})" if lbl in scores else ""
            th_row.append(btn(f"{'\u2705 ' if sel_th==lbl else ''}{lbl}{sc_s}", f"th:{lbl}", "primary" if sel_th == lbl else None))
    if not th_row:
        th_row = [btn("\u2705 A", "th:A", "primary")]

    ti_row = [btn(f"{'\u2705 ' if i==sel_ti else ''}T{i+1}", f"ti:{i}") for i in range(len(titles))]
    rows = [
        th_row,
        ti_row,
        [btn("\u270D\uFE0F Custom Title", "ctitle"), btn("\U0001F504 Reroll Thumbs", "reroll")],
        [btn("\U0001F4C5 Schedule Upload", "pub:sched", "success"), btn("\U0001F310 Publish Now", "pub:now", "primary")],
        [btn("\U0001F4BE Save Only", "pub:save"), btn("\U0001F3E0 Home", "home")],
    ]
    preview = Path(pr.get("preview_path") or "")
    if send_new_photo and preview.exists():
        tg_send_photo(preview, "\n".join(cap_lines), reply_markup={"inline_keyboard": rows})
    else:
        show_panel("\n".join(cap_lines), rows, msg_id=msg_id)


def _clean_disk_action() -> str:
    before = _free_gb()
    st = _load_state()
    active_ep = str((st.get("active_job") or {}).get("ep_dir") or "")
    cleaned_hf = 0

    tmp_dir = Path(os.environ.get("TEMP") or "")
    if tmp_dir.exists():
        for item in tmp_dir.iterdir():
            try:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            except Exception:
                pass

    eps = ROOT / "episodes"
    if eps.exists():
        for ep in eps.iterdir():
            if not ep.is_dir():
                continue
            if active_ep and ep.resolve() == Path(active_ep).resolve():
                continue
            hf = ep / "hf_chapters"
            if hf.exists() and (ep / "FINAL_UPLOAD_READY.mp4").exists():
                shutil.rmtree(hf, ignore_errors=True)
                cleaned_hf += 1

    after = _free_gb()
    return f"\U0001F9F9 DISK CLEANUP DONE\nBefore: {before:.2f} GB free\nAfter: {after:.2f} GB free (freed {max(0.0, after - before):.2f} GB)\nRemoved {cleaned_hf} finished hf_chapters scratch folder(s)."


def _handle_publish(mode: str, msg_id: int | None) -> None:
    st = _load_state()
    pr = st.get("pending_review")
    if not pr:
        show_panel("No pending video to publish.", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        return
    if mode == "save":
        _save_state(lambda d: d.update({"last_saved": pr, "pending_review": None}))
        show_panel(f"\U0001F4BE Saved locally (not uploaded):\n{pr['final_mp4']}", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        return

    ch = pr["channel_key"]
    tok = AUTH_DIR / f"token_youtube_{ch}.json"
    if not tok.exists():
        show_panel(
            f"\u26A0\uFE0F Missing OAuth token for {_ch_name(ch)}.\nExpected: {tok}\nYour MP4 is saved safely:\n{pr['final_mp4']}",
            [[btn("\U0001F4BE Keep Saved", "pub:save"), btn("\U0001F3E0 Home", "home")]],
            msg_id=msg_id,
        )
        return

    show_panel(f"\u2B06\uFE0F Uploading {_ch_name(ch)} ({'Scheduled' if mode=='sched' else 'Public Now'})...", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
    try:
        import src.packaging.youtube_uploader as youtube_uploader
        ep_dir = Path(pr["ep_dir"])
        thumb = Path(pr["thumbs"][pr["selected_thumb"]]) if pr.get("thumbs") else None
        up = youtube_uploader.upload_episode(ch, Path(pr["final_mp4"]), pr["selected_title"], ep_dir / "description.txt", None, thumb)
        extra_note = ""
        if mode == "now":
            try:
                from googleapiclient.discovery import build
                creds = youtube_uploader.get_credentials(ch, kind="youtube", interactive=False)
                yt = build("youtube", "v3", credentials=creds)
                yt.videos().update(part="status", body={"id": up["video_id"], "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}).execute()
                extra_note = "\nVisibility: PUBLIC NOW"
            except Exception as e:
                extra_note = f"\nUploaded Scheduled (update to Public needs full youtube scope: {str(e)[:80]})"
        _save_state(lambda d: d.update({"last_completed": {**pr, "upload": up}, "pending_review": None}))
        show_panel(
            f"\u2705 UPLOAD COMPLETE — {_ch_name(ch).upper()}\n"
            f"Title: {pr['selected_title']}\n"
            f"Scheduled: {up.get('scheduled_ist')}{extra_note}\n"
            f"URL: {up.get('youtube_url')}",
            [[btn("\U0001F3E0 Home", "home")]],
            msg_id=msg_id,
        )
    except Exception as e:
        show_panel(f"\u274C Upload failed: {str(e)[:260]}", [[btn("\U0001F5BC Back to Review", "rev"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)


def _handle_callback(cb_id: str, data: str, msg_id: int | None) -> None:
    tg_call("answerCallbackQuery", {"callback_query_id": cb_id})

    if data == "home":
        _save_state(lambda d: d.update({"awaiting_input": None}))
        render_home(msg_id)
    elif data == "status":
        render_status(msg_id)
    elif data == "channels":
        render_channels(msg_id)
    elif data == "queue":
        show_queue(msg_id)
    elif data == "clean":
        show_panel(
            f"\U0001F9F9 Free Disk Space (now {_free_gb():.1f} GB free)\nClears %TEMP% and finished hf_chapters scratch folders only.\nNever touches scripts, WAVs, final MP4s, or active renders.",
            [[btn("\u2705 Clean Now", "clean:go", "success"), btn("\U0001F3E0 Home", "home")]],
            msg_id=msg_id,
        )
    elif data == "clean:go":
        show_panel(_clean_disk_action(), [[btn("\U0001F4CA Render Status", "status"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
    elif data.startswith("ch:"):
        ck = _ch_from_code(data.split(":", 1)[1])
        if ck:
            _save_state(lambda d: d.update({"selected_channel": ck}))
            render_channel_detail(ck, msg_id)
    elif data.startswith("tg_short:"):
        ck = _ch_from_code(data.split(":", 1)[1])
        if ck:
            _save_state(lambda d: d.setdefault("short_enabled", {}).update({ck: not bool((d.get("short_enabled") or {}).get(ck, True))}))
            render_channel_detail(ck, msg_id)
    elif data.startswith("man:"):
        ck = _ch_from_code(data.split(":", 1)[1])
        if ck:
            threading.Thread(target=show_manual_topics, args=(ck, msg_id), daemon=True).start()
    elif data.startswith("ctopic:"):
        ck = _ch_from_code(data.split(":", 1)[1])
        if ck:
            _save_state(lambda d: d.update({"awaiting_input": f"custom_topic:{ck}"}))
            show_panel(f"\u270D\uFE0F Send your custom topic for {_ch_name(ck)} as a normal chat message.", [[btn("\u274C Cancel", "home")]], msg_id=msg_id)
    elif data.startswith("pick:"):
        parts = data.split(":")
        ck = _ch_from_code(parts[1])
        idx = int(parts[2])
        topics = (_load_state().get("topic_cache") or {}).get(ck or "") or []
        if ck and 0 <= idx < len(topics):
            res = launch_or_queue(ck, topics[idx]["title"], "manual")
            show_panel(
                f"{'\u25B6\uFE0F STARTED' if res=='started' else '\U0001F4CB QUEUED'} — {_ch_name(ck)}\nMode: Manual (pauses for Title/Thumb pick)\nTopic: {topics[idx]['title']}",
                [[btn("\U0001F4CA Render Status", "status", "primary"), btn("\U0001F3E0 Home", "home")]],
                msg_id=msg_id,
            )
    elif data.startswith("auto:"):
        ck = _ch_from_code(data.split(":", 1)[1])
        if ck:
            def _auto_start():
                show_panel(f"\u26A1 Auto-picking #1 trending topic for {_ch_name(ck)}...", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
                top = _scout_four_topics(ck)[0]["title"]
                res = launch_or_queue(ck, top, "auto")
                show_panel(
                    f"{'\u26A1 AUTO STARTED' if res=='started' else '\U0001F4CB AUTO QUEUED'} — {_ch_name(ck)}\nTopic: {top}\n(Will schedule-upload only if Preflight PASSES.)",
                    [[btn("\U0001F4CA Render Status", "status", "primary"), btn("\U0001F3E0 Home", "home")]],
                    msg_id=msg_id,
                )
            threading.Thread(target=_auto_start, daemon=True).start()
    elif data == "stop":
        show_panel("\U0001F6D1 Stop the active render?\nSaved script & finished Kokoro WAVs will be kept for Resume.", [[btn("\u2705 Yes, Stop", "stop:yes", "danger"), btn("\u274C Keep Running", "status")]], msg_id=msg_id)
    elif data == "stop:yes":
        aj = _load_state().get("active_job")
        if aj and aj.get("pid"):
            subprocess.run(["taskkill", "/PID", str(aj["pid"]), "/T", "/F"], capture_output=True, creationflags=_NO_WIN)
            _save_state(lambda d: d.update({"active_job": None, "last_failed": {**aj, "error": "Stopped manually via Telegram"}}))
        show_panel("\U0001F6D1 Render stopped. Saved files kept intact.", [[btn("\u25B6\uFE0F Resume Later", "resume", "success"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
    elif data == "resume":
        lf = _load_state().get("last_failed")
        if lf:
            res = launch_or_queue(lf["channel_key"], lf["topic"], lf.get("mode", "manual"), resume_ep=str(lf.get("ep_dir") or ""))
            show_panel(f"\u25B6\uFE0F {res.upper()}: {_ch_name(lf['channel_key'])}\nResuming from saved checkpoint.", [[btn("\U0001F4CA Render Status", "status", "primary"), btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        else:
            render_home(msg_id)
    elif data.startswith("q_rm:"):
        idx = int(data.split(":")[1])
        def _rm(d):
            q = d.get("queue") or []
            if 0 <= idx < len(q):
                q.pop(idx)
            d["queue"] = q
        _save_state(_rm)
        show_queue(msg_id)
    elif data == "q_clr":
        _save_state(lambda d: d.update({"queue": []}))
        show_queue(msg_id)
    elif data == "rev":
        show_review(send_new_photo=True, msg_id=msg_id)
    elif data.startswith("th:"):
        lbl = data.split(":")[1]
        _save_state(lambda d: d.get("pending_review") and d["pending_review"].update({"selected_thumb": lbl}))
        show_review(send_new_photo=False, msg_id=msg_id)
    elif data.startswith("ti:"):
        idx = int(data.split(":")[1])
        def _st_ti(d):
            pr = d.get("pending_review")
            if pr and 0 <= idx < len(pr.get("titles") or []):
                pr["selected_title_idx"] = idx
                pr["selected_title"] = pr["titles"][idx]
        _save_state(_st_ti)
        show_review(send_new_photo=False, msg_id=msg_id)
    elif data == "ctitle":
        _save_state(lambda d: d.update({"awaiting_input": "custom_title"}))
        show_panel("\u270D\uFE0F Send your custom YouTube title (max 98 chars) as a message.", [[btn("\u274C Cancel", "rev")]], msg_id=msg_id)
    elif data == "reroll":
        def _do_reroll():
            pr = _load_state().get("pending_review")
            if not pr:
                return
            show_panel("\U0001F504 Re-generating thumbnail variants...", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
            import src.bot.tg_worker as tg_worker
            upd = tg_worker._generate_thumbs_and_pack(pr["channel_key"], Path(pr["ep_dir"]), pr.get("selected_title") or "")
            _save_state(lambda d: d.get("pending_review") and d["pending_review"].update(upd))
            show_review(send_new_photo=True)
        threading.Thread(target=_do_reroll, daemon=True).start()
    elif data.startswith("pub:"):
        threading.Thread(target=_handle_publish, args=(data.split(":")[1], msg_id), daemon=True).start()
    elif data.startswith("hold:"):
        _, vid_id, code = data.split(":", 2)
        ck = _ch_from_code(code) or code
        try:
            import src.packaging.youtube_uploader as youtube_uploader
            from googleapiclient.discovery import build
            creds = youtube_uploader.get_credentials(ck, kind="youtube", interactive=False)
            yt = build("youtube", "v3", credentials=creds)
            yt.videos().update(part="status", body={"id": vid_id, "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}).execute()
            show_panel(f"\u23F8 Video {vid_id} switched to Private (held from publishing).", [[btn("\U0001F3E0 Home", "home")]], msg_id=msg_id)
        except Exception:
            show_panel(
                f"\u26A0\uFE0F Couldn't change visibility automatically (token needs full YouTube scope).\nHold it in 1 tap here:\nhttps://studio.youtube.com/video/{vid_id}/edit",
                [[btn("\U0001F3E0 Home", "home")]],
                msg_id=msg_id,
            )


def _handle_text(text: str) -> None:
    txt = text.strip()
    st = _load_state()
    awaiting = st.get("awaiting_input")

    if txt.startswith("/"):
        cmd = txt.split()[0].lower().split("@")[0]
        _save_state(lambda d: d.update({"awaiting_input": None}))
        if cmd in ("/start", "/menu", "/home"):
            render_home()
        elif cmd == "/status":
            render_status()
        elif cmd == "/channels":
            render_channels()
        elif cmd == "/clean":
            show_panel(_clean_disk_action(), [[btn("\U0001F3E0 Home", "home")]])
        else:
            render_home()
        return

    if awaiting and awaiting.startswith("custom_topic:"):
        ck = awaiting.split(":", 1)[1]
        _save_state(lambda d: d.update({"awaiting_input": None}))
        if len(txt) < 8:
            show_panel("Topic too short — tap Custom Topic again and enter at least 8 characters.", [[btn("\U0001F3E0 Home", "home")]])
            return
        res = launch_or_queue(ck, txt[:140], "manual")
        show_panel(f"{'\u25B6\uFE0F STARTED' if res=='started' else '\U0001F4CB QUEUED'} — {_ch_name(ck)}\nTopic: {txt[:140]}", [[btn("\U0001F4CA Render Status", "status", "primary"), btn("\U0001F3E0 Home", "home")]])
        return

    if awaiting == "custom_title":
        _save_state(lambda d: (
            d.update({"awaiting_input": None}),
            d.get("pending_review") and d["pending_review"].update({"selected_title": txt[:98], "selected_title_idx": -1}),
        ))
        show_review(send_new_photo=False)
        return

    render_home()


def _acquire_single_instance() -> None:
    global _LOCK_SOCK
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        _LOCK_SOCK = s
    except OSError:
        raise SystemExit(f"[LOCK] Another telegram_studio.py instance is already running on port {LOCK_PORT}.")


def main() -> None:
    _acquire_single_instance()
    tg_call("setMyCommands", {
        "commands": [
            {"command": "start", "description": "Open Studio v2 dashboard"},
            {"command": "status", "description": "Live render status & ETA"},
            {"command": "channels", "description": "Select channel & start"},
            {"command": "clean", "description": "Free disk scratch space"},
        ]
    })
    print("[BOT READY] @YourStudioBotPlaceholder Studio v2 online (inline buttons active, single-instance lock held).", flush=True)
    render_home()
    threading.Thread(target=_queue_watcher_loop, daemon=True).start()

    offset = 0
    while True:
        try:
            res = tg_call("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]}, timeout=35)
            for upd in (res.get("result") or []):
                offset = int(upd["update_id"]) + 1
                if "callback_query" in upd:
                    cq = upd["callback_query"]
                    msg = cq.get("message") or {}
                    if int((msg.get("chat") or {}).get("id") or 0) != OWNER_CHAT_ID:
                        continue
                    _handle_callback(str(cq["id"]), str(cq.get("data") or ""), msg.get("message_id"))
                elif "message" in upd:
                    msg = upd["message"]
                    if int((msg.get("chat") or {}).get("id") or 0) != OWNER_CHAT_ID:
                        continue
                    if msg.get("text"):
                        _handle_text(str(msg["text"]))
        except KeyboardInterrupt:
            print("[BOT STOPPED]", flush=True)
            break
        except Exception as e:
            print(f"[POLL NOTE] {e}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()