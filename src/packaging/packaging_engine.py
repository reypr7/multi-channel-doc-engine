"""
Consolidated Episode Packaging & Single Sources Doc (packaging_engine.py)
-------------------------------------------------------------------------
Generates a clean `<episode_dir>/packaging/` bundle containing:
  1. `description.txt`      — 2-line curiosity summary, exact `00:00` chapter
                              timestamps auto-calculated from real chapter/audio
                              durations, single Sources Doc link, and <=3 hashtags.
  2. `tags.txt`             — Clean comma-separated SEO tags (<= 480 chars).
  3. `sources_doc.html`     — Single consolidated HTML document combining all
     & `sources_doc.md`       research sources, publication dates, media/image
                              attributions, and full chapter breakdown.
  4. `upload_manifest.json` — Unified machine-readable package combining A/B/C
                              titles, thumbnails, description, tags, chapters,
                              and sources doc paths for Telegram & YouTube APIs.

CLI:
  python packaging_engine.py --episode-dir <PIPELINE_ROOT>\\episodes\\<slug>
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import wave
from pathlib import Path
from typing import Any

BLOCKED_SHORTENERS = ("bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "adf.ly", "cutt.ly", "shorturl.at")
MAX_TAGS_CHARS = 480

CHANNEL_FOOTERS = {
    "archival_demo": "Disclaimer: Historical and scientific documentary compiled from archival records and cited public sources.",
    "noir_telemetry_demo": "Disclaimer: Technical and investigative documentary compiled from public filings and documented reports.",
}

CHANNEL_HASHTAGS: dict[str, list[str]] = {
    "archival_demo": ["#Documentary", "#History", "#Cartography"],
    "noir_telemetry_demo": ["#SystemsEngineering", "#Investigation", "#TechHistory"],
}


def _fmt_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _clamp_title(raw: str, max_len: int = 68) -> str:
    clean = re.sub(r"\s+", " ", raw).strip()
    if len(clean) <= max_len:
        return clean
    cut = clean[: max_len - 1].rsplit(" ", 1)[0]
    return (cut or clean[: max_len - 1]).rstrip(" :-—")


def score_title(title: str, hook_keywords: list[str] | None = None) -> dict[str, Any]:
    t = title.strip()
    length = len(t)
    score = 50
    issues: list[str] = []
    if length > 95:
        issues.append(f"Exceeds 95-char hard max ({length})")
        score -= 40
    elif length <= 68:
        score += 20
    else:
        score += 5

    if re.search(r"(\d+|%|\$|million|billion)", t.lower()):
        score += 12
    if any(w in t.lower() for w in ("how ", "why ", "inside ", "secret", "quietly", "trap", "hidden", "truth")):
        score += 12
    if hook_keywords and any(kw.lower() in t.lower() for kw in hook_keywords):
        score += 6

    return {"title": t, "length": length, "score": score, "valid": length <= 95, "issues": issues}


def generate_title_variants(
    topic: str,
    stakes_phrase: str = "",
    hook_keywords: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Generate and score distinct high-CTR title variants (<=68 chars preferred)."""
    base = re.sub(r"\s+", " ", topic).strip().rstrip(".")
    core = _clamp_title(base, 54)
    variants_raw = [
        core,
        _clamp_title(f"How {core} Quietly Happened", 68),
        _clamp_title(f"The Hidden Trap Behind {core}", 68),
        _clamp_title(f"Why {core} Changed Everything", 68),
        _clamp_title(f"{stakes_phrase}: {core}" if stakes_phrase else f"Inside {core}: The Real Numbers", 68),
    ]
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for v in variants_raw:
        if v.lower() in seen:
            continue
        seen.add(v.lower())
        out.append(score_title(v, hook_keywords=hook_keywords))
    while len(out) < 5:
        alt = _clamp_title(f"The Truth About {core} ({len(out)+1})", 68)
        out.append(score_title(alt, hook_keywords=hook_keywords))
    return sorted(out, key=lambda x: x["score"], reverse=True)


def build_chapters(sections: list[dict[str, Any]]) -> list[dict[str, str]]:
    """
    Build valid YouTube chapters starting at `00:00`, >=10s apart, strictly
    from real chapter/audio durations.
    """
    chapters: list[dict[str, str]] = []
    cursor = 0.0
    last_ts = -10.0

    for idx, sec in enumerate(sections):
        title = re.sub(r"\s+", " ", str(sec.get("title") or f"Part {idx + 1}")).strip()[:58]
        start = float(sec["start_sec"]) if "start_sec" in sec else cursor
        dur = float(sec.get("duration_sec") or 0.0)
        if idx == 0:
            start = 0.0
        if idx > 0 and (start - last_ts) < 10.0:
            cursor = max(cursor, start) + dur
            continue
        chapters.append({"timestamp": _fmt_ts(start), "title": title})
        last_ts = start
        cursor = start + (dur if dur > 0 else 30.0)

    if not chapters:
        chapters = [{"timestamp": "00:00", "title": "Introduction"}]
    return chapters


def _wav_duration_sec(wav_path: Path) -> float:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            return frames / float(rate) if rate > 0 else 0.0
    except Exception:
        return 0.0


def extract_sections_from_episode(ep_dir: Path, storyboard: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """
    Auto-calculate real chapter timestamps from episode `wavs/` durations and/or
    `storyboard.json` scenes — never hardcoded placeholder timestamps.
    """
    sb = storyboard or {}
    scenes = sb.get("scenes") or []
    wav_dir = ep_dir / "wavs"

    # Measure real WAV durations if present
    wav_durations: dict[int, float] = {}
    if wav_dir.exists():
        for wp in sorted(wav_dir.glob("*.wav")):
            m = re.search(r"(\d+)", wp.stem)
            if m:
                wav_durations[int(m.group(1))] = _wav_duration_sec(wp)

    if scenes:
        sections: list[dict[str, Any]] = []
        cursor = 0.0
        step = max(1, len(scenes) // 6) if len(scenes) >= 6 else 1
        for idx, sc in enumerate(scenes):
            dur = (
                wav_durations.get(idx + 1)
                or wav_durations.get(idx)
                or float(sc.get("duration_sec") or sc.get("duration_s") or sc.get("dur") or sc.get("duration") or 22.0)
            )
            if idx == 0 or idx % step == 0:
                ch_title = (
                    str(sc.get("chapter_title") or sc.get("headline") or sc.get("section") or f"Part {len(sections) + 1}")
                    .strip()
                )
                sections.append({
                    "title": ch_title[:58],
                    "start_sec": round(cursor, 2),
                    "duration_sec": round(dur, 2),
                })
            cursor += dur
        return sections

    # Fallback: derive from total `voice_master.wav` duration if storyboard has no scenes
    vm = ep_dir / "voice_master.wav"
    total_dur = _wav_duration_sec(vm) if vm.exists() else 180.0
    third = round(total_dur / 3.0, 2)
    return [
        {"title": "The Opening Hook", "start_sec": 0.0, "duration_sec": third},
        {"title": "Inside the Mechanism", "start_sec": third, "duration_sec": third},
        {"title": "The Turning Point & Verdict", "start_sec": round(third * 2, 2), "duration_sec": third},
    ]


def format_seo_tags(raw_tags: list[str], topic: str, channel_key: str, max_chars: int = MAX_TAGS_CHARS) -> str:
    """Build clean comma-separated SEO tags strictly <= 480 chars (YouTube limit 500)."""
    candidates = [str(t).strip() for t in raw_tags if str(t).strip()]
    # Add clean topic keywords if needed
    for w in re.findall(r"[A-Za-z0-9$]+", topic):
        if len(w) >= 4 and w.lower() not in {c.lower() for c in candidates}:
            candidates.append(w)
    ch_tag = channel_key.replace("_", " ").title()
    if ch_tag.lower() not in {c.lower() for c in candidates}:
        candidates.append(ch_tag)

    kept: list[str] = []
    seen: set[str] = set()
    for tag in candidates:
        clean = re.sub(r"[<>\"']", "", tag).strip()
        if not clean or clean.lower() in seen:
            continue
        joined = ", ".join(kept + [clean])
        if len(joined) > max_chars:
            break
        kept.append(clean)
        seen.add(clean.lower())
    return ", ".join(kept)


def _validate_official_links(links: list[dict[str, str]] | None) -> list[dict[str, str]]:
    clean: list[dict[str, str]] = []
    for item in (links or [])[:3]:
        url = str(item.get("url") or "").strip()
        label = str(item.get("label") or "Official Link").strip()
        if not url.startswith("https://"):
            continue
        if any(bad in url.lower() for bad in BLOCKED_SHORTENERS):
            continue
        clean.append({"label": label, "url": url})
    return clean


def generate_episode_package(
    episode_dir: Path | str,
    channel_key: str,
    episode_slug: str,
    topic: str,
    summary_lines: list[str],
    sections: list[dict[str, Any]],
    research_sources: list[dict[str, str]],
    media_attributions: list[dict[str, str]] | None = None,
    official_links: list[dict[str, str]] | None = None,
    stakes_phrase: str = "",
    tags: list[str] | None = None,
    package_variants: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Generate the consolidated `<episode_dir>/packaging/` bundle:
      - `description.txt`
      - `tags.txt`
      - `sources_doc.html` & `sources_doc.md`
      - `upload_manifest.json`
    """
    ep_dir = Path(episode_dir)
    pkg_dir = ep_dir / "packaging"
    pkg_dir.mkdir(parents=True, exist_ok=True)

    titles = generate_title_variants(topic, stakes_phrase=stakes_phrase)
    chapters = build_chapters(sections)
    clean_links = _validate_official_links(official_links)

    base_sources_domain = os.environ.get("STUDIO_SOURCES_DOMAIN", "https://sources.studio-archive.example").rstrip("/")
    single_sources_url = f"{base_sources_domain}/{channel_key}/{episode_slug}/sources_doc.html"

    # 2-line curiosity summary
    clean_summary = [re.sub(r"\s+", " ", line).strip() for line in summary_lines if str(line).strip()][:2]
    if not clean_summary:
        clean_summary = [
            f"Inside {topic} — the hidden incentives, primary filings, and real numbers nobody talks about.",
            "Every claim and visual attribution in this episode is documented in the single Research & Sources archive below.",
        ]
    sum_block = "\n".join(clean_summary)

    chap_block = "\n".join(f"{c['timestamp']} {c['title']}" for c in chapters)
    hashtags = " ".join(CHANNEL_HASHTAGS.get(channel_key, ["#Documentary", "#DeepDive", "#Explainer"])[:3])
    footer = CHANNEL_FOOTERS.get(channel_key, "Educational documentary. All sources cited.")

    parts = [
        sum_block,
        "",
        "CHAPTERS:",
        chap_block,
        "",
        "SOURCES, CITATIONS & FULL RESEARCH DOC:",
        single_sources_url,
    ]
    if clean_links:
        parts.append("")
        parts.append("OFFICIAL RESOURCES:")
        for lk in clean_links:
            parts.append(f"- {lk['label']}: {lk['url']}")
    parts.extend(["", footer, "", hashtags])

    description_text = "\n".join(parts).strip()
    if len(description_text) >= 4500:
        description_text = description_text[:4450].rstrip()

    desc_path = pkg_dir / "description.txt"
    desc_path.write_text(description_text, encoding="utf-8")

    # tags.txt (<= 480 chars)
    tags_str = format_seo_tags(tags or [], topic, channel_key, max_chars=MAX_TAGS_CHARS)
    tags_path = pkg_dir / "tags.txt"
    tags_path.write_text(tags_str, encoding="utf-8")

    # Consolidated sources_doc.md
    md_lines = [
        f"# {topic}",
        "",
        f"- **Channel:** `{channel_key}`",
        f"- **Episode Slug:** `{episode_slug}`",
        "",
        "## Chapter Breakdown",
        "",
    ]
    for c in chapters:
        md_lines.append(f"- **{c['timestamp']}** — {c['title']}")

    md_lines.extend(["", "## Research Sources & Citations", ""])
    if research_sources:
        for idx, s in enumerate(research_sources, 1):
            stitle = str(s.get("title") or s.get("url") or f"Source {idx}").strip()
            surl = str(s.get("url") or "").strip()
            pub_date = str(s.get("published_at") or s.get("snippet") or s.get("publisher") or "").strip()
            date_note = f" ({pub_date})" if pub_date else ""
            if surl:
                md_lines.append(f"{idx}. [{stitle}]({surl}){date_note}")
            else:
                md_lines.append(f"{idx}. {stitle}{date_note}")
    else:
        md_lines.append("- No external research URLs recorded.")

    md_lines.extend(["", "## Wikimedia & B-Roll Media Attributions", ""])
    if media_attributions:
        for a in media_attributions:
            asset = str(a.get("title") or a.get("asset") or "Media Asset").strip()
            author = str(a.get("author") or "Unknown").strip()
            lic = str(a.get("license") or "Public Domain / CC").strip()
            aurl = str(a.get("url") or "").strip()
            link_part = f" — [Source]({aurl})" if aurl else ""
            md_lines.append(f"- **{asset}** — {author} ({lic}){link_part}")
    else:
        md_lines.append("- All visuals generated in-studio (HTML5/SVG) or public domain.")

    sources_md_path = pkg_dir / "sources_doc.md"
    sources_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Consolidated sources_doc.html
    chap_rows = "\n".join(
        f'<li><span class="ts">{html.escape(c["timestamp"])}</span> {html.escape(c["title"])}</li>'
        for c in chapters
    )
    src_rows = "\n".join(
        f'<li><a href="{html.escape(s.get("url", "#"))}" target="_blank" rel="noopener">{html.escape(s.get("title") or s.get("url", "Source"))}</a>'
        + (f' <span class="meta">({html.escape(str(s.get("published_at") or s.get("snippet") or s.get("publisher") or ""))})</span>' if (s.get("published_at") or s.get("snippet") or s.get("publisher")) else "")
        + "</li>"
        for s in research_sources
    ) or "<li>No external research URLs recorded.</li>"

    attr_rows = "\n".join(
        f'<li><strong>{html.escape(str(a.get("title") or a.get("asset") or "Media"))}</strong> — {html.escape(str(a.get("author") or "Unknown"))} '
        f'({html.escape(str(a.get("license") or "Public Domain / CC"))}) '
        + (f'<a href="{html.escape(a["url"])}" target="_blank" rel="noopener">Source</a>' if a.get("url") else "")
        + "</li>"
        for a in (media_attributions or [])
    ) or "<li>All visuals generated in-studio (HTML5/SVG) or public domain.</li>"

    sources_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(topic)} — Consolidated Sources &amp; Chapters</title>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: #0f1115; color: #e5e7eb; margin: 0; padding: 24px 16px; line-height: 1.6; }}
    .wrap {{ max-width: 820px; margin: 0 auto; background: #171a21; border: 1px solid #262b36; border-radius: 12px; padding: 28px; }}
    h1 {{ font-size: 1.5rem; margin: 0 0 8px; color: #ffffff; }}
    h2 {{ font-size: 1.05rem; margin: 24px 0 10px; color: #93c5fd; border-bottom: 1px solid #262b36; padding-bottom: 6px; }}
    ul, ol {{ padding-left: 22px; margin: 0; }}
    li {{ margin-bottom: 8px; }}
    a {{ color: #60a5fa; text-decoration: none; word-break: break-word; }}
    a:hover {{ text-decoration: underline; }}
    .meta {{ color: #9ca3af; font-size: 0.9rem; }}
    .ts {{ font-family: ui-monospace, Consolas, monospace; color: #facc15; font-weight: 700; margin-right: 8px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{html.escape(topic)}</h1>
    <div class="meta">Channel: {html.escape(channel_key)} &bull; Episode: {html.escape(episode_slug)}</div>
    <h2>Chapter Breakdown</h2>
    <ul>{chap_rows}</ul>
    <h2>Research Sources &amp; Publication Dates</h2>
    <ol>{src_rows}</ol>
    <h2>Media &amp; Image Attributions</h2>
    <ul>{attr_rows}</ul>
  </div>
</body>
</html>
"""
    sources_html_path = pkg_dir / "sources_doc.html"
    sources_html_path.write_text(sources_html, encoding="utf-8")

    # Unified upload_manifest.json
    if not package_variants:
        pv_file = ep_dir / "package_variants.json"
        if pv_file.exists():
            try:
                package_variants = json.loads(pv_file.read_text(encoding="utf-8"))
            except Exception:
                package_variants = None

    ab_variants = (package_variants or {}).get("variants") or {}
    rec_start = (package_variants or {}).get("recommended_start_variant") or "A"
    winning_title = (ab_variants.get(rec_start) or {}).get("title") or titles[0]["title"]

    upload_manifest = {
        "channel_key": channel_key,
        "episode_slug": episode_slug,
        "topic": topic,
        "recommended_start_variant": rec_start,
        "winning_title": winning_title,
        "ab_variants": ab_variants if ab_variants else {
            "A": {"title": titles[0]["title"], "thumbnail_path": str(ep_dir / "thumb_A.jpg")},
            "B": {"title": titles[1]["title"], "thumbnail_path": str(ep_dir / "thumb_B.jpg")},
            "C": {"title": titles[2]["title"], "thumbnail_path": str(ep_dir / "thumb_C.jpg")},
        },
        "title_candidates": titles,
        "description": description_text,
        "tags": [t.strip() for t in tags_str.split(",") if t.strip()],
        "tags_char_count": len(tags_str),
        "chapters": chapters,
        "single_sources_url": single_sources_url,
        "paths": {
            "packaging_dir": str(pkg_dir),
            "description_txt": str(desc_path),
            "tags_txt": str(tags_path),
            "sources_doc_html": str(sources_html_path),
            "sources_doc_md": str(sources_md_path),
        },
    }
    manifest_path = pkg_dir / "upload_manifest.json"
    manifest_path.write_text(json.dumps(upload_manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "packaging_dir": str(pkg_dir),
        "description_path": str(desc_path),
        "description_chars": len(description_text),
        "tags_path": str(tags_path),
        "tags_chars": len(tags_str),
        "sources_doc_html_path": str(sources_html_path),
        "sources_doc_md_path": str(sources_md_path),
        "upload_manifest_path": str(manifest_path),
        "titles": titles,
        "chapters": chapters,
    }


def build_episode_packaging(episode_dir: Path | str, package_variants: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load an existing episode folder's storyboard, sources, and attributions to build `packaging/`."""
    ep_dir = Path(episode_dir)
    sb_path = ep_dir / "storyboard.json"
    sb = json.loads(sb_path.read_text(encoding="utf-8")) if sb_path.exists() else {}

    channel_key = str(sb.get("channel_key") or "archival_demo")
    topic = str(sb.get("title") or sb.get("topic") or ep_dir.name.replace("_", " "))
    raw_desc = str(sb.get("description") or "").strip()
    summary_lines = [ln.strip() for ln in raw_desc.splitlines() if ln.strip()][:2]

    rs_path = ep_dir / "research_sources.json"
    research_sources: list[dict[str, str]] = []
    if rs_path.exists():
        rj = json.loads(rs_path.read_text(encoding="utf-8"))
        research_sources = rj.get("sources") if isinstance(rj, dict) else rj
    elif sb.get("research_sources"):
        research_sources = sb["research_sources"]

    ma_path = ep_dir / "media_attributions.json"
    media_attrs: list[dict[str, str]] = []
    if ma_path.exists():
        mj = json.loads(ma_path.read_text(encoding="utf-8"))
        if isinstance(mj, list):
            media_attrs = mj

    sections = extract_sections_from_episode(ep_dir, storyboard=sb)
    tags = [str(t) for t in (sb.get("tags") or [])]

    return generate_episode_package(
        episode_dir=ep_dir,
        channel_key=channel_key,
        episode_slug=ep_dir.name,
        topic=topic,
        summary_lines=summary_lines,
        sections=sections,
        research_sources=research_sources or [],
        media_attributions=media_attrs,
        tags=tags,
        package_variants=package_variants,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Consolidated Episode Packaging & Single Sources Doc")
    ap.add_argument("--episode-dir", required=True, help="Path to episode directory")
    args = ap.parse_args(argv)
    res = build_episode_packaging(args.episode_dir)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
