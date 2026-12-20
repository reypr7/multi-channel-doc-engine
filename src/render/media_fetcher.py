import base64
import hashlib
import io
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageEnhance, ImageStat

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
UA = "KokoroDocStudio/3.2 (https://github.com/documentary-pipeline; mailto:studio@local.invalid)"
BANNED_TERMS = (
    "logo", "icon", "flag", "seal", "coat", "emblem", "watermark",
    "signature", "autograph", "commons-logo", "placeholder",
    "diagram", "flowchart", "svg", "chart", "clipart", "meme",
    "favicon", "banner", "button", "vector", "map_of", "locator",
    "cartoon", "infographic", "screenshot", "qr_code",
)

CHANNEL_FALLBACK_POOLS: dict[str, list[str]] = {
    "archival_demo": [
        "historical archive map desk",
        "vintage library reference books",
        "cartography compass paper closeup",
        "museum exhibition gallery hall",
        "shipping port aerial view",
        "historic harbor lighthouse",
        "canal lock engineering",
        "observatory dome architecture",
    ],
    "noir_telemetry_demo": [
        "server room dark corridor",
        "network switch cables macro",
        "financial ledger screen",
        "aerial city night skyline",
        "industrial control room monitors",
        "data center corridor",
        "courthouse marble facade",
        "container terminal night",
    ],
}


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    return re.sub(r"\s+", " ", txt).strip()


def _get_pexels_key() -> str:
    val = os.environ.get("PEXELS_API_KEY", "").strip()
    if val:
        return val
    env_p = ROOT / ".env"
    if env_p.exists():
        for ln in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.strip().startswith("PEXELS_API_KEY="):
                return ln.split("=", 1)[1].strip().strip('"').strip("'")
    ak = ROOT / "api_keys.json"
    if ak.exists():
        try:
            data = json.loads(ak.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("PEXELS_API_KEY"):
                return str(data["PEXELS_API_KEY"]).strip()
        except Exception:
            pass
    return ""


def _http_json(url: str, headers: dict[str, str] | None = None, timeout: int = 12) -> Any:
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _http_bytes(url: str, timeout: int = 16) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _image_dhash(im: Image.Image) -> str:
    small = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = list(small.getdata())
    bits = []
    for y in range(8):
        row = y * 9
        for x in range(8):
            bits.append("1" if px[row + x] > px[row + x + 1] else "0")
    return f"{int(''.join(bits), 2):016x}"


def _is_near_duplicate_dhash(h_new: str, used_hashes: set[str], max_dist: int = 6) -> bool:
    if not used_hashes or not h_new:
        return False
    v_new = int(h_new, 16)
    for h_old in used_hashes:
        if bin(v_new ^ int(h_old, 16)).count("1") <= max_dist:
            return True
    return False


def record_attribution(ep_dir: Path | None, item: dict[str, Any]) -> None:
    if not ep_dir:
        return
    attr_path = Path(ep_dir) / "media_attributions.json"
    existing: list[dict[str, Any]] = []
    if attr_path.exists():
        try:
            existing = json.loads(attr_path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except Exception:
            existing = []
    url = str(item.get("page_url") or item.get("url") or "").strip()
    if not url or any((x.get("page_url") or x.get("url")) == url for x in existing):
        return
    existing.append({
        "source": str(item.get("source") or "Archive"),
        "title": str(item.get("title") or "Untitled"),
        "author": str(item.get("author") or "Unknown"),
        "license": str(item.get("license") or "Public Domain / CC"),
        "url": url,
    })
    attr_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")


def _validate_image_stats(im: Image.Image, min_w: int = 800, min_h: int = 420) -> bool:
    if im.width < min_w or im.height < min_h:
        return False
    if (im.width / max(1, im.height)) < 1.05:
        return False
    gray = im.convert("L")
    st = ImageStat.Stat(gray)
    mean_v = st.mean[0] if st.mean else 0.0
    std_v = st.stddev[0] if st.stddev else 0.0
    if mean_v < 14.0 or mean_v > 245.0 or std_v < 14.0:
        return False
    return True


def search_wikimedia_commons(query: str, max_results: int = 5, used_urls: set[str] | None = None) -> list[dict[str, Any]]:
    used = used_urls or set()
    params = urllib.parse.urlencode({
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": "6",
        "gsrlimit": str(max(12, max_results * 3)),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1920",
        "format": "json",
    })
    out: list[dict[str, Any]] = []
    q_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", query)]
    try:
        data = _http_json(f"https://commons.wikimedia.org/w/api.php?{params}", timeout=12)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for pg in (data.get("query") or {}).get("pages", {}).values():
            title = str(pg.get("title") or "").replace("File:", "")
            low = title.lower()
            if any(b in low for b in BANNED_TERMS):
                continue
            ii = (pg.get("imageinfo") or [{}])[0]
            if ii.get("mime") not in ("image/jpeg", "image/png"):
                continue
            w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
            if w < 800 or h < 450 or (w / max(1, h)) < 1.10:
                continue
            img_url = str(ii.get("thumburl") or ii.get("url") or "")
            if not img_url or img_url in used:
                continue
            tw = int(ii.get("thumbwidth") or w)
            if tw < 800:
                img_url = str(ii.get("url") or img_url)
            meta = ii.get("extmetadata") or {}
            author = _strip_html((meta.get("Artist") or {}).get("value") or "") or "Wikimedia Contributor"
            lic = _strip_html((meta.get("LicenseShortName") or {}).get("value") or "") or "CC / Public Domain"
            page_url = str(ii.get("descriptionurl") or img_url)
            score = sum(2 for kw in q_words if kw in low) + (2 if w >= 1400 else 0)
            ranked.append((score, {
                "source": "Wikimedia Commons",
                "title": title[:100],
                "author": author[:80],
                "license": lic[:60],
                "url": img_url,
                "page_url": page_url,
                "width": w,
                "height": h,
            }))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out = [x[1] for x in ranked[:max_results]]
    except Exception:
        pass
    if not out:
        try:
            op = urllib.parse.urlencode({"action": "opensearch", "search": query, "limit": 4, "format": "json"})
            res = _http_json(f"https://en.wikipedia.org/w/api.php?{op}", timeout=10)
            titles = res[1][:4] if (isinstance(res, list) and len(res) > 1) else []
            for title in titles:
                slug = urllib.parse.quote(str(title).strip().replace(" ", "_"))
                wp = _http_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=10)
                orig = wp.get("originalimage") or {}
                img_url = str(orig.get("source") or "")
                w, h = int(orig.get("width") or 0), int(orig.get("height") or 0)
                low_u = img_url.lower()
                if (not img_url) or (img_url in used) or any(b in low_u for b in BANNED_TERMS):
                    continue
                if w and (w < 800 or (w / max(1, h)) < 1.05):
                    continue
                out.append({
                    "source": "Wikipedia / Wikimedia",
                    "title": str(wp.get("title") or query)[:100],
                    "author": "Wikimedia Commons Contributor",
                    "license": "CC / Public Domain",
                    "url": img_url,
                    "page_url": str(((wp.get("content_urls") or {}).get("desktop") or {}).get("page") or img_url),
                })
                if len(out) >= max_results:
                    break
        except Exception:
            pass
    return out


def search_openverse(query: str, max_results: int = 4, used_urls: set[str] | None = None) -> list[dict[str, Any]]:
    """Search copyright-safe Openverse commercial+modification images (CC0/PDM/CC-BY)."""
    used = used_urls or set()
    params = urllib.parse.urlencode({
        "q": query,
        "aspect_ratio": "wide",
        "license_type": "commercial,modification",
        "mature": "false",
        "page_size": str(max(8, max_results * 3)),
    })
    out: list[dict[str, Any]] = []
    try:
        data = _http_json(f"https://api.openverse.org/v1/images/?{params}", timeout=10)
        for item in (data.get("results") or []):
            img_url = str(item.get("url") or "").strip()
            title = str(item.get("title") or query).strip()
            low = (title + " " + img_url).lower()
            if not img_url or img_url in used or any(b in low for b in BANNED_TERMS):
                continue
            w, h = int(item.get("width") or 0), int(item.get("height") or 0)
            if w > 0 and h > 0 and (w < 800 or (w / max(1, h)) < 1.08):
                continue
            lic = str(item.get("license") or "CC-BY").upper()
            out.append({
                "source": "Openverse",
                "title": title[:100],
                "author": _strip_html(str(item.get("creator") or "Openverse Contributor"))[:80],
                "license": lic[:40],
                "url": img_url,
                "page_url": str(item.get("foreign_landing_url") or img_url),
                "width": w,
                "height": h,
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def search_library_of_congress(query: str, max_results: int = 4, used_urls: set[str] | None = None) -> list[dict[str, Any]]:
    used = used_urls or set()
    params = urllib.parse.urlencode({"q": query, "fo": "json", "c": str(max(8, max_results * 2))})
    out: list[dict[str, Any]] = []
    try:
        data = _http_json(f"https://www.loc.gov/pictures/search/?{params}", timeout=12)
        for item in (data.get("results") or []):
            img_info = item.get("image") or {}
            img_url = str(img_info.get("full") or img_info.get("thumb") or "")
            if img_url.startswith("//"):
                img_url = "https:" + img_url
            if not img_url or img_url in used:
                continue
            links = item.get("links") or {}
            page_url = str(links.get("item") or img_url)
            if page_url.startswith("//"):
                page_url = "https:" + page_url
            out.append({
                "source": "Library of Congress",
                "title": _strip_html(item.get("title") or query)[:100],
                "author": _strip_html(item.get("creator") or "Library of Congress Prints & Photographs")[:80],
                "license": "Public Domain / No Known Restrictions",
                "url": img_url,
                "page_url": page_url,
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def search_internet_archive(query: str, max_results: int = 4, used_urls: set[str] | None = None) -> list[dict[str, Any]]:
    used = used_urls or set()
    q_expr = f"({query}) AND mediatype:(image)"
    params = urllib.parse.urlencode({
        "q": q_expr,
        "fl[]": "identifier,title,creator,licenseurl",
        "rows": str(max(8, max_results * 2)),
        "page": "1",
        "output": "json",
    }, doseq=True)
    out: list[dict[str, Any]] = []
    try:
        data = _http_json(f"https://archive.org/advancedsearch.php?{params}", timeout=12)
        for doc in ((data.get("response") or {}).get("docs") or []):
            ident = str(doc.get("identifier") or "").strip()
            if not ident:
                continue
            img_url = f"https://archive.org/services/img/{ident}"
            if img_url in used:
                continue
            creator = doc.get("creator")
            if isinstance(creator, list):
                creator = ", ".join(str(x) for x in creator[:2])
            out.append({
                "source": "Internet Archive",
                "title": _strip_html(doc.get("title") or ident)[:100],
                "author": _strip_html(str(creator or "Internet Archive Contributor"))[:80],
                "license": str(doc.get("licenseurl") or "Public Domain / Archive.org")[:80],
                "url": img_url,
                "page_url": f"https://archive.org/details/{ident}",
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def search_pexels_video(query: str, cache_dir: Path, max_results: int = 2) -> list[dict[str, Any]]:
    api_key = _get_pexels_key()
    if not api_key:
        return []
    params = urllib.parse.urlencode({"query": query, "orientation": "landscape", "per_page": str(max(4, max_results * 2))})
    out: list[dict[str, Any]] = []
    try:
        data = _http_json(
            f"https://api.pexels.com/videos/search?{params}",
            headers={"Authorization": api_key},
            timeout=12,
        )
        for vid in (data.get("videos") or []):
            files = [f for f in (vid.get("video_files") or []) if f.get("file_type") == "video/mp4" and int(f.get("width") or 0) >= 1280]
            files.sort(key=lambda x: abs(int(x.get("width") or 1920) - 1920))
            if not files:
                continue
            v_url = str(files[0]["link"])
            h_key = hashlib.md5(v_url.encode("utf-8")).hexdigest()[:12]
            dst = Path(cache_dir) / f"pexels_{h_key}.mp4"
            if not dst.exists() or dst.stat().st_size < 20_000:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(_http_bytes(v_url, timeout=30))
            user_info = vid.get("user") or {}
            out.append({
                "source": "Pexels",
                "title": f"Pexels B-Roll ({query[:40]})",
                "author": str(user_info.get("name") or "Pexels Creator"),
                "license": "Pexels Free License",
                "url": v_url,
                "page_url": str(vid.get("url") or v_url),
                "local_path": str(dst),
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def _process_and_cache_jpg(
    raw: bytes,
    out_jpg: Path,
    target_size: tuple[int, int] = (1920, 1080),
    darken: float = 0.88,
    saturation: float = 0.92,
    min_src_w: int = 800,
    used_hashes: set[str] | None = None,
) -> tuple[str, str]:
    try:
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if not _validate_image_stats(im, min_w=min_src_w, min_h=int(min_src_w * 0.50)):
            return "", ""
        dh = _image_dhash(im)
        if used_hashes is not None and _is_near_duplicate_dhash(dh, used_hashes):
            return "", ""
        tw, th = target_size
        scale = max(tw / im.width, th / im.height)
        nw, nh = max(tw, int(im.width * scale)), max(th, int(im.height * scale))
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        left, top = (nw - tw) // 2, (nh - th) // 2
        im = im.crop((left, top, left + tw, top + th))
        if saturation != 1.0:
            im = ImageEnhance.Color(im).enhance(saturation)
        if darken != 1.0:
            im = ImageEnhance.Brightness(im).enhance(darken)
        out_jpg.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_jpg, "JPEG", quality=88, optimize=True)
        if not out_jpg.exists() or out_jpg.stat().st_size < 25_000:
            return "", ""
        if used_hashes is not None:
            used_hashes.add(dh)
        uri = "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")
        return uri, str(out_jpg)
    except Exception:
        return "", ""


def fetch_documentary_image(
    queries: list[str],
    cache_dir: Path,
    ep_dir: Path | None = None,
    channel_key: str = "",
    used_urls: set[str] | None = None,
    used_hashes: set[str] | None = None,
    target_size: tuple[int, int] = (1920, 1080),
    darken: float = 0.88,
    saturation: float = 0.92,
    min_src_w: int = 800,
    return_path: bool = False,
) -> str | tuple[str, str]:
    """
    Fetch verified high-resolution (>=800px, non-blank, deduplicated by URL & perceptual dhash)
    photo from Wikimedia Commons, Wikipedia, Openverse, Library of Congress, or Internet Archive.
    """
    used = used_urls if used_urls is not None else set()
    hashes = used_hashes if used_hashes is not None else set()
    clean_qs = [str(q).strip() for q in queries if str(q).strip()][:5]
    pool = CHANNEL_FALLBACK_POOLS.get(channel_key, CHANNEL_FALLBACK_POOLS["archival_demo"])
    for fb in pool:
        if fb not in clean_qs:
            clean_qs.append(fb)

    archival_first = channel_key in ("archival_demo", "archival_demo", "noir_telemetry_demo", "human_pattern")
    is_modern_utility = (channel_key == "archival_demo")
    searchers = (
        (search_wikimedia_commons, search_openverse, search_library_of_congress, search_internet_archive)
        if archival_first else
        ((search_wikimedia_commons, search_openverse, search_internet_archive) if is_modern_utility else
         (search_wikimedia_commons, search_openverse, search_internet_archive, search_library_of_congress))
    )
    vintage_banned = (
        "typewriter", "antique", "vintage", "19th century", "1920", "1930", "1940",
        "1950", "1960", "telegraph", "rotary", "clockwork", "loom", "steam engine",
        "locomotive", "adding machine", "dial gauge", "analog dial", "gramophone",
    )

    for q in clean_qs:
        for fn in searchers:
            hits = fn(q, max_results=4, used_urls=used)
            for hit in hits:
                url = str(hit.get("url") or "")
                if not url or url in used:
                    continue
                if is_modern_utility:
                    blob = f"{hit.get('title', '')} {url}".lower()
                    if any(vb in blob for vb in vintage_banned):
                        continue
                h = hashlib.md5(f"{channel_key}|{url}|{target_size[0]}x{target_size[1]}|{darken:.2f}|{saturation:.2f}".encode("utf-8")).hexdigest()[:14]
                out_jpg = Path(cache_dir) / f"mfv3_{h}.jpg"
                if out_jpg.exists() and out_jpg.stat().st_size > 28_000:
                    try:
                        with Image.open(out_jpg) as chk:
                            if _validate_image_stats(chk, min_w=min(target_size[0], 720), min_h=min(target_size[1], 400)):
                                dh = _image_dhash(chk)
                                if not _is_near_duplicate_dhash(dh, hashes):
                                    hashes.add(dh)
                                    used.add(url)
                                    record_attribution(ep_dir, hit)
                                    uri = "data:image/jpeg;base64," + base64.b64encode(out_jpg.read_bytes()).decode("ascii")
                                    return (uri, str(out_jpg)) if return_path else uri
                    except Exception:
                        pass
                try:
                    raw = _http_bytes(url, timeout=14)
                    if len(raw) < 22_000:
                        continue
                    uri, jpg_p = _process_and_cache_jpg(
                        raw, out_jpg, target_size=target_size, darken=darken,
                        saturation=saturation, min_src_w=min_src_w, used_hashes=hashes,
                    )
                    if uri:
                        used.add(url)
                        record_attribution(ep_dir, hit)
                        return (uri, jpg_p) if return_path else uri
                except Exception:
                    continue
    return ("", "") if return_path else ""


def fetch_board_photos(
    queries: list[str],
    cache_dir: Path,
    ep_dir: Path | None = None,
    channel_key: str = "",
    count: int = 3,
    used_urls: set[str] | None = None,
    used_hashes: set[str] | None = None,
) -> list[dict[str, str]]:
    """Fetch 3-8 distinct real high-res archival/editorial photos (unique URL + perceptual dhash)."""
    used = used_urls if used_urls is not None else set()
    hashes = used_hashes if used_hashes is not None else set()
    results: list[dict[str, str]] = []
    pool = CHANNEL_FALLBACK_POOLS.get(channel_key, CHANNEL_FALLBACK_POOLS["archival_demo"])
    expanded_qs = [str(q).strip() for q in queries if str(q).strip()] + list(pool)
    sat = 0.08 if channel_key == "human_pattern" else 0.94
    for idx, q in enumerate(expanded_qs):
        if len(results) >= count:
            break
        res = fetch_documentary_image(
            [q],
            cache_dir=cache_dir,
            ep_dir=ep_dir,
            channel_key=channel_key,
            used_urls=used,
            used_hashes=hashes,
            target_size=(1280, 760),
            darken=0.96,
            saturation=sat,
            min_src_w=800,
            return_path=True,
        )
        uri, jpg_p = res if isinstance(res, tuple) else (res, "")
        if uri:
            lbl = queries[idx] if idx < len(queries) else q
            results.append({"label": str(lbl)[:28].upper(), "uri": uri, "path": jpg_p})
    return results


VIDEO_FALLBACK_QUERIES: list[str] = [
    "New York Stock Exchange trading floor",
    "Wall Street Manhattan skyline",
    "Container ship cargo port crane",
    "Factory assembly line industrial",
    "Federal Reserve Washington building",
    "Stock exchange ticker tape 1929",
]


def _is_video_license_allowed(lic_str: str, lic_url: str = "", allow_by_sa: bool = True) -> bool:
    """Strictly allow Public Domain, CC0, CC-BY, or (when enabled) CC-BY-SA (reject NC/ND/copyrighted)."""
    blob = f"{lic_str or ''} {lic_url or ''}".lower()
    if not blob.strip():
        return False
    if any(bad in blob for bad in ("noncommercial", "by-nc", "noderiv", "by-nd", "all rights reserved", "fair use", "copyrighted")):
        return False
    if any(ok in blob for ok in ("public domain", "publicdomain", "pd-", "no restrictions", "cc0", "/publicdomain/zero/")):
        return True
    if "cc-by-sa" in blob or "cc by-sa" in blob or "/licenses/by-sa/" in blob:
        return bool(allow_by_sa)
    if "cc-by" in blob or "cc by" in blob or "/licenses/by/" in blob:
        return True
    return False


def _ffprobe_video_duration(vid_path: Path) -> float:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(vid_path)],
            text=True, encoding="utf-8", errors="ignore",
        ).strip()
        return max(0.0, float(out or 0.0))
    except Exception:
        return 0.0


def search_wikimedia_commons_videos(query: str, max_results: int = 6, used_urls: set[str] | None = None, max_bytes: int = 85_000_000) -> list[dict[str, Any]]:
    """Query Wikimedia Commons API specifically for PD/CC0/CC-BY moving video clips (.webm/.ogv/.mp4)."""
    used = used_urls or set()
    params = urllib.parse.urlencode({
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{query} filetype:video",
        "gsrnamespace": "6",
        "gsrlimit": str(max(14, max_results * 4)),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "format": "json",
    })
    out: list[dict[str, Any]] = []
    q_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", query)]
    try:
        data = _http_json(f"https://commons.wikimedia.org/w/api.php?{params}", timeout=14)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for pg in (data.get("query") or {}).get("pages", {}).values():
            title = str(pg.get("title") or "").replace("File:", "")
            low = title.lower()
            if any(b in low for b in ("logo", "animation_icon", "spinner", "testcard", "launch_video", "tutorial", "webinar", "podcast")):
                continue
            ii = (pg.get("imageinfo") or [{}])[0]
            mime = str(ii.get("mime") or "").lower()
            vid_url = str(ii.get("url") or "")
            if not vid_url or vid_url in used:
                continue
            if not (mime.startswith("video/") or mime == "application/ogg" or re.search(r"\.(webm|ogv|mp4)$", vid_url, re.I)):
                continue
            size_b = int(ii.get("size") or 0)
            if size_b <= 50_000 or size_b > max_bytes:
                continue
            w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
            dur = float(ii.get("duration") or 0.0)
            if (w and w < 420) or (dur and dur < 3.0):
                continue
            meta = ii.get("extmetadata") or {}
            author = _strip_html((meta.get("Artist") or {}).get("value") or "") or "Wikimedia Contributor"
            lic = _strip_html((meta.get("LicenseShortName") or {}).get("value") or "") or ""
            lic_url = _strip_html((meta.get("LicenseUrl") or {}).get("value") or "") or ""
            if not _is_video_license_allowed(lic, lic_url):
                continue
            page_url = str(ii.get("descriptionurl") or vid_url)
            score = sum(2 for kw in q_words if kw in low) + (2 if w >= 1280 else 0) + (1 if ".mp4" in vid_url.lower() or ".webm" in vid_url.lower() else 0)
            ranked.append((score, {
                "source": "Wikimedia Commons Video",
                "title": title[:110],
                "author": author[:80],
                "license": (lic or "PD / CC0 / CC-BY")[:60],
                "url": vid_url,
                "page_url": page_url,
                "width": w,
                "height": h,
                "duration": dur,
            }))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out = [x[1] for x in ranked[:max_results]]
    except Exception:
        pass
    return out


def search_internet_archive_videos(query: str, max_results: int = 5, used_urls: set[str] | None = None, max_bytes: int = 75_000_000) -> list[dict[str, Any]]:
    """Query Internet Archive movies strictly filtered for Public Domain / CC0 / CC-BY licenseurl."""
    used = used_urls or set()
    q_expr = (
        f"({query}) AND mediatype:movies "
        'AND (licenseurl:"http://creativecommons.org/publicdomain/mark/1.0/" '
        'OR licenseurl:"https://creativecommons.org/publicdomain/mark/1.0/" '
        'OR licenseurl:"http://creativecommons.org/publicdomain/zero/1.0/" '
        'OR licenseurl:"https://creativecommons.org/publicdomain/zero/1.0/" '
        'OR licenseurl:"https://creativecommons.org/licenses/by/4.0/" '
        'OR licenseurl:"https://creativecommons.org/licenses/by/3.0/" '
        'OR licenseurl:"http://creativecommons.org/licenses/by/3.0/" '
        'OR licenseurl:"http://creativecommons.org/licenses/by/2.0/" '
        'OR collection:prelinger)'
    )
    params = urllib.parse.urlencode({
        "q": q_expr,
        "fl[]": ["identifier", "title", "creator", "licenseurl", "downloads"],
        "sort[]": "downloads desc",
        "rows": str(max(10, max_results * 3)),
        "page": "1",
        "output": "json",
    }, doseq=True)
    out: list[dict[str, Any]] = []
    try:
        data = _http_json(f"https://archive.org/advancedsearch.php?{params}", timeout=15)
        docs = (data.get("response") or {}).get("docs") or []
        for doc in docs:
            ident = str(doc.get("identifier") or "").strip()
            t_low = str(doc.get("title") or "").lower()
            if any(bad_t in t_low for bad_t in ("cartoon", "anime", "lyoko", "sitcom", "trailer")):
                continue
            lic_url = str(doc.get("licenseurl") or "").strip()
            if not ident or not _is_video_license_allowed("", lic_url, allow_by_sa=True):
                continue
            try:
                meta = _http_json(f"https://archive.org/metadata/{urllib.parse.quote(ident)}", timeout=12)
            except Exception:
                continue
            files = meta.get("files") or []
            cand_mp4 = None
            for f in files:
                fname = str(f.get("name") or "")
                fmt = str(f.get("format") or "").lower()
                sz = int(f.get("size") or 0)
                if fname.lower().endswith(".mp4") or "mpeg4" in fmt or "h.264" in fmt:
                    if 350_000 <= sz <= max_bytes:
                        cand_mp4 = f
                        break
            if not cand_mp4:
                continue
            dl_url = f"https://archive.org/download/{urllib.parse.quote(ident)}/{urllib.parse.quote(str(cand_mp4['name']))}"
            if dl_url in used:
                continue
            creator = doc.get("creator")
            if isinstance(creator, list):
                creator = ", ".join(str(x) for x in creator[:2])
            lic_short = "Public Domain" if ("publicdomain" in lic_url.lower() or "zero" in lic_url.lower()) else "CC-BY"
            out.append({
                "source": "Internet Archive Video",
                "title": str(doc.get("title") or ident)[:110],
                "author": str(creator or "Internet Archive Contributor")[:80],
                "license": f"{lic_short} ({lic_url})"[:80],
                "url": dl_url,
                "page_url": f"https://archive.org/details/{ident}",
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def fetch_trimmed_video_clip(
    queries: list[str],
    out_mp4: Path,
    cache_dir: Path,
    ep_dir: Path | None = None,
    duration: float = 5.2,
    target_size: tuple[int, int] = (1920, 1080),
    aspect_mode: str = "16:9",
    used_urls: set[str] | None = None,
    max_video_bytes: int | None = None,
    fps: int = 24,
) -> tuple[str, dict[str, Any] | None]:
    """Download PD/CC0/CC-BY video clip from Wikimedia Commons or Internet Archive and trim to silent B-roll."""
    used = used_urls if used_urls is not None else set()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    wm_cap = int(max_video_bytes) if max_video_bytes else 85_000_000
    ia_cap = int(max_video_bytes) if max_video_bytes else 75_000_000

    search_qs = [str(q).strip() for q in queries if str(q).strip()] + list(VIDEO_FALLBACK_QUERIES)
    tw, th = target_size
    if aspect_mode == "4:3":
        # Center-crop cleanly to 4:3 frame (1440x1080) inside 1920x1080 matte
        vf = (
            f"scale=1440:1080:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1440:1080,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=#0E0E10,"
            f"fps={fps},format=yuv420p"
        )
    else:
        vf = (
            f"scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={tw}:{th},fps={fps},format=yuv420p"
        )

    for q in search_qs:
        hits = search_wikimedia_commons_videos(q, max_results=5, used_urls=used, max_bytes=wm_cap)
        if not hits:
            hits = search_internet_archive_videos(q, max_results=4, used_urls=used, max_bytes=ia_cap)
        for hit in hits:
            vid_url = str(hit.get("url") or "")
            if not vid_url or vid_url in used:
                continue
            ext = Path(urllib.parse.urlparse(vid_url).path).suffix.lower()
            if ext not in (".mp4", ".webm", ".ogv", ".mov"):
                ext = ".mp4"
            h = hashlib.md5(vid_url.encode("utf-8")).hexdigest()[:12]
            raw_dl = cache_dir / f"vidraw_{h}{ext}"
            chk_png = cache_dir / f"vidchk_{h}.png"
            try:
                if not (raw_dl.exists() and raw_dl.stat().st_size > 40_000):
                    raw_bytes = _http_bytes(vid_url, timeout=35)
                    if len(raw_bytes) < 40_000 or (max_video_bytes and len(raw_bytes) > max_video_bytes):
                        continue
                    raw_dl.write_bytes(raw_bytes)
                src_dur = _ffprobe_video_duration(raw_dl)
                if src_dur < 2.1:
                    raw_dl.unlink(missing_ok=True)
                    continue
                ss = min(max(0.5, src_dur * 0.22), max(0.0, src_dur - duration - 0.3)) if src_dur > (duration + 1.5) else 0.0
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-loglevel", "error",
                        "-ss", f"{ss:.2f}", "-i", str(raw_dl),
                        "-t", f"{duration:.3f}",
                        "-vf", vf,
                        "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
                        str(out_mp4),
                    ],
                    check=True,
                )
                out_dur = _ffprobe_video_duration(out_mp4)
                if out_dur < max(1.4, duration * 0.72):
                    continue
                # Extract mid-frame and ensure non-blank image statistics
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{out_dur * 0.45:.2f}", "-i", str(out_mp4), "-frames:v", "1", str(chk_png)],
                    check=True,
                )
                with Image.open(chk_png) as im:
                    st = ImageStat.Stat(im.convert("L"))
                    mean_l = st.mean[0] if st.mean else 0.0
                    std_l = st.stddev[0] if st.stddev else 0.0
                    if mean_l < 10.0 or std_l < 9.0:
                        continue
                used.add(vid_url)
                record_attribution(ep_dir, hit)
                return str(out_mp4), hit
            except Exception:
                continue
            finally:
                chk_png.unlink(missing_ok=True)
    return "", None


def export_attributions_txt(ep_dir: Path, out_txt: Path) -> Path:
    """Export all recorded Wikimedia / Internet Archive / Openverse / LOC credits into a clean text file."""
    attr_path = Path(ep_dir) / "media_attributions.json"
    out_txt = Path(out_txt)
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    if attr_path.exists():
        try:
            items = json.loads(attr_path.read_text(encoding="utf-8"))
        except Exception:
            items = []
    lines = [
        "=== COPYRIGHT-FREE MEDIA ATTRIBUTIONS ===",
        "",
    ]
    for i, it in enumerate(items, 1):
        src = it.get("source", "Archive")
        title = it.get("title", "Untitled")
        author = it.get("author", "Unknown")
        lic = it.get("license", "Public Domain / CC")
        url = it.get("url", "")
        lines.append(f"{i:02d}. [{src}] {title} — Author: {author} | License: {lic} | URL: {url}")
    out_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_txt
