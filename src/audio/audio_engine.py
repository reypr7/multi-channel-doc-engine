import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
NO_WIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
DEFAULT_PTTS_MODEL = "hf://gradium/phonon-40m-hi"
DEFAULT_PTTS_QUANT = "q8_0"
DEFAULT_HI_EDGE_VOICE = "hi-IN-MadhurNeural"
DEFAULT_EN_EDGE_VOICE = "en-US-AndrewNeural"

_QWEN_CLIENT = None
_DOTENV_CACHE: dict[str, str] | None = None

BROADCAST_EQ_CHAIN = (
    "highpass=f=80,"
    "equalizer=f=150:t=q:w=1.2:g=1.8,"
    "equalizer=f=3500:t=q:w=1.6:g=-1.8,"
    "treble=g=1.4:f=10000,"
    "acompressor=threshold=-18dB:ratio=2.8:attack=6:release=80:makeup=1.8"
)

BROADCAST_FILTER = f"{BROADCAST_EQ_CHAIN},loudnorm=I=-14.0:TP=-1.5:LRA=9"

CHANNEL_ALIASES: dict[str, str] = {
    "archival_demo": "archival_demo",
}


def _canonical_channel_key(channel_key: str | None) -> str:
    k = str(channel_key or "archival_demo").strip().lower()
    return CHANNEL_ALIASES.get(k, k)


# Demo voice & SFX profiles (extend via config/local_channels.json)
CHANNEL_VOICE_PROFILES: dict[str, dict[str, Any]] = {
    "archival_demo": {
        "tts_provider": "qwen3_cloud",
        "qwen_speaker": "Serena",
        "deepgram_model": "aura-2-asteria-en",
        "speed": 0.98,
        "sentence_pause_ms": 265,
        "paragraph_pause_ms": 560,
        "sfx_palette": "archival_demo",
        "role": "Warm archival documentary narration voice",
    },
    "noir_telemetry_demo": {
        "tts_provider": "qwen3_cloud",
        "qwen_speaker": "Ryan",
        "deepgram_model": "aura-2-orion-en",
        "speed": 0.99,
        "sentence_pause_ms": 255,
        "paragraph_pause_ms": 550,
        "sfx_palette": "noir_telemetry_demo",
        "role": "Cool investigative telemetry narration voice",
    },
}

CHANNEL_SFX_PALETTES: dict[str, dict[str, Any]] = {
    "archival_demo": {
        "description": "Archival parchment & vintage projector spot-foley",
        "sounds": ("paper_rustle", "highlighter_sweep", "shutter_click", "air_swell"),
        "default_cues": ["paper_rustle", "shutter_click", "air_swell"],
    },
    "noir_telemetry_demo": {
        "description": "Forensic dossier & telemetry pulse spot-foley",
        "sounds": ("rubber_stamp", "redaction_rip", "swift_tick", "audit_ping", "collapse_thud"),
        "default_cues": ["swift_tick", "redaction_rip", "rubber_stamp"],
    },
}


def get_channel_voice_profile(channel_key_or_cfg: str | dict[str, Any] | None) -> dict[str, Any]:
    """Return locked Kokoro voice, speed, pause profile, and SFX palette for a channel."""
    if isinstance(channel_key_or_cfg, dict):
        raw_key = str(channel_key_or_cfg.get("channel_key") or channel_key_or_cfg.get("key") or channel_key_or_cfg.get("name") or "")
        key = _canonical_channel_key(raw_key)
        base = dict(CHANNEL_VOICE_PROFILES.get(key, CHANNEL_VOICE_PROFILES["archival_demo"]))
        spk = channel_key_or_cfg.get("speaker") or channel_key_or_cfg.get("kokoro_voice")
        if spk:
            base["kokoro_voice"] = str(spk).strip()
        lang_val = channel_key_or_cfg.get("lang") or channel_key_or_cfg.get("kokoro_lang")
        if lang_val:
            base["lang_code"] = str(lang_val).strip()
        elif base["kokoro_voice"].startswith(("bm_", "bf_")):
            base["lang_code"] = "b"
        spd_val = channel_key_or_cfg.get("speed") or channel_key_or_cfg.get("tts_speed")
        if spd_val:
            base["speed"] = float(spd_val)
        pause_cfg = channel_key_or_cfg.get("tts_pause_profile") or {}
        if isinstance(pause_cfg, dict):
            if pause_cfg.get("sentence_ms"):
                base["sentence_pause_ms"] = int(pause_cfg["sentence_ms"])
            if pause_cfg.get("paragraph_ms"):
                base["paragraph_pause_ms"] = int(pause_cfg["paragraph_ms"])
        if channel_key_or_cfg.get("sfx_palette"):
            base["sfx_palette"] = _canonical_channel_key(str(channel_key_or_cfg["sfx_palette"]))
        return base
    key = _canonical_channel_key(channel_key_or_cfg)
    return dict(CHANNEL_VOICE_PROFILES.get(key, CHANNEL_VOICE_PROFILES["archival_demo"]))


def _subprocess_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {"startupinfo": si, "creationflags": NO_WIN}


def _load_dotenv_once() -> dict[str, str]:
    global _DOTENV_CACHE
    if _DOTENV_CACHE is not None:
        return _DOTENV_CACHE
    env_map: dict[str, str] = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_map[k.strip()] = v.strip().strip('"').strip("'")
    _DOTENV_CACHE = env_map
    return _DOTENV_CACHE


def _get_secret(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    dotenv = _load_dotenv_once()
    if dotenv.get(name):
        return dotenv[name]
    keys_path = ROOT / "api_keys.json"
    if keys_path.exists():
        try:
            data = json.loads(keys_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get(name), str):
                return data[name].strip()
        except Exception:
            pass
    return ""


_RES_SPOKEN = {
    "2160p": "twenty one sixty p",
    "1440p": "fourteen forty p",
    "1080p": "ten eighty p",
    "720p": "seven twenty p",
    "480p": "four eighty p",
    "4k": "4 K",
    "8k": "8 K",
}

_ABBREV_MAP = {
    "AI": "A.I.",
    "GPU": "G.P.U.",
    "GPUs": "G.P.U.s",
    "CPU": "C.P.U.",
    "CPUs": "C.P.U.s",
    "CEO": "C.E.O.",
    "CEOs": "C.E.O.s",
    "CFO": "C.F.O.",
    "CTO": "C.T.O.",
    "DOJ": "D.O.J.",
    "SEC": "S.E.C.",
    "RBI": "R.B.I.",
    "FBI": "F.B.I.",
    "IRS": "I.R.S.",
    "FTC": "F.T.C.",
    "FDA": "F.D.A.",
    "IMF": "I.M.F.",
    "API": "A.P.I.",
    "APIs": "A.P.I.s",
    "SDK": "S.D.K.",
    "LLM": "L.L.M.",
    "LLMs": "L.L.M.s",
    "OSS": "O.S.S.",
    "VRAM": "V-RAM",
    "GDPR": "G.D.P.R.",
    "USB": "U.S.B.",
    "HDMI": "H.D.M.I.",
    "SSD": "S.S.D.",
    "PDF": "P.D.F.",
    "URL": "U.R.L.",
    "UI": "U.I.",
    "UX": "U.X.",
}

_NON_SPLITTING_ABBREVS = (
    "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.", "Sr.", "Jr.", "St.", "No.",
    "Inc.", "Ltd.", "Corp.", "Co.", "vs.", "e.g.", "i.e.", "etc.",
    "U.S.", "U.K.", "A.I.", "G.P.U.", "C.E.O.", "C.F.O.", "C.T.O.",
    "D.O.J.", "S.E.C.", "R.B.I.", "F.B.I.", "I.R.S.", "F.T.C.", "A.P.I.", "L.L.M.",
)


def _expand_currency_match(prefix: str, num_raw: str, suffix: str, unit_singular: str, unit_plural: str) -> str:
    num_clean = num_raw.replace(",", "")
    suf = (suffix or "").lower()
    mag_map = {
        "t": "trillion",
        "tn": "trillion",
        "trillion": "trillion",
        "b": "billion",
        "bn": "billion",
        "billion": "billion",
        "m": "million",
        "mn": "million",
        "million": "million",
        "k": "thousand",
        "thousand": "thousand",
    }
    if suf in mag_map:
        return f"{num_clean} {mag_map[suf]} {unit_plural}"
    if "." in num_clean and unit_singular == "dollar":
        whole, frac = num_clean.split(".", 1)
        if len(frac) == 2 and frac.isdigit():
            w_int = int(whole)
            c_int = int(frac)
            d_word = unit_singular if w_int == 1 else unit_plural
            if c_int == 0:
                return f"{w_int} {d_word}"
            c_word = "cent" if c_int == 1 else "cents"
            return f"{w_int} {d_word} and {c_int} {c_word}"
    try:
        val = float(num_clean)
        u_word = unit_singular if val == 1.0 else unit_plural
    except ValueError:
        u_word = unit_plural
    return f"{num_clean} {u_word}"


def _normalize_paragraph_text(para: str) -> str:
    """Normalize currency, abbreviations, units, punctuation, and years for natural TTS."""
    t = para.strip()
    if not t:
        return ""

    # Strip markdown links/formatting cleanly
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"[*_`#<>]", "", t)
    t = t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")

    # Year ranges like 2024–2026 or 1998-2002 -> 2024 to 2026
    t = re.sub(r"\b((?:19|20)\d{2})\s*[–—-]\s*((?:19|20)\d{2})\b", r"\1 to \2", t)

    # Em-dashes / en-dashes / double hyphens -> natural comma pause
    t = re.sub(r"\s*[—–]\s*|\s+--\s+", ", ", t)
    t = re.sub(r"\s*&\s*", " and ", t)

    # Currency symbols ($, €, £) with optional B/M/T/K suffixes
    t = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)(?:\s*(T|tn|trillion|B|bn|billion|M|mn|million|K|thousand))?\b",
        lambda m: _expand_currency_match("$", m.group(1), m.group(2) or "", "dollar", "dollars"),
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(
        r"€(\d[\d,]*(?:\.\d+)?)(?:\s*(T|tn|trillion|B|bn|billion|M|mn|million|K|thousand))?\b",
        lambda m: _expand_currency_match("€", m.group(1), m.group(2) or "", "euro", "euros"),
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(
        r"£(\d[\d,]*(?:\.\d+)?)(?:\s*(T|tn|trillion|B|bn|billion|M|mn|million|K|thousand))?\b",
        lambda m: _expand_currency_match("£", m.group(1), m.group(2) or "", "pound", "pounds"),
        t,
        flags=re.IGNORECASE,
    )

    # Percentages & multipliers
    t = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"\1 percent", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)x\b", r"\1 times", t, flags=re.IGNORECASE)

    # Video resolutions & tech units
    t = re.sub(
        r"\b(2160p|1440p|1080p|720p|480p|4k|8k)\b",
        lambda m: _RES_SPOKEN[m.group(1).lower()],
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*fps\b", r"\1 frames per second", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*Gbps\b", r"\1 gigabits per second", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*Mbps\b", r"\1 megabits per second", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*TB\b", r"\1 terabytes", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*GB\b", r"\1 gigabytes", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*MB\b", r"\1 megabytes", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*ms\b", r"\1 milliseconds", t)
    t = re.sub(r"\b24/7\b", "twenty-four seven", t)

    # Decades (e.g. 1990s, 2020s)
    decade_map = {
        "1920s": "nineteen twenties", "1930s": "nineteen thirties", "1940s": "nineteen forties",
        "1950s": "nineteen fifties", "1960s": "nineteen sixties", "1970s": "nineteen seventies",
        "1980s": "nineteen eighties", "1990s": "nineteen nineties", "2000s": "two thousands",
        "2010s": "twenty tens", "2020s": "twenty twenties",
    }
    t = re.sub(
        r"\b((?:19|20)\d0s)\b",
        lambda m: decade_map.get(m.group(1).lower(), m.group(1)),
        t,
        flags=re.IGNORECASE,
    )

    # Latin / common abbreviations
    t = re.sub(r"\bvs\.?(?=\s|$|[,;:])", "versus", t, flags=re.IGNORECASE)
    t = re.sub(r"\be\.g\.,?", "for example,", t, flags=re.IGNORECASE)
    t = re.sub(r"\bi\.e\.,?", "that is,", t, flags=re.IGNORECASE)
    t = re.sub(r"\betc\.", "et cetera.", t, flags=re.IGNORECASE)
    t = re.sub(r"\bU\.S\.", "U.S.", t)

    # Technical/financial acronyms (case-sensitive match so common words aren't hit)
    acro_pattern = r"\b(" + "|".join(re.escape(k) for k in _ABBREV_MAP) + r")\b"
    t = re.sub(acro_pattern, lambda m: _ABBREV_MAP[m.group(1)], t)

    # Clean repeated punctuation and whitespace inside paragraph
    t = re.sub(r",\s*,+", ", ", t)
    t = re.sub(r"\.\.+", ".", t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t


def clean_narration_for_tts(text: str) -> str:
    """Normalize narration text for clean TTS pronunciation while preserving paragraph breaks."""
    raw_paras = re.split(r"\r?\n\s*\r?\n+|\r?\n+", text.strip())
    norm_paras = [_normalize_paragraph_text(p) for p in raw_paras]
    norm_paras = [p for p in norm_paras if p]
    return "\n\n".join(norm_paras)


normalize_tts_text = clean_narration_for_tts


def _split_paragraphs_and_sentences(clean_text: str) -> list[list[str]]:
    """Split normalized text into paragraphs -> sentences without breaking on abbreviations or decimals."""
    paragraphs: list[list[str]] = []
    # Protect periods in known abbreviations and decimals with a placeholder
    protected_sentinel = "\uE000"
    for raw_para in re.split(r"\n\s*\n+", clean_text.strip()):
        p = raw_para.strip()
        if not p:
            continue
        p_safe = p
        for abbr in _NON_SPLITTING_ABBREVS:
            p_safe = p_safe.replace(abbr, abbr.replace(".", protected_sentinel))
        # Protect decimal numbers like 4.2 or 99.2
        p_safe = re.sub(r"(\d)\.(\d)", rf"\1{protected_sentinel}\2", p_safe)
        # Protect single-letter dotted initials like A.I. / D.O.J.
        p_safe = re.sub(r"\b([A-Z])\.(?=[A-Z]\.?)", rf"\1{protected_sentinel}", p_safe)
        p_safe = re.sub(r"\b([A-Z])\.(?=[a-z]?[,\s])", rf"\1{protected_sentinel}", p_safe)

        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", p_safe)
        sents = [part.replace(protected_sentinel, ".").strip() for part in parts if part.strip()]
        if sents:
            paragraphs.append(sents)
    return paragraphs


def _find_ptts_exe() -> str | None:
    env_exe = os.environ.get("PTTS_EXE", "").strip()
    if env_exe and Path(env_exe).exists():
        return env_exe
    for cand in (
        ROOT / "voice_lab" / ".venv" / "Scripts" / "ptts.exe",
        ROOT / ".venv" / "Scripts" / "ptts.exe",
    ):
        if cand.exists():
            return str(cand)
    return shutil.which("ptts")


def _synth_ptts(
    text: str,
    voice_id: str,
    raw_wav: Path,
    lang: str = "hi",
    model: str = DEFAULT_PTTS_MODEL,
    quant: str = DEFAULT_PTTS_QUANT,
) -> None:
    """Run Gradium Phonon via isolated ptts CLI subprocess (avoids in-process crashes)."""
    exe = _find_ptts_exe()
    if not exe:
        raise FileNotFoundError("ptts executable not found in voice_lab/.venv or PATH")

    cmd = [
        exe,
        "--lang", lang,
        "--model", model or DEFAULT_PTTS_MODEL,
        "--quant", quant or DEFAULT_PTTS_QUANT,
        "--voice", voice_id or "Siddharth",
        "-o", str(raw_wav),
        text,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, **_subprocess_kwargs())
    if res.returncode != 0 or not raw_wav.exists() or raw_wav.stat().st_size < 1024:
        err = (res.stderr or res.stdout or "").strip()[-300:]
        hex_code = f"0x{res.returncode & 0xFFFFFFFF:08X}"
        hint = " (non-AVX2 CPU illegal instruction)" if (res.returncode & 0xFFFFFFFF) == 0xC000001D else ""
        raise RuntimeError(f"ptts exited {res.returncode} ({hex_code}){hint}: {err}")


def _get_qwen_client():
    global _QWEN_CLIENT
    if _QWEN_CLIENT is None:
        from gradio_client import Client
        _QWEN_CLIENT = Client("Qwen/Qwen3-TTS", verbose=False)
    return _QWEN_CLIENT


def _synth_qwen3_gradio(
    text: str,
    speaker: str,
    raw_wav: Path,
    language: str = "English",
    instruct: str = "",
    model_size: str = "1.7B",
) -> None:
    """Synthesize English speech via the Qwen/Qwen3-TTS Gradio Space."""
    client = _get_qwen_client()
    style = instruct.strip() or "Calm, authoritative documentary narrator, crisp pacing and clear articulation."
    result = client.predict(
        text=text,
        language=language,
        speaker=speaker or "Ryan",
        instruct=style,
        model_size=model_size or "1.7B",
        api_name="/generate_custom_voice",
    )
    audio_path = result[0] if isinstance(result, (list, tuple)) else result
    if isinstance(audio_path, dict):
        audio_path = audio_path.get("path") or audio_path.get("url")
    src = Path(str(audio_path))
    if not src.exists():
        raise RuntimeError(f"Qwen3-TTS did not return a local audio file: {result}")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "24000", "-ac", "1", str(raw_wav)],
        check=True,
        **_subprocess_kwargs(),
    )


def _synth_deepgram(text: str, model: str, raw_wav: Path) -> None:
    """Synthesize English speech via Deepgram Aura-2 REST API or Cloudflare Workers AI Aura-2."""
    dg_model = model or "aura-2-apollo-en"
    api_key = _get_secret("DEEPGRAM_API_KEY")
    if api_key:
        url = f"https://api.deepgram.com/v1/speak?model={dg_model}&encoding=linear16&sample_rate=24000"
        req = urllib.request.Request(
            url,
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={
                "Authorization": f"Token {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw_wav.write_bytes(resp.read())
                return
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")[:240]
            raise RuntimeError(f"Deepgram HTTP {exc.code}: {body}") from exc

    # Fallback/Auto-route through configured Cloudflare Workers AI (@cf/deepgram/aura-2-en)
    cf_path = (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "cloudflare_config.json")
    if not cf_path.exists():
        raise RuntimeError("Neither DEEPGRAM_API_KEY nor cloudflare_config.json is configured")
    cf = json.loads(cf_path.read_text(encoding="utf-8"))
    aid = str(cf.get("account_id") or "").strip()
    tok = str(cf.get("api_token") or "").strip()
    if not aid or not tok:
        raise RuntimeError("cloudflare_config.json is missing account_id or api_token")

    speaker = dg_model.replace("aura-2-", "").replace("aura-", "").replace("-en", "").strip() or "apollo"
    url = f"https://api.cloudflare.com/client/v4/accounts/{aid}/ai/run/@cf/deepgram/aura-2-en"
    req = urllib.request.Request(
        url,
        data=json.dumps({"text": text, "speaker": speaker}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    tmp_mp3 = raw_wav.with_suffix(".cf.mp3")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            tmp_mp3.write_bytes(resp.read())
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp_mp3), "-ar", "24000", "-ac", "1", str(raw_wav)],
            check=True,
            **_subprocess_kwargs(),
        )
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:240]
        raise RuntimeError(f"Cloudflare Aura-2 HTTP {exc.code}: {body}") from exc
    finally:
        tmp_mp3.unlink(missing_ok=True)


_GEM_TTS_KEY_IDX = 0

def _synth_gemini_tts(text: str, voice_name: str, raw_wav: Path, instruct: str = "") -> None:
    """Synthesize authoritative 24kHz PCM speech via Gemini Native TTS across rotated keys."""
    import base64
    import wave
    global _GEM_TTS_KEY_IDX

    keys: list[str] = []
    ak = (Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2]))) / "api_keys.json")
    if ak.exists():
        try:
            d = json.loads(ak.read_text(encoding="utf-8"))
            keys = [str(k).strip() for k in (d.get("keys") or []) if str(k).strip()]
        except Exception:
            keys = []
    if not keys:
        k_env = _get_secret("GEMINI_API_KEY")
        if k_env:
            keys = [k_env]
    if not keys:
        raise RuntimeError("No Gemini API keys available for gemini_tts")

    v_name = voice_name or "Charon"
    prompt_txt = f"Read calmly, clearly, and authoritatively in a natural documentary narrator tone: {text}"
    if instruct:
        prompt_txt = f"Style ({instruct[:100]}): {text}"

    last_err = "unknown"
    for model in ("gemini-2.5-flash-preview-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-pro-preview-tts"):
        for _ in range(min(len(keys), 11)):
            idx = _GEM_TTS_KEY_IDX
            key = keys[idx % len(keys)]
            _GEM_TTS_KEY_IDX += 1
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt_txt}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": v_name}}},
                },
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                parts = ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                inline = next((p.get("inlineData") for p in parts if isinstance(p, dict) and p.get("inlineData")), None)
                if not inline or not inline.get("data"):
                    raise RuntimeError("Missing inlineData audio bytes")
                pcm = base64.b64decode(inline["data"])
                with wave.open(str(raw_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(24000)
                    wf.writeframes(pcm)
                return
            except Exception as exc:
                last_err = f"{model}: {exc}"
                continue
    raise RuntimeError(last_err)


_KOKORO_PIPES: dict[str, Any] = {}
_KOKORO_VOICE_CACHE: dict[str, Any] = {}
_KOKORO_VOICES_DIR: Path | None = None


def _kokoro_lang_for_voice(voice_spec: str, explicit_lang: str | None = None) -> str:
    if explicit_lang and explicit_lang in ("a", "b", "h"):
        return explicit_lang
    v = (voice_spec or "").strip().lower()
    if v.startswith("blend:"):
        first_part = v[6:].split(",", 1)[0].split("=", 1)[0].strip()
        v = first_part
    if v.startswith(("bm_", "bf_")):
        return "b"
    if v.startswith(("hm_", "hf_")):
        return "h"
    return "a"


def _get_kokoro_pipe(lang_code: str):
    global _KOKORO_PIPES
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    if lang_code not in _KOKORO_PIPES:
        import kokoro
        _KOKORO_PIPES[lang_code] = kokoro.KPipeline(lang_code=lang_code, repo_id="hexgrad/Kokoro-82M")
    return _KOKORO_PIPES[lang_code]


def _get_kokoro_voices_dir() -> Path:
    global _KOKORO_VOICES_DIR
    if _KOKORO_VOICES_DIR is None:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        from huggingface_hub import snapshot_download
        repo_dir = Path(snapshot_download("hexgrad/Kokoro-82M", local_files_only=True))
        _KOKORO_VOICES_DIR = repo_dir / "voices"
    return _KOKORO_VOICES_DIR


def _load_kokoro_tensor(voice_name: str):
    import torch
    key = voice_name.strip()
    if key not in _KOKORO_VOICE_CACHE:
        pt_path = _get_kokoro_voices_dir() / f"{key}.pt"
        if not pt_path.exists():
            raise FileNotFoundError(f"Kokoro voice tensor not found: {pt_path}")
        _KOKORO_VOICE_CACHE[key] = torch.load(pt_path, map_location="cpu", weights_only=True)
    return _KOKORO_VOICE_CACHE[key]


def _resolve_kokoro_voice(voice_spec: str):
    """Resolve a single speaker ID or weighted `blend:v1=w1,v2=w2` spec into a cached tensor."""
    spec = (voice_spec or "am_michael").strip()
    if spec in _KOKORO_VOICE_CACHE:
        return _KOKORO_VOICE_CACHE[spec]
    if not spec.lower().startswith("blend:"):
        return _load_kokoro_tensor(spec)

    body = spec.split(":", 1)[1].strip()
    parts = [p.strip() for p in body.split(",") if p.strip()]
    if not parts:
        raise ValueError(f"Invalid Kokoro blend spec: {voice_spec!r}")
    terms: list[tuple[str, float]] = []
    for part in parts:
        if "=" not in part:
            raise ValueError(f"Blend term missing '=' weight: {part!r}")
        name, wt_s = part.split("=", 1)
        terms.append((name.strip(), float(wt_s.strip())))
    total_w = sum(w for _, w in terms)
    if total_w <= 0:
        raise ValueError(f"Blend weights must sum > 0: {voice_spec!r}")
    blended = None
    for name, w in terms:
        t = _load_kokoro_tensor(name) * (w / total_w)
        blended = t if blended is None else (blended + t)
    _KOKORO_VOICE_CACHE[spec] = blended
    return blended


def _estimate_tokens(text: str) -> int:
    words = re.findall(r"\S+", text)
    return max(1, int(round(len(words) * 1.35))) if words else 0


def _split_long_clause(sent: str, hard_cap: int = 320) -> list[str]:
    """Split an extra-long sentence on clause boundaries so Kokoro never exceeds hard_cap tokens."""
    if _estimate_tokens(sent) <= hard_cap:
        return [sent]
    clauses = re.split(r"(?<=[,;:])\s+", sent)
    out: list[str] = []
    buf: list[str] = []
    buf_tok = 0
    for cl in clauses:
        ct = _estimate_tokens(cl)
        if buf and buf_tok + ct > 200:
            out.append(" ".join(buf))
            buf = [cl]
            buf_tok = ct
        else:
            buf.append(cl)
            buf_tok += ct
    if buf:
        out.append(" ".join(buf))
    return out


def _goldilocks_chunk_sentences(
    sents: list[str],
    min_tokens: int = 24,
    target_tokens: int = 160,
    max_tokens: int = 240,
    hard_cap: int = 320,
) -> list[str]:
    """
    Pack sentences into Goldilocks chunks (~100-200 tokens / ~2-3 medium sentences),
    avoiding <20-token fragments and >350-token long rushes.
    """
    expanded: list[str] = []
    for s in sents:
        expanded.extend(_split_long_clause(s, hard_cap=hard_cap))

    chunks: list[str] = []
    cur: list[str] = []
    cur_tok = 0
    for sent in expanded:
        st = _estimate_tokens(sent)
        if cur and (cur_tok + st > max_tokens or (cur_tok >= target_tokens and cur_tok + st > target_tokens + 40)):
            chunks.append(" ".join(cur))
            cur = [sent]
            cur_tok = st
        else:
            cur.append(sent)
            cur_tok += st
    if cur:
        # Merge trailing tiny <20-token fragment with previous chunk if safely under hard_cap
        if chunks and cur_tok < min_tokens and _estimate_tokens(chunks[-1]) + cur_tok <= hard_cap:
            chunks[-1] = chunks[-1] + " " + " ".join(cur)
        else:
            chunks.append(" ".join(cur))
    return chunks


def _trim_chunk_silence(aud: np.ndarray, sr: int = 24000, thresh: float = 0.0022, pad_ms: float = 16.0) -> np.ndarray:
    """Trim excessive leading/trailing Kokoro silence while preserving smooth decay tails."""
    if len(aud) == 0:
        return aud
    idx = np.where(np.abs(aud) > thresh)[0]
    if len(idx) == 0:
        return aud[: min(len(aud), int(0.05 * sr))]
    pad = int((pad_ms / 1000.0) * sr)
    start = max(0, int(idx[0]) - pad)
    end = min(len(aud), int(idx[-1]) + pad + 1)
    out = aud[start:end].astype(np.float32, copy=True)
    fade = min(int(0.005 * sr), len(out) // 4)
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
    return out


def _synth_kokoro(
    text: str,
    voice_name: str,
    speed: float,
    raw_wav: Path,
    lang_code: str | None = None,
    sentence_pause_ms: int = 250,
    paragraph_pause_ms: int = 550,
) -> None:
    """Offline CPU synthesis via cached Kokoro-82M & voice tensors with Goldilocks chunking."""
    v_spec = (voice_name or "am_michael").strip()
    lc = _kokoro_lang_for_voice(v_spec, lang_code)
    pipe = _get_kokoro_pipe(lc)
    voice_tensor = _resolve_kokoro_voice(v_spec)
    sp = max(0.85, min(1.25, float(speed)))
    sr = 24000

    paragraphs = _split_paragraphs_and_sentences(text)
    if not paragraphs:
        raise RuntimeError("Kokoro received empty text")

    sent_gap = np.zeros(int((max(180, min(400, int(sentence_pause_ms))) / 1000.0) * sr), dtype=np.float32)
    para_gap = np.zeros(int((max(420, min(800, int(paragraph_pause_ms))) / 1000.0) * sr), dtype=np.float32)
    lead_gap = np.zeros(int(0.05 * sr), dtype=np.float32)
    tail_gap = np.zeros(int(0.14 * sr), dtype=np.float32)

    pieces: list[np.ndarray] = [lead_gap]
    for p_idx, sents in enumerate(paragraphs):
        if p_idx > 0:
            pieces.append(para_gap)
        chunks = _goldilocks_chunk_sentences(sents)
        for c_idx, chunk_txt in enumerate(chunks):
            if c_idx > 0:
                pieces.append(sent_gap)
            sub_chunks = [np.asarray(aud, dtype=np.float32) for _, _, aud in pipe(chunk_txt, voice=voice_tensor, speed=sp)]
            if not sub_chunks:
                continue
            merged = np.concatenate(sub_chunks)
            pieces.append(_trim_chunk_silence(merged, sr=sr))

    if len(pieces) <= 1:
        raise RuntimeError("Kokoro returned empty audio")
    pieces.append(tail_gap)
    sf.write(str(raw_wav), np.concatenate(pieces), sr)


def _speed_to_edge_rate(speed: float) -> str:
    pct = int(round((float(speed) - 1.0) * 100))
    pct = max(-40, min(40, pct))
    return f"{pct:+d}%"


def _synth_edge_tts(text: str, voice_name: str, speed: float, raw_wav: Path, pitch: str = "+0Hz") -> None:
    """Zero-cost cloud TTS via edge-tts (supports Hindi and English fallback)."""
    import edge_tts

    tmp_mp3 = raw_wav.with_suffix(".edge.mp3")
    rate = _speed_to_edge_rate(speed)
    clean_pitch = pitch.strip() if pitch and pitch.strip() else "+0Hz"

    async def _run():
        comm = edge_tts.Communicate(text, voice=voice_name, rate=rate, pitch=clean_pitch)
        await comm.save(str(tmp_mp3))

    try:
        try:
            asyncio.get_running_loop()
            # Avoid nested event-loop collision if called from an async context.
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(lambda: asyncio.run(_run())).result(timeout=90)
        except RuntimeError:
            asyncio.run(_run())

        if not tmp_mp3.exists() or tmp_mp3.stat().st_size < 512:
            raise RuntimeError("edge-tts generated empty audio")
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp_mp3), "-ar", "24000", "-ac", "1", str(raw_wav)],
            check=True,
            **_subprocess_kwargs(),
        )
    finally:
        tmp_mp3.unlink(missing_ok=True)


def _synth_single_provider(
    provider: str,
    voice_arg: str,
    clean_text: str,
    raw_wav: Path,
    speed: float,
    channel_cfg: dict[str, Any] | None,
) -> None:
    cfg = channel_cfg or {}
    if provider in ("qwen3", "qwen"):
        _synth_qwen3_gradio(
            clean_text,
            voice_arg or str(cfg.get("qwen_speaker") or "Ryan"),
            raw_wav,
            language="English",
            instruct=str(cfg.get("qwen_instruct") or ""),
            model_size=str(cfg.get("qwen_model_size") or "1.7B"),
        )
        return
    if provider == "deepgram":
        _synth_deepgram(clean_text, voice_arg or str(cfg.get("deepgram_model") or "aura-2-apollo-en"), raw_wav)
        return
    if provider == "gemini_tts":
        _synth_gemini_tts(
            clean_text,
            voice_arg or str(cfg.get("gemini_voice") or "Charon"),
            raw_wav,
            instruct=str(cfg.get("qwen_instruct") or ""),
        )
        return
    if provider == "kokoro":
        prof = get_channel_voice_profile(cfg)
        v_name = voice_arg or prof["kokoro_voice"]
        _synth_kokoro(
            clean_text,
            v_name,
            speed,
            raw_wav,
            lang_code=prof["lang_code"],
            sentence_pause_ms=int(prof["sentence_pause_ms"]),
            paragraph_pause_ms=int(prof["paragraph_pause_ms"]),
        )
        return
    if provider == "edge":
        raise RuntimeError("edge-tts is disabled in the active 5-channel cloud TTS pipeline")
    raise ValueError(f"Unsupported TTS provider: {provider!r}")


def _resolve_provider_chain(voice_spec: str, channel_cfg: dict[str, Any] | None) -> list[tuple[str, str]]:
    cfg = channel_cfg or {}
    prim_prov = ""
    prim_arg = ""
    env_override = os.environ.get("TTS_CHAIN_OVERRIDE", "").strip()
    if env_override:
        chain = [p.strip().lower() for p in env_override.split(",") if p.strip().lower() in ("qwen3", "qwen", "deepgram", "gemini_tts", "kokoro")]
    else:
        if ":" in voice_spec:
            prim_prov, prim_arg = voice_spec.split(":", 1)
            prim_prov = prim_prov.strip().lower()
            prim_arg = prim_arg.strip()
        else:
            prim_prov = str(cfg.get("tts_provider") or "kokoro").strip().lower()
            prim_arg = voice_spec.strip()

        if prim_prov in ("ptts", "edge"):
            prim_prov = "deepgram"
            prim_arg = str(cfg.get("deepgram_model") or "aura-2-apollo-en")

        raw_chain = [str(p).strip().lower() for p in (cfg.get("tts_chain") or ["kokoro", "deepgram", "gemini_tts"])]
        chain = [p for p in raw_chain if p in ("qwen3", "qwen", "deepgram", "gemini_tts", "kokoro")]
        if prim_prov not in chain:
            chain.insert(0, prim_prov)
        for fb in ("gemini_tts", "kokoro"):
            if fb not in chain:
                chain.append(fb)

    pairs: list[tuple[str, str]] = []
    for p in chain:
        use_prim = (p == prim_prov and bool(prim_arg))
        if p in ("qwen3", "qwen"):
            pairs.append(("qwen3", prim_arg if use_prim else str(cfg.get("qwen_speaker") or "Ryan")))
        elif p == "deepgram":
            pairs.append(("deepgram", prim_arg if use_prim else str(cfg.get("deepgram_model") or "aura-2-apollo-en")))
        elif p == "gemini_tts":
            pairs.append(("gemini_tts", prim_arg if use_prim else str(cfg.get("gemini_voice") or "Charon")))
        elif p == "kokoro":
            pairs.append(("kokoro", prim_arg if use_prim else str(cfg.get("kokoro_voice") or "am_michael")))
    return pairs


def measure_loudness_ebur128(audio_path: Path) -> dict[str, float]:
    """Measure integrated LUFS, LRA, and True Peak (dBTP) using FFmpeg ebur128."""
    res = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(audio_path),
            "-af", "ebur128=peak=true", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=True, **_subprocess_kwargs(),
    )
    txt = (res.stderr or "") + "\n" + (res.stdout or "")
    m_i = re.findall(r"\bI:\s*([-+]?\d+(?:\.\d+)?)\s*LUFS", txt)
    m_lra = re.findall(r"\bLRA:\s*([-+]?\d+(?:\.\d+)?)\s*LU", txt)
    m_tp = re.findall(r"\bPeak:\s*([-+]?\d+(?:\.\d+)?)\s*dBFS", txt)
    return {
        "integrated_lufs": float(m_i[-1]) if m_i else -99.0,
        "lra": float(m_lra[-1]) if m_lra else 0.0,
        "true_peak_dbtp": float(m_tp[-1]) if m_tp else -99.0,
    }


def master_audio_two_pass_loudnorm(
    in_audio: Path,
    out_audio: Path,
    pre_filter: str = "",
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 9.0,
    sample_rate: int = 44100,
    channels: int = 2,
) -> Path:
    """Master audio to exact target LUFS and True Peak using two-pass FFmpeg loudnorm."""
    in_audio = Path(in_audio)
    out_audio = Path(out_audio)
    out_audio.parent.mkdir(parents=True, exist_ok=True)

    chain_prefix = f"{pre_filter}," if pre_filter else ""
    pass1_af = f"{chain_prefix}loudnorm=I={target_lufs:.1f}:TP={target_tp:.1f}:LRA={target_lra:.1f}:print_format=json"
    p1 = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(in_audio), "-af", pass1_af, "-f", "null", "-"],
        capture_output=True, text=True, check=True, **_subprocess_kwargs(),
    )
    stderr_txt = p1.stderr or ""
    json_matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_txt, flags=re.DOTALL)
    if json_matches:
        stats = json.loads(json_matches[-1])
        ln_filter = (
            f"loudnorm=I={target_lufs:.1f}:TP={target_tp:.1f}:LRA={target_lra:.1f}:linear=true:"
            f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
            f"measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}:"
            f"offset={stats['target_offset']}"
        )
    else:
        ln_filter = f"loudnorm=I={target_lufs:.1f}:TP={target_tp:.1f}:LRA={target_lra:.1f}"

    codec_args = (
        ["-c:a", "aac", "-b:a", "192k"]
        if out_audio.suffix.lower() in (".m4a", ".mp4")
        else ["-c:a", "pcm_s16le", "-ar", str(sample_rate), "-ac", str(channels)]
    )
    tmp_out = out_audio.with_name(f"{out_audio.stem}.ln_tmp{out_audio.suffix}")
    tmp_trim = out_audio.with_name(f"{out_audio.stem}.trim_tmp{out_audio.suffix}")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(in_audio), "-af", f"{chain_prefix}{ln_filter}"]
            + codec_args + [str(tmp_out)],
            check=True, **_subprocess_kwargs(),
        )
        eb = measure_loudness_ebur128(tmp_out)
        delta_lu = target_lufs - eb["integrated_lufs"]
        if abs(delta_lu) > 0.25 and eb["integrated_lufs"] > -70.0:
            lim_lin = 10.0 ** (min(target_tp, -1.55) / 20.0)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp_out),
                    "-af", f"volume={delta_lu:+.2f}dB,alimiter=limit={lim_lin:.4f}:level=false",
                ] + codec_args + [str(tmp_trim)],
                check=True, **_subprocess_kwargs(),
            )
            shutil.move(str(tmp_trim), str(out_audio))
        else:
            shutil.move(str(tmp_out), str(out_audio))
    finally:
        tmp_out.unlink(missing_ok=True)
        tmp_trim.unlink(missing_ok=True)
    return out_audio


def synthesize_voice_wav(
    text: str,
    voice_spec: str,
    out_wav: Path,
    speed: float = 1.0,
    master: bool = True,
    channel_cfg: dict[str, Any] | None = None,
    sample_rate: int = 44100,
    channels: int = 2,
    checkpoint_dir: Path | str | None = None,
    chunk_index: int | None = None,
) -> Path:
    """
    Synthesize narration using locally locked Kokoro voices or configured fallback chain.

    Supported `voice_spec` formats:
      - 'kokoro:am_michael', 'kokoro:am_adam', 'kokoro:am_puck', 'kokoro:af_bella', 'kokoro:bm_george'
      - 'qwen3:Ryan', 'deepgram:aura-2-apollo-en', 'gemini_tts:Charon'
    When `channel_cfg` supplies `tts_chain`, failed providers fall back automatically.
    When `checkpoint_dir` and `chunk_index` are provided, completed chunks are skipped
    and newly generated chunks are atomically verified with ffprobe before marking done.
    """
    out_wav = Path(out_wav)
    use_ckpt = checkpoint_dir is not None and chunk_index is not None
    if use_ckpt:
        from src.orchestrator.checkpoint_manager import atomic_finalize_media, is_chunk_done, mark_chunk_done

        if is_chunk_done(checkpoint_dir, int(chunk_index), out_wav):
            return out_wav

    clean_text = clean_narration_for_tts(text)
    if not clean_text:
        raise ValueError("Cannot synthesize empty narration text")

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = out_wav.with_name(f"{out_wav.stem}_raw.wav")
    target_wav = out_wav.with_name(f"{out_wav.stem}.tmp.wav") if use_ckpt else out_wav
    attempts = _resolve_provider_chain(voice_spec, channel_cfg)

    errors: list[str] = []
    used_provider = None
    for idx, (prov, arg) in enumerate(attempts):
        raw_wav.unlink(missing_ok=True)
        try:
            _synth_single_provider(prov, arg, clean_text, raw_wav, speed, channel_cfg)
            if raw_wav.exists() and raw_wav.stat().st_size > 1024:
                used_provider = f"{prov}:{arg}"
                break
            raise RuntimeError("produced empty audio")
        except Exception as exc:
            errors.append(f"{prov} -> {exc}")
            if idx < len(attempts) - 1:
                print(f"  [TTS FALLBACK] {prov} failed ({exc}); trying {attempts[idx + 1][0]}...", flush=True)

    if not used_provider:
        raise RuntimeError("All TTS providers failed: " + " | ".join(errors))

    try:
        used_prov_name = used_provider.split(":", 1)[0]
        pre_filters: list[str] = []
        if used_prov_name in ("deepgram", "gemini_tts") and abs(float(speed) - 1.0) > 0.015:
            sp_c = max(0.82, min(1.25, float(speed)))
            pre_filters.append(f"atempo={sp_c:.3f}")
        if master:
            pre_filters.append(BROADCAST_EQ_CHAIN)
            master_audio_two_pass_loudnorm(
                raw_wav, target_wav,
                pre_filter=",".join(pre_filters),
                target_lufs=-14.0, target_tp=-1.5, target_lra=9.0,
                sample_rate=sample_rate, channels=channels,
            )
        else:
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_wav)]
            if pre_filters:
                cmd += ["-af", ",".join(pre_filters)]
            cmd += ["-c:a", "pcm_s16le", "-ar", str(sample_rate), "-ac", str(channels), str(target_wav)]
            subprocess.run(cmd, check=True, **_subprocess_kwargs())

        if use_ckpt:
            atomic_finalize_media(target_wav, out_wav, media_type="audio", verify=True)
            mark_chunk_done(checkpoint_dir, int(chunk_index), out_wav, verify=False)
    finally:
        raw_wav.unlink(missing_ok=True)
        if use_ckpt and target_wav.exists():
            target_wav.unlink(missing_ok=True)

    return out_wav


def synthesize_channel_voice_wav(
    text: str,
    channel_cfg: dict[str, Any],
    out_wav: Path,
    master: bool = True,
    sample_rate: int = 44100,
    channels: int = 2,
    checkpoint_dir: Path | str | None = None,
    chunk_index: int | None = None,
) -> Path:
    """Convenience wrapper that reads `voice` and `tts_speed` directly from a channel config."""
    prof = get_channel_voice_profile(channel_cfg)
    voice_spec = str(channel_cfg.get("voice") or f"kokoro:{prof['kokoro_voice']}")
    speed = float(channel_cfg.get("speed") or channel_cfg.get("tts_speed") or prof["speed"])
    return synthesize_voice_wav(
        text=text,
        voice_spec=voice_spec,
        out_wav=out_wav,
        speed=speed,
        master=master,
        channel_cfg=channel_cfg,
        sample_rate=sample_rate,
        channels=channels,
        checkpoint_dir=checkpoint_dir,
        chunk_index=chunk_index,
    )


def get_wav_duration(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def make_subtle_bed_and_mix(voice_wav: Path, out_audio: Path, add_bed: bool = False, bed_gain: float = 0.0) -> Path:
    """Clean pass-through two-pass loudnorm master (continuous beds permanently disabled for zero hum)."""
    return master_audio_two_pass_loudnorm(
        voice_wav, out_audio,
        pre_filter=BROADCAST_EQ_CHAIN,
        target_lufs=-14.0, target_tp=-1.5, target_lra=9.0,
    )


# ---------------------------------------------------------------------------
# Channel-Specific Discrete Spot-SFX Engine (Zero Continuous Hum / Zero Drone)
# ---------------------------------------------------------------------------

def _apply_edge_envelope(sig: np.ndarray, sr: int, fade_in_ms: float = 4.0, fade_out_ms: float = 12.0) -> np.ndarray:
    """Ensure every isolated foley hit starts and ends at exact 0.0 (zero click, zero bleed)."""
    out = sig.astype(np.float32, copy=True)
    fi = min(len(out) // 3, max(1, int((fade_in_ms / 1000.0) * sr)))
    fo = min(len(out) // 2, max(1, int((fade_out_ms / 1000.0) * sr)))
    if fi > 1:
        out[:fi] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(fi, dtype=np.float32) / fi))
    if fo > 1:
        out[-fo:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(fo, dtype=np.float32) / fo))
    out[0] = 0.0
    out[-1] = 0.0
    return out


def _synth_spot_sfx_hit(sound_name: str, sr: int = 44100, rng: np.random.Generator | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize a single discrete stereo spot-SFX hit with exact finite duration."""
    if rng is None:
        rng = np.random.default_rng(2026)

    def _band_noise(ns: int, lo_k: int, hi_k: int) -> np.ndarray:
        noise = rng.uniform(-1.0, 1.0, ns).astype(np.float32)
        k1 = np.exp(-np.arange(lo_k, dtype=np.float32) / max(1.0, lo_k / 3.5)); k1 /= k1.sum()
        k2 = np.exp(-np.arange(hi_k, dtype=np.float32) / max(1.0, hi_k / 3.5)); k2 /= k2.sum()
        return np.convolve(noise, k1, mode="same") - np.convolve(noise, k2, mode="same")

    if sound_name == "ticker_click":
        dur = 0.036
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        sig = (
            np.sin(2.0 * np.pi * 1540.0 * t) * 0.60
            + np.sin(2.0 * np.pi * 3080.0 * t) * 0.28
            + rng.uniform(-1.0, 1.0, ns).astype(np.float32) * 0.12
        ) * np.exp(-t * 125.0) * 0.22
        sig = _apply_edge_envelope(sig, sr, 1.5, 6.0)
        return sig * 0.98, sig * 1.02

    if sound_name == "paper_slide":
        dur = 0.22
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        bp = _band_noise(ns, 8, 28)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * (0.75 + 0.25 * np.sin(2.0 * np.pi * 14.0 * t))
        sig = _apply_edge_envelope(bp * env * 0.36, sr, 8.0, 18.0)
        return sig * 1.05, sig * 0.95

    if sound_name == "broadcast_whoosh":
        dur = 0.26
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        noise = rng.uniform(-1.0, 1.0, ns).astype(np.float32)
        k = np.exp(-np.arange(36, dtype=np.float32) / 9.0); k /= k.sum()
        lp = np.convolve(noise, k, mode="same")
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * np.exp(-t * 4.2)
        f_sw = 135.0 * np.exp(-t * 10.0) + 48.0
        tone = np.sin(np.cumsum(2.0 * np.pi * f_sw / sr)) * np.exp(-t * 12.0) * 0.22
        sig = _apply_edge_envelope((lp * env * 0.95 + tone) * 0.26, sr, 10.0, 22.0)
        return sig * 0.96, sig * 1.04

    if sound_name == "ledger_thud":
        dur = 0.28
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        f = 96.0 * np.exp(-t * 8.5) + 38.0
        body = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 9.0)
        felt = _band_noise(ns, 14, 40) * np.exp(-t * 32.0) * 0.35
        sig = _apply_edge_envelope((body + felt) * 0.32, sr, 2.0, 20.0)
        return sig, sig

    if sound_name == "mouse_click":
        dur = 0.068
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        s1 = (np.sin(2.0 * np.pi * 1680.0 * t) * 0.65 + np.sin(2.0 * np.pi * 840.0 * t) * 0.35) * np.exp(-t * 130.0)
        s2_idx = int(0.028 * sr)
        s2 = np.zeros(ns, dtype=np.float32)
        if s2_idx < ns:
            t2 = t[: ns - s2_idx]
            s2[s2_idx:] = (np.sin(2.0 * np.pi * 1040.0 * t2) * 0.70) * np.exp(-t2 * 135.0) * 0.68
        sig = _apply_edge_envelope((s1 + s2) * 0.20, sr, 1.5, 6.0)
        return sig * 0.97, sig * 1.03

    if sound_name == "keystrokes":
        dur = 0.56
        ns = int(dur * sr)
        sig = np.zeros(ns, dtype=np.float32)
        for ki in range(6):
            off = int((0.02 + ki * 0.082) * sr)
            klen = int(0.032 * sr)
            if off + klen >= ns:
                break
            tk = np.arange(klen, dtype=np.float32) / sr
            pitch = 1040.0 + float((ki * 97) % 240)
            hit = (np.sin(2.0 * np.pi * pitch * tk) * 0.55 + rng.uniform(-1.0, 1.0, klen).astype(np.float32) * 0.20) * np.exp(-tk * 130.0)
            sig[off: off + klen] += _apply_edge_envelope(hit * 0.16, sr, 1.0, 5.0)
        sig = _apply_edge_envelope(sig, sr, 2.0, 12.0)
        return sig * 1.02, sig * 0.98

    if sound_name == "ui_card_pop":
        dur = 0.075
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        f = 540.0 + 440.0 * (1.0 - np.exp(-t * 36.0))
        sig = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 34.0) * 0.20
        sig = _apply_edge_envelope(sig, sr, 2.0, 10.0)
        return sig * 0.98, sig * 1.02

    if sound_name in ("highlight_sweep", "highlighter_sweep"):
        dur = 0.21
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        bp = _band_noise(ns, 14, 42)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi)
        tone = np.sin(2.0 * np.pi * (880.0 + 340.0 * (t / dur)) * t) * 0.08 * env
        sig = _apply_edge_envelope((bp * env * 1.65 + tone) * 0.22, sr, 8.0, 18.0)
        return sig * 1.04, sig * 0.96

    if sound_name == "airy_whoosh":
        dur = 0.24
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        bp = _band_noise(ns, 10, 46)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * np.exp(-t * 3.8)
        f_sw = 185.0 * np.exp(-t * 10.5) + 56.0
        tone = np.sin(np.cumsum(2.0 * np.pi * f_sw / sr)) * np.exp(-t * 13.0) * 0.18
        sig = _apply_edge_envelope((bp * env * 1.35 + tone) * 0.23, sr, 10.0, 22.0)
        return sig * 0.95, sig * 1.05

    if sound_name == "bento_click":
        dur = 0.048
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        snap = np.sin(2.0 * np.pi * 1950.0 * t) * np.exp(-t * 140.0) * 0.55
        thock = np.sin(2.0 * np.pi * 760.0 * t) * np.exp(-t * 95.0) * 0.45
        sig = _apply_edge_envelope((snap + thock) * 0.22, sr, 1.2, 6.0)
        return sig, sig

    if sound_name == "price_slash":
        dur = 0.19
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        bp = _band_noise(ns, 6, 26)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * np.exp(-t * 5.2)
        f_sw = 920.0 * np.exp(-t * 16.0) + 180.0
        blade = np.sin(np.cumsum(2.0 * np.pi * f_sw / sr)) * np.exp(-t * 18.0) * 0.25
        sig = _apply_edge_envelope((bp * env * 1.55 + blade) * 0.24, sr, 4.0, 16.0)
        return sig * 1.06, sig * 0.94

    if sound_name == "catch_stamp":
        dur = 0.26
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        f = 118.0 * np.exp(-t * 9.0) + 42.0
        body = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 8.5)
        punch = np.sin(2.0 * np.pi * 185.0 * t) * np.exp(-t * 45.0) * 0.30
        sig = _apply_edge_envelope((body + punch) * 0.30, sr, 2.0, 20.0)
        return sig, sig

    if sound_name == "check_pop":
        dur = 0.12
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        s1 = np.sin(2.0 * np.pi * 740.0 * t) * np.exp(-t * 55.0) * 0.55
        s2_idx = int(0.042 * sr)
        s2 = np.zeros(ns, dtype=np.float32)
        if s2_idx < ns:
            t2 = t[: ns - s2_idx]
            s2[s2_idx:] = np.sin(2.0 * np.pi * 1110.0 * t2) * np.exp(-t2 * 45.0) * 0.70
        sig = _apply_edge_envelope((s1 + s2) * 0.19, sr, 2.0, 10.0)
        return sig * 0.97, sig * 1.03

    if sound_name == "paper_rustle":
        dur = 0.21
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        hp = _band_noise(ns, 8, 22)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * (0.65 + 0.35 * np.sin(2.0 * np.pi * 22.0 * t))
        sig = _apply_edge_envelope(hp * env * 0.38, sr, 8.0, 18.0)
        return sig * 1.05, sig * 0.95

    if sound_name == "shutter_click":
        dur = 0.062
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        snap1 = (rng.uniform(-1.0, 1.0, ns).astype(np.float32) * 0.55 + np.sin(2.0 * np.pi * 1820.0 * t) * 0.45) * np.exp(-t * 155.0)
        s2_idx = int(0.025 * sr)
        snap2 = np.zeros(ns, dtype=np.float32)
        if s2_idx < ns:
            t2 = t[: ns - s2_idx]
            snap2[s2_idx:] = (rng.uniform(-1.0, 1.0, len(t2)).astype(np.float32) * 0.45 + np.sin(2.0 * np.pi * 1450.0 * t2) * 0.45) * np.exp(-t2 * 150.0) * 0.65
        sig = _apply_edge_envelope((snap1 + snap2) * 0.22, sr, 1.2, 6.0)
        return sig, sig

    if sound_name == "air_swell":
        dur = 0.38
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        noise = rng.uniform(-1.0, 1.0, ns).astype(np.float32)
        k = np.exp(-np.arange(64, dtype=np.float32) / 16.0); k /= k.sum()
        lp = np.convolve(noise, k, mode="same")
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) ** 1.4
        sub = np.sin(2.0 * np.pi * 72.0 * t) * env * 0.14
        sig = _apply_edge_envelope((lp * env * 1.15 + sub) * 0.24, sr, 24.0, 32.0)
        return sig * 0.96, sig * 1.04

    if sound_name == "rubber_stamp":
        dur = 0.32
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        f = 86.0 * np.exp(-t * 7.5) + 34.0
        thump = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 7.2)
        smack = (_band_noise(ns, 6, 20) * 0.6 + np.sin(2.0 * np.pi * 240.0 * t) * 0.4) * np.exp(-t * 48.0) * 0.55
        sig = _apply_edge_envelope((thump + smack) * 0.34, sr, 1.5, 22.0)
        return sig, sig

    if sound_name == "redaction_rip":
        dur = 0.19
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        hp = _band_noise(ns, 5, 18)
        env = np.sin(np.clip(t / dur, 0.0, 1.0) * np.pi) * (0.6 + 0.4 * np.sin(2.0 * np.pi * 38.0 * t))
        sig = _apply_edge_envelope(hp * env * 0.38, sr, 4.0, 14.0)
        return sig * 1.06, sig * 0.94

    if sound_name == "swift_tick":
        dur = 0.028
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        sig = (np.sin(2.0 * np.pi * 2180.0 * t) * 0.72 + np.sin(2.0 * np.pi * 4360.0 * t) * 0.20) * np.exp(-t * 165.0) * 0.18
        sig = _apply_edge_envelope(sig, sr, 1.0, 5.0)
        return sig * 0.97, sig * 1.03

    if sound_name == "audit_ping":
        dur = 0.18
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        sig = (np.sin(2.0 * np.pi * 1320.0 * t) * 0.68 + np.sin(2.0 * np.pi * 2640.0 * t) * 0.22) * np.exp(-t * 24.0) * 0.19
        sig = _apply_edge_envelope(sig, sr, 2.0, 16.0)
        return sig, sig

    if sound_name == "collapse_thud":
        dur = 0.42
        ns = int(dur * sr)
        t = np.arange(ns, dtype=np.float32) / sr
        f = 78.0 * np.exp(-t * 5.8) + 30.0
        body = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 5.8)
        punch = np.sin(2.0 * np.pi * 135.0 * t) * np.exp(-t * 32.0) * 0.28
        sig = _apply_edge_envelope((body + punch) * 0.36, sr, 2.0, 26.0)
        return sig, sig

    # Default clean fallback tick
    return _synth_spot_sfx_hit("ticker_click", sr=sr, rng=rng)


def render_channel_sfx_track(
    channel_key: str,
    out_wav: Path,
    total_dur: float,
    cues: list[dict[str, Any]] | None = None,
    sample_rate: int = 44100,
) -> tuple[Path, list[tuple[float, float]]]:
    """
    Render a discrete, channel-tailored spot-SFX stereo WAV track with pure digital silence
    (exact 0 samples, <= -120 dBFS) across all gaps between spot triggers.
    Returns `(out_wav, active_windows)` where `active_windows` is a list of `(start_s, end_s)`.
    """
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    n_samples = max(sample_rate, int(math.ceil(float(total_dur) * sample_rate)))
    left = np.zeros(n_samples, dtype=np.float32)
    right = np.zeros(n_samples, dtype=np.float32)
    rng = np.random.default_rng(2026 + sum(ord(c) for c in channel_key))

    canon_key = _canonical_channel_key(channel_key)
    palette = CHANNEL_SFX_PALETTES.get(canon_key, CHANNEL_SFX_PALETTES["archival_demo"])
    if not cues:
        defaults = palette["default_cues"]
        cues = [
            {"time": max(0.35, total_dur * 0.12), "sound": defaults[0], "gain": 0.90},
            {"time": max(1.00, total_dur * 0.48), "sound": defaults[1 % len(defaults)], "gain": 0.95},
            {"time": max(1.80, total_dur * 0.82), "sound": defaults[2 % len(defaults)], "gain": 1.00},
        ]

    active_windows: list[tuple[float, float]] = []
    for cue in cues:
        t0 = float(cue.get("time", 0.0))
        sound_name = str(cue.get("sound") or palette["default_cues"][0])
        gain = float(cue.get("gain", 1.0))
        sig_l, sig_r = _synth_spot_sfx_hit(sound_name, sr=sample_rate, rng=rng)
        s0 = int(round(t0 * sample_rate))
        if s0 >= n_samples or s0 + len(sig_l) <= 0:
            continue
        a = max(0, s0)
        b = min(n_samples, s0 + len(sig_l))
        sa = a - s0
        sb = sa + (b - a)
        left[a:b] += sig_l[sa:sb] * gain
        right[a:b] += sig_r[sa:sb] * gain
        active_windows.append((a / float(sample_rate), b / float(sample_rate)))

    l16 = np.clip(np.tanh(left) * 30500.0, -32767, 32767).astype("<i2")
    r16 = np.clip(np.tanh(right) * 30500.0, -32767, 32767).astype("<i2")
    stereo = np.empty(n_samples * 2, dtype="<i2")
    stereo[0::2] = l16
    stereo[1::2] = r16
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(stereo.tobytes())
    return out_wav, active_windows


def build_channel_sfx_wav(
    channel_key: str,
    out_wav: Path,
    total_dur: float,
    cues: list[dict[str, Any]] | None = None,
    sample_rate: int = 44100,
) -> Path:
    """Write a discrete channel spot-SFX WAV and return its path."""
    path, _ = render_channel_sfx_track(channel_key, out_wav, total_dur, cues=cues, sample_rate=sample_rate)
    return path


def measure_sfx_gap_floor_dbfs(
    sfx_wav: Path,
    active_windows: list[tuple[float, float]] | None = None,
    margin_s: float = 0.02,
) -> float:
    """Measure the maximum RMS noise floor (dBFS) across all gaps between spot-SFX hits."""
    data, sr = sf.read(str(sfx_wav), dtype="float32", always_2d=True)
    n = len(data)
    mask = np.ones(n, dtype=bool)
    for t_start, t_end in (active_windows or []):
        a = max(0, int((t_start - margin_s) * sr))
        b = min(n, int((t_end + margin_s) * sr))
        mask[a:b] = False
    gap_samples = data[mask]
    if len(gap_samples) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(gap_samples ** 2)))
    if rms <= 1e-6:
        return -120.0
    return float(20.0 * math.log10(rms))


def mix_voice_and_sfx_wav(
    voice_wav: Path,
    sfx_wav: Path,
    out_wav: Path,
    sfx_below_voice_db: float = 18.0,
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
) -> Path:
    """
    Calibrate discrete spot-SFX ~16-20 dB below voice, mix cleanly without adding any bed,
    and master to exact target LUFS (-14.0 +/- 0.5 LU) & <= -1.0 dBTP via two-pass loudnorm.
    """
    voice_wav = Path(voice_wav)
    sfx_wav = Path(sfx_wav)
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    v_data, v_sr = sf.read(str(voice_wav), dtype="float32", always_2d=True)
    s_data, s_sr = sf.read(str(sfx_wav), dtype="float32", always_2d=True)

    v_mono = np.mean(v_data, axis=1)
    v_active = v_mono[np.abs(v_mono) > 0.005]
    v_rms = float(np.sqrt(np.mean(v_active ** 2))) if len(v_active) else 0.08

    s_mono = np.mean(s_data, axis=1)
    s_active = s_mono[np.abs(s_mono) > 0.001]
    if len(s_active):
        s_rms = float(np.sqrt(np.mean(s_active ** 2)))
        desired_s_rms = v_rms * (10.0 ** (-float(sfx_below_voice_db) / 20.0))
        sfx_scale = max(0.05, min(1.5, desired_s_rms / max(1e-6, s_rms)))
    else:
        sfx_scale = 1.0

    tmp_mix = out_wav.with_name(f"{out_wav.stem}.premix.wav")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(voice_wav), "-i", str(sfx_wav),
                "-filter_complex",
                f"[0:a]{BROADCAST_EQ_CHAIN}[v];[1:a]volume={sfx_scale:.4f}[s];[v][s]amix=inputs=2:duration=first:normalize=0[m]",
                "-map", "[m]", "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(tmp_mix),
            ],
            check=True, **_subprocess_kwargs(),
        )
        master_audio_two_pass_loudnorm(
            tmp_mix, out_wav,
            pre_filter="",
            target_lufs=target_lufs, target_tp=target_tp, target_lra=9.0,
            sample_rate=44100, channels=2,
        )
    finally:
        tmp_mix.unlink(missing_ok=True)
    return out_wav
