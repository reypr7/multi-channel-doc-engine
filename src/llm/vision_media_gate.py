"""
Vision Media Gate & Episode Media Registry (vision_media_gate.py)
-----------------------------------------------------------------
Enforces strict visual quality, 1-to-1 script-to-visual relevance, and zero
duplicate media across an entire episode:
1. Pulls top 5 web/archival candidates (extracting 1 mid-frame PNG for videos).
2. Runs multimodal vision inspection via Gemini key rotation returning strict JSON:
   { "match_score": 1-10, "subject_type": "person|place|object|document|chart|mismatch",
     "identified_name": "...", "role_or_context": "...", "face_or_subject_box": [x,y,w,h] }
3. Rejects anything scoring < 8/10 or "mismatch".
4. Tracks canonical URL + SHA256 + perceptual dHash + Wikimedia filename in a
   per-episode UsedMediaRegistry so no asset is ever reused in the same episode.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

import src.llm.gemini_resilient_engine as _gre
import src.render.media_fetcher as media_fetcher
ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
UA = media_fetcher.UA
MIN_IMAGE_WIDTH = 1000

# Primary requested vision models first, with resilient fallback to fast active flash models
# when primary models return transient 503/timeout.
VISION_MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.8-flash",
    "gemini-flash-latest",
]

# In-process cooldown map for models currently returning 503/timeout so we don't stall every beat.
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}
_KEY_CURSOR = 0


def _win_popen_kwargs() -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000
    return kw


def canonicalize_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        scheme = (parsed.scheme or "https").lower()
        netloc = parsed.netloc.lower()
        path = re.sub(r"/+", "/", parsed.path or "")
        # Normalize Wikimedia thumb URLs to canonical path where possible
        # e.g. /wikipedia/commons/thumb/a/ab/Name.jpg/1280px-Name.jpg -> /wikipedia/commons/a/ab/Name.jpg
        m = re.match(r"^(/wikipedia/[^/]+/)thumb/([0-9a-f]/[0-9a-f]{2}/[^/]+)/[^/]+$", path, re.I)
        if m:
            path = f"{m.group(1)}{m.group(2)}"
        return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))
    except Exception:
        return raw.split("?", 1)[0].strip().lower()


def extract_wikimedia_filename(url: str, title: str = "") -> str:
    """Extract normalized Wikimedia filename (e.g. 'jensen_huang_2023.jpg') for dedup."""
    candidates: list[str] = []
    for src in (url, title):
        s = str(src or "").strip()
        if not s:
            continue
        if s.startswith("http"):
            try:
                p = urllib.parse.unquote(urllib.parse.urlsplit(s).path)
                base = Path(p).name
                # Strip Wikimedia thumbnail prefix like '1280px-'
                base = re.sub(r"^\d+px-", "", base, flags=re.I)
                if base and "." in base:
                    candidates.append(base)
            except Exception:
                pass
        else:
            cleaned = re.sub(r"^File:", "", s, flags=re.I).strip()
            if cleaned:
                candidates.append(cleaned)
    for c in candidates:
        norm = re.sub(r"[^a-z0-9._-]+", "_", c.lower()).strip("_")
        if len(norm) >= 5:
            return norm
    return ""


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class UsedMediaRegistry:
    """Per-episode registry banning duplicate URL, SHA256, dHash, or Wikimedia filename."""

    def __init__(self, ep_dir: Path | None = None) -> None:
        self.ep_dir = Path(ep_dir) if ep_dir else None
        self.canonical_urls: set[str] = set()
        self.raw_urls: set[str] = set()
        self.sha256s: set[str] = set()
        self.dhashes: set[str] = set()
        self.wikimedia_filenames: set[str] = set()
        self.entries: list[dict[str, Any]] = []

    def is_duplicate(
        self,
        url: str = "",
        sha256: str = "",
        dhash: str = "",
        wikimedia_filename: str = "",
        dhash_max_dist: int = 6,
    ) -> tuple[bool, str]:
        cu = canonicalize_url(url)
        if url and url in self.raw_urls:
            return True, "duplicate_raw_url"
        if cu and cu in self.canonical_urls:
            return True, "duplicate_canonical_url"
        wf = (wikimedia_filename or extract_wikimedia_filename(url)).lower().strip()
        if wf and wf in self.wikimedia_filenames:
            return True, f"duplicate_wikimedia_filename:{wf}"
        if sha256 and sha256 in self.sha256s:
            return True, "duplicate_sha256"
        if dhash and media_fetcher._is_near_duplicate_dhash(dhash, self.dhashes, max_dist=dhash_max_dist):
            return True, "duplicate_perceptual_dhash"
        return False, ""

    def register(
        self,
        url: str,
        sha256: str = "",
        dhash: str = "",
        wikimedia_filename: str = "",
        beat_idx: int = -1,
        media_type: str = "image",
        vision_meta: dict[str, Any] | None = None,
        local_path: str = "",
    ) -> dict[str, Any]:
        cu = canonicalize_url(url)
        wf = (wikimedia_filename or extract_wikimedia_filename(url)).lower().strip()
        if url:
            self.raw_urls.add(url)
        if cu:
            self.canonical_urls.add(cu)
        if wf:
            self.wikimedia_filenames.add(wf)
        if sha256:
            self.sha256s.add(sha256)
        if dhash:
            self.dhashes.add(dhash)

        rec = {
            "beat_idx": beat_idx,
            "media_type": media_type,
            "raw_url": url,
            "canonical_url": cu,
            "wikimedia_filename": wf,
            "sha256": sha256,
            "dhash": dhash,
            "local_path": local_path,
            "vision": vision_meta or {},
        }
        self.entries.append(rec)
        self.save()
        return rec

    def verify_all_unique(self) -> dict[str, Any]:
        seen_urls: set[str] = set()
        seen_sha: set[str] = set()
        seen_wf: set[str] = set()
        dups: list[str] = []
        for e in self.entries:
            cu = e.get("canonical_url") or ""
            sh = e.get("sha256") or ""
            wf = e.get("wikimedia_filename") or ""
            if cu and cu in seen_urls:
                dups.append(f"url:{cu}")
            if sh and sh in seen_sha:
                dups.append(f"sha256:{sh[:12]}")
            if wf and wf in seen_wf:
                dups.append(f"wiki:{wf}")
            if cu:
                seen_urls.add(cu)
            if sh:
                seen_sha.add(sh)
            if wf:
                seen_wf.add(wf)
        return {
            "total_registered": len(self.entries),
            "unique_urls": len(seen_urls),
            "unique_sha256s": len(seen_sha),
            "unique_wikimedia_filenames": len(seen_wf),
            "duplicates_found": dups,
            "all_unique": len(dups) == 0,
        }

    def save(self) -> Path | None:
        if not self.ep_dir:
            return None
        self.ep_dir.mkdir(parents=True, exist_ok=True)
        out = self.ep_dir / "used_media_registry.json"
        payload = {
            "summary": self.verify_all_unique(),
            "entries": self.entries,
        }
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    @staticmethod
    def load_cached_entries(ep_dir: Path) -> dict[int, dict[str, Any]]:
        """Load previously verified Vision Gate entries keyed by beat_idx when local files still exist."""
        fp = Path(ep_dir) / "used_media_registry.json"
        if not fp.exists():
            return {}
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            out: dict[int, dict[str, Any]] = {}
            for e in (data.get("entries") or []):
                lp = str(e.get("local_path") or "")
                vis = e.get("vision") or {}
                if lp and Path(lp).exists() and vis.get("accepted"):
                    out[int(e.get("beat_idx", -1))] = e
            return out
        except Exception:
            return {}


def _normalize_box(raw_box: Any) -> list[float]:
    """Normalize [x, y, w, h] into 0.0..1.0 fractional coordinates."""
    if not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
        return [0.20, 0.08, 0.60, 0.60]
    try:
        vals = [float(v) for v in raw_box[:4]]
    except Exception:
        return [0.20, 0.08, 0.60, 0.60]
    mx = max(vals)
    if mx > 100.0:
        vals = [v / 1000.0 for v in vals]
    elif mx > 1.0:
        vals = [v / 100.0 for v in vals]
    x = max(0.0, min(0.92, vals[0]))
    y = max(0.0, min(0.92, vals[1]))
    w = max(0.05, min(1.0 - x, vals[2]))
    h = max(0.05, min(1.0 - y, vals[3]))
    return [round(x, 3), round(y, 3), round(w, 3), round(h, 3)]


def extract_video_midframe_png(video_path: Path, out_png: Path) -> Path | None:
    """Extract 1 crisp mid-frame PNG from a video clip for multimodal vision inspection."""
    try:
        dur = media_fetcher._ffprobe_video_duration(video_path)
        ss = max(0.1, dur * 0.45) if dur > 0.4 else 0.0
        out_png.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{ss:.2f}", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "2", str(out_png),
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, **_win_popen_kwargs())
        if out_png.exists() and out_png.stat().st_size > 4000:
            return out_png
    except Exception:
        pass
    return None


def _image_bytes_to_vision_jpeg(raw_bytes: bytes, max_side: int = 960) -> tuple[str, int, int] | None:
    """Validate non-blank image and encode resized JPEG base64 for fast Gemini Vision call."""
    try:
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        if im.width < 320 or im.height < 200:
            return None
        gray = im.convert("L")
        st = ImageStat.Stat(gray)
        mean_v = st.mean[0] if st.mean else 0.0
        std_v = st.stddev[0] if st.stddev else 0.0
        if mean_v < 10.0 or mean_v > 248.0 or std_v < 11.0:
            return None
        orig_w, orig_h = im.width, im.height
        if max(im.width, im.height) > max_side:
            im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=84)
        return base64.b64encode(buf.getvalue()).decode("ascii"), orig_w, orig_h
    except Exception:
        return None


def inspect_media_candidate(
    image_source: bytes | Path,
    spoken_line: str,
    visual_query: str = "",
    expected_subject: str = "",
    min_score: int = 8,
    candidate_title: str = "",
) -> dict[str, Any]:
    """
    Multimodal Gemini Vision Gate.
    Returns strict JSON fields + `accepted` boolean (`match_score >= min_score` and not `mismatch`).
    """
    global _KEY_CURSOR
    if isinstance(image_source, (str, Path)):
        raw_bytes = Path(image_source).read_bytes()
    else:
        raw_bytes = bytes(image_source)

    encoded = _image_bytes_to_vision_jpeg(raw_bytes)
    if not encoded:
        return {
            "accepted": False,
            "match_score": 1,
            "subject_type": "mismatch",
            "identified_name": "",
            "role_or_context": "Unreadable or blank image",
            "face_or_subject_box": [0.0, 0.0, 1.0, 1.0],
            "reason": "Failed basic image integrity/contrast stats",
            "model_used": "local_stat_guard",
        }
    b64_jpg, w_px, h_px = encoded

    prompt = (
        "You are a strict documentary video visual-fact-checker and picture editor.\n"
        "Inspect this image/frame and decide if it accurately, clearly, and cleanly illustrates the spoken narration beat below.\n\n"
        f"SPOKEN NARRATION BEAT: {spoken_line.strip()}\n"
        f"SEARCH QUERY USED: {visual_query.strip()}\n"
        f"EXPECTED SUBJECT HINT: {expected_subject.strip() or 'Extract from spoken line'}\n"
        f"SOURCE TITLE METADATA: {candidate_title.strip()}\n\n"
        "SCORING RUBRIC (STRICT TOPICAL RELEVANCE — HARD REJECT OFF-TOPIC STOCK):\n"
        "- 9-10: Exact, high-clarity, watermark-free photograph directly depicting the named person, exact system/software/hardware, or concrete subject in the spoken beat & media_query.\n"
        "- 8: Strong, unmistakable, clean match directly illustrating the spoken subject and domain.\n"
        "- 1-7: ANY off-topic stock mismatch (e.g., sports cars, random microscope slides, space/NASA cleanrooms, or empty landscapes for software/cybersecurity beats), generic filler, wrong person, cluttered screenshot, watermark, tiny/blurry face, meme, or logo. MUST score <= 5.\n\n"
        "Return STRICT JSON ONLY with these exact keys:\n"
        "{\n"
        '  "relevance_score": <integer 1-10>,\n'
        '  "match_score": <integer 1-10>,\n'
        '  "subject_type": "<person|place|object|document|chart|mismatch>",\n'
        '  "identified_name": "<exact name of person, landmark, company, or object visible; empty string if generic>",\n'
        '  "role_or_context": "<concise 2-6 word role or context tag e.g. \'CEO, Nvidia\' or \'US Capitol Building\' or \'1970s Semiconductor Cleanroom\'>",\n'
        '  "face_or_subject_box": [<x_frac>, <y_frac>, <w_frac>, <h_frac>]\n'
        "}\n"
        "Where face_or_subject_box are normalized floats in [0.0, 1.0] bounding the primary face/head (if person, include full head + shoulders) or main subject."
    )

    keys = _gre.load_active_keys()
    if not keys:
        raise RuntimeError("No active Gemini keys available for Vision Gate")

    now = time.time()
    last_err = ""
    for model_id in VISION_MODEL_CHAIN:
        if _MODEL_COOLDOWN_UNTIL.get(model_id, 0.0) > now:
            continue
        is_primary = model_id in ("gemini-3.8-flash", "gemini-4-hydrogen")
        # Try up to 2 keys on primary models with fast timeout before failing over so we don't stall on 503
        max_attempts = 2 if is_primary else min(4, len(keys))
        req_timeout = 10 if is_primary else 15
        model_503_or_to = 0

        for _ in range(max_attempts):
            key = keys[_KEY_CURSOR % len(keys)]
            _KEY_CURSOR += 1
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}"
            body = json.dumps({
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": "image/jpeg", "data": b64_jpg}},
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.15,
                    "maxOutputTokens": 512,
                    "responseMimeType": "application/json",
                },
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    raw_resp = json.loads(resp.read().decode("utf-8"))
                parts = ((raw_resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                non_thought = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
                txt = ("\n".join(non_thought) if non_thought else "".join(p.get("text", "") for p in parts if isinstance(p, dict))).strip()
                m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
                parsed = json.loads(m.group(1).strip() if m else txt)
                if isinstance(parsed, list) and parsed:
                    parsed = parsed[0]
                if not isinstance(parsed, dict):
                    raise ValueError("Vision response was not a JSON object")

                rel_score = int(round(float(parsed.get("relevance_score") or parsed.get("match_score") or 0)))
                rel_score = max(1, min(10, rel_score))
                score = int(round(float(parsed.get("match_score") or rel_score)))
                score = max(1, min(10, min(score, rel_score)))
                stype = str(parsed.get("subject_type") or "mismatch").strip().lower()
                if stype not in ("person", "place", "object", "document", "chart", "mismatch"):
                    stype = "mismatch"
                id_name = str(parsed.get("identified_name") or "").strip()
                role_ctx = str(parsed.get("role_or_context") or "").strip()
                box = _normalize_box(parsed.get("face_or_subject_box"))

                accepted = (score >= min_score) and (rel_score >= min_score) and (stype != "mismatch")
                reason = (
                    f"Accepted (rel={rel_score}/10, match={score}/10, {stype}: {id_name or role_ctx or 'verified'})"
                    if accepted
                    else f"Rejected (rel={rel_score}/10, match={score}/10, {stype}: {role_ctx or id_name or 'off-topic/below threshold'})"
                )
                return {
                    "accepted": accepted,
                    "relevance_score": rel_score,
                    "match_score": score,
                    "subject_type": stype,
                    "identified_name": id_name,
                    "role_or_context": role_ctx,
                    "face_or_subject_box": box,
                    "reason": reason,
                    "model_used": model_id,
                    "image_size": [w_px, h_px],
                }
            except urllib.error.HTTPError as he:
                err_txt = ""
                try:
                    err_txt = he.read().decode("utf-8", errors="ignore")[:180]
                except Exception:
                    pass
                last_err = f"HTTP {he.code} on {model_id}: {err_txt}"
                if he.code in (400, 404):
                    break
                if he.code == 503:
                    model_503_or_to += 1
                    if model_503_or_to >= 2:
                        _MODEL_COOLDOWN_UNTIL[model_id] = time.time() + 1800.0
                        break
                time.sleep(0.25)
            except Exception as exc:
                last_err = f"{model_id}: {exc}"
                if "timed out" in str(exc).lower():
                    model_503_or_to += 1
                    if model_503_or_to >= 2:
                        _MODEL_COOLDOWN_UNTIL[model_id] = time.time() + 1800.0
                        break
                time.sleep(0.25)

    return {
        "accepted": False,
        "match_score": 1,
        "subject_type": "mismatch",
        "identified_name": "",
        "role_or_context": "Vision API error",
        "face_or_subject_box": [0.2, 0.1, 0.6, 0.6],
        "reason": f"Vision API unavailable ({last_err[:120]})",
        "model_used": "error",
    }


def _search_wikipedia_lead_candidates(query: str, max_results: int = 3) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        op = urllib.parse.urlencode({"action": "opensearch", "search": query, "limit": str(max_results), "format": "json"})
        res = media_fetcher._http_json(f"https://en.wikipedia.org/w/api.php?{op}", timeout=10)
        titles = res[1][:max_results] if (isinstance(res, list) and len(res) > 1) else []
        for title in titles:
            slug = urllib.parse.quote(str(title).strip().replace(" ", "_"))
            wp = media_fetcher._http_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=10)
            orig = wp.get("originalimage") or {}
            thumb = wp.get("thumbnail") or {}
            img_url = str(orig.get("source") or thumb.get("source") or "")
            w = int(orig.get("width") or thumb.get("width") or 0)
            h = int(orig.get("height") or thumb.get("height") or 0)
            low_u = img_url.lower()
            if not img_url or any(b in low_u for b in media_fetcher.BANNED_TERMS):
                continue
            if not any(ext in low_u for ext in (".jpg", ".jpeg", ".png", ".webp")):
                continue
            if w and w < MIN_IMAGE_WIDTH:
                continue
            out.append({
                "source": "Wikipedia",
                "title": str(wp.get("title") or query)[:100],
                "author": "Wikimedia Commons Contributor",
                "license": "CC / Public Domain",
                "url": img_url,
                "page_url": str(((wp.get("content_urls") or {}).get("desktop") or {}).get("page") or img_url),
                "width": w,
                "height": h,
                "media_type": "image",
            })
    except Exception:
        pass
    return out


def _gather_top_candidates(
    queries: list[str],
    registry: UsedMediaRegistry,
    prefer_video: bool = False,
    allow_portrait: bool = True,
    max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """Gather up to `max_candidates` un-banned candidates across Wikimedia/Wikipedia/Openverse/IA."""
    cands: list[dict[str, Any]] = []
    seen_c: set[str] = set()
    clean_qs = [str(q).strip() for q in queries if str(q).strip()][:4]

    def _add(hit: dict[str, Any], mtype: str = "image") -> None:
        u = str(hit.get("url") or "").strip()
        if not u:
            return
        cu = canonicalize_url(u)
        if cu in seen_c:
            return
        wf = extract_wikimedia_filename(u, hit.get("title", ""))
        is_dup, _ = registry.is_duplicate(url=u, wikimedia_filename=wf)
        if is_dup:
            return
        seen_c.add(cu)
        item = dict(hit)
        item["media_type"] = mtype
        item["canonical_url"] = cu
        item["wikimedia_filename"] = wf
        cands.append(item)

    if prefer_video:
        vid_cap = max(1, min(2, max_candidates // 2))
        for q in clean_qs[:2]:
            for hit in media_fetcher.search_wikimedia_commons_videos(q, max_results=2, used_urls=registry.raw_urls, max_bytes=18_000_000):
                _add(hit, "video")
                if len(cands) >= vid_cap:
                    break
            if len(cands) >= vid_cap:
                break
            for hit in media_fetcher.search_internet_archive_videos(q, max_results=2, used_urls=registry.raw_urls, max_bytes=18_000_000):
                _add(hit, "video")
                if len(cands) >= vid_cap:
                    break
            if len(cands) >= vid_cap:
                break

    for q in clean_qs:
        # Wikipedia lead image is especially accurate for named people, landmarks, companies
        for hit in _search_wikipedia_lead_candidates(q, max_results=2):
            _add(hit, "image")
            if len(cands) >= max_candidates:
                return cands[:max_candidates]
        for hit in media_fetcher.search_wikimedia_commons(q, max_results=4, used_urls=registry.raw_urls):
            if not allow_portrait and int(hit.get("width") or 0) < int(hit.get("height") or 0):
                continue
            _add(hit, "image")
            if len(cands) >= max_candidates:
                return cands[:max_candidates]
        for hit in media_fetcher.search_openverse(q, max_results=3, used_urls=registry.raw_urls):
            _add(hit, "image")
            if len(cands) >= max_candidates:
                return cands[:max_candidates]

    return cands[:max_candidates]


def fetch_vision_verified_asset(
    queries: list[str],
    spoken_line: str,
    registry: UsedMediaRegistry,
    cache_dir: Path,
    ep_dir: Path | None = None,
    beat_idx: int = 0,
    expected_subject: str = "",
    prefer_video: bool = False,
    allow_portrait: bool = True,
    target_duration: float = 3.8,
    fps: int = 24,
    min_score: int = 8,
    max_candidates: int = 5,
    min_width: int = MIN_IMAGE_WIDTH,
) -> dict[str, Any]:
    """
    Pulls top 5 candidates (extracting mid-frame PNG for videos), runs Gemini Vision inspection
    on each until one scores >= 8/10 (and not mismatch), enforces UsedMediaRegistry uniqueness,
    and returns accepted asset path/URI + full Vision Gate decision log.
    """
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    candidates = _gather_top_candidates(
        queries=queries,
        registry=registry,
        prefer_video=prefer_video,
        allow_portrait=allow_portrait,
        max_candidates=max_candidates,
    )

    audit_log: list[dict[str, Any]] = []
    primary_query = queries[0] if queries else spoken_line[:48]

    for idx_c, cand in enumerate(candidates):
        u = cand["url"]
        mtype = cand.get("media_type", "image")
        wf = cand.get("wikimedia_filename") or extract_wikimedia_filename(u, cand.get("title", ""))

        if mtype == "video":
            ext = Path(urllib.parse.urlsplit(u).path).suffix.lower()
            if ext not in (".mp4", ".webm", ".ogv", ".mov"):
                ext = ".mp4"
            h_short = hashlib.md5(u.encode("utf-8")).hexdigest()[:12]
            raw_vid = cache_dir / f"vg_vidraw_{h_short}{ext}"
            trim_vid = cache_dir / f"vg_vid_b{beat_idx:02d}_{h_short}.mp4"
            mid_png = cache_dir / f"vg_vidmid_b{beat_idx:02d}_{h_short}.png"
            try:
                if not (raw_vid.exists() and raw_vid.stat().st_size > 40_000):
                    raw_b = media_fetcher._http_bytes(u, timeout=16)
                    if len(raw_b) < 40_000 or len(raw_b) > 18_000_000:
                        audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": "Video size out of bounds"})
                        continue
                    raw_vid.write_bytes(raw_b)
                vid_bytes = raw_vid.read_bytes()
                sha = compute_sha256(vid_bytes)
                is_dup, dup_why = registry.is_duplicate(url=u, sha256=sha, wikimedia_filename=wf)
                if is_dup:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": dup_why})
                    continue

                src_dur = media_fetcher._ffprobe_video_duration(raw_vid)
                if src_dur < 1.8:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": "Video too short"})
                    continue

                ss = min(max(0.4, src_dur * 0.22), max(0.0, src_dur - target_duration - 0.2)) if src_dur > (target_duration + 1.0) else 0.0
                vf = f"scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,fps={fps},format=yuv420p"
                subprocess.run([
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-ss", f"{ss:.2f}", "-i", str(raw_vid),
                    "-t", f"{target_duration:.3f}", "-vf", vf,
                    "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-an", str(trim_vid),
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, **_win_popen_kwargs())

                if not extract_video_midframe_png(trim_vid, mid_png):
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": "Mid-frame extraction failed"})
                    continue
                with Image.open(mid_png) as im_mid:
                    dh = media_fetcher._image_dhash(im_mid)
                is_dup_d, dup_why_d = registry.is_duplicate(url=u, sha256=sha, dhash=dh, wikimedia_filename=wf)
                if is_dup_d:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": dup_why_d})
                    continue

                v_res = inspect_media_candidate(
                    mid_png,
                    spoken_line=spoken_line,
                    visual_query=primary_query,
                    expected_subject=expected_subject,
                    min_score=min_score,
                    candidate_title=str(cand.get("title") or ""),
                )
                audit_log.append({"url": u, "title": cand.get("title"), "media_type": "video", **v_res})
                if v_res["accepted"]:
                    registry.register(
                        url=u, sha256=sha, dhash=dh, wikimedia_filename=wf,
                        beat_idx=beat_idx, media_type="video", vision_meta=v_res, local_path=str(trim_vid),
                    )
                    media_fetcher.record_attribution(ep_dir, cand)
                    return {
                        "accepted": True,
                        "media_type": "video",
                        "local_path": str(trim_vid),
                        "midframe_png": str(mid_png),
                        "data_uri": "",
                        "sha256": sha,
                        "dhash": dh,
                        "canonical_url": cand["canonical_url"],
                        "wikimedia_filename": wf,
                        "vision": v_res,
                        "audit_log": audit_log,
                        "source_meta": cand,
                    }
            except Exception as exc:
                audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": f"Video error: {str(exc)[:80]}"})
                continue
        else:
            try:
                raw_b = media_fetcher._http_bytes(u, timeout=14)
                if len(raw_b) < 12_000:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": "Image file too small"})
                    continue
                sha = compute_sha256(raw_b)
                im = Image.open(io.BytesIO(raw_b)).convert("RGB")
                min_w = max(MIN_IMAGE_WIDTH, int(min_width))
                if im.width < min_w or im.height < 540:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": f"Low resolution {im.width}x{im.height} (< {min_w}px)"})
                    continue
                if not allow_portrait and (im.width / max(1, im.height)) < 1.05:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": f"Portrait aspect {im.width}x{im.height} skipped for landscape slot"})
                    continue
                dh = media_fetcher._image_dhash(im)
                is_dup, dup_why = registry.is_duplicate(url=u, sha256=sha, dhash=dh, wikimedia_filename=wf)
                if is_dup:
                    audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": dup_why})
                    continue

                v_res = inspect_media_candidate(
                    raw_b,
                    spoken_line=spoken_line,
                    visual_query=primary_query,
                    expected_subject=expected_subject,
                    min_score=min_score,
                    candidate_title=str(cand.get("title") or ""),
                )
                audit_log.append({"url": u, "title": cand.get("title"), "media_type": "image", **v_res})
                if v_res["accepted"]:
                    out_jpg = cache_dir / f"vg_img_b{beat_idx:02d}_{sha[:12]}.jpg"
                    im.save(out_jpg, "JPEG", quality=90)
                    uri = "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")
                    registry.register(
                        url=u, sha256=sha, dhash=dh, wikimedia_filename=wf,
                        beat_idx=beat_idx, media_type="image", vision_meta=v_res, local_path=str(out_jpg),
                    )
                    media_fetcher.record_attribution(ep_dir, cand)
                    return {
                        "accepted": True,
                        "media_type": "image",
                        "local_path": str(out_jpg),
                        "data_uri": uri,
                        "sha256": sha,
                        "dhash": dh,
                        "canonical_url": cand["canonical_url"],
                        "wikimedia_filename": wf,
                        "vision": v_res,
                        "audit_log": audit_log,
                        "source_meta": cand,
                    }
            except Exception as exc:
                audit_log.append({"url": u, "title": cand.get("title"), "accepted": False, "match_score": 0, "reason": f"Image error: {str(exc)[:80]}"})
                continue

    return {
        "accepted": False,
        "media_type": "fallback_vector",
        "local_path": "",
        "data_uri": "",
        "sha256": "",
        "dhash": "",
        "canonical_url": "",
        "wikimedia_filename": "",
        "vision": {
            "accepted": False,
            "match_score": max([a.get("match_score", 0) for a in audit_log] or [0]),
            "subject_type": "mismatch",
            "identified_name": "",
            "role_or_context": "No web asset scored >= 8/10; using editorial vector/motion fallback",
            "face_or_subject_box": [0.0, 0.0, 1.0, 1.0],
            "reason": f"Checked {len(audit_log)} candidates; none >= {min_score}/10",
        },
        "audit_log": audit_log,
        "source_meta": None,
    }
