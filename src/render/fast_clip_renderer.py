"""
Fast Keyframe + FFmpeg Ken Burns Clip Renderer (fast_clip_renderer.py)
-----------------------------------------------------------------------
Replaces frame-by-frame Playwright PNG capture loops (~150-240 screenshots/cut)
with 1 crisp Chromium keyframe PNG + C-speed FFmpeg cosine zoompan / overlay
compositing (~1.5-3s per cut instead of 40-90s).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def _win_popen_kwargs() -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000
    return kw


def strip_heavy_blur_css(html_doc: str) -> str:
    """Remove expensive backdrop-filter / filter: blur() CSS layers for fast Chrome rendering."""
    cleaned = re.sub(r"backdrop-filter\s*:\s*[^;{}]+;?", "", html_doc, flags=re.IGNORECASE)
    cleaned = re.sub(r"-webkit-backdrop-filter\s*:\s*[^;{}]+;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"filter\s*:\s*blur\([^)]*\)\s*", "filter: none ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _zoompan_expr(motion: str, n_frames: int, subtle: bool = False) -> tuple[str, str, str]:
    n_f = max(12, int(n_frames))
    u = f"(1-cos(PI*min(on,{n_f})/{n_f}))/2"
    if subtle:
        # Gentle 4% cinema drift for graphic/editorial cards so typography stays razor sharp
        if motion == "pull_out":
            return f"1.045-0.04*{u}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
        if motion == "drift_right":
            return "1.04", f"(iw-iw/zoom)*{u}", "ih/2-(ih/zoom/2)"
        if motion == "drift_left":
            return "1.04", f"(iw-iw/zoom)*(1-{u})", "ih/2-(ih/zoom/2)"
        return f"1.005+0.04*{u}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"

    if motion == "pull_out":
        return f"1.16-0.14*{u}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if motion == "drift_right":
        return "1.14", f"(iw-iw/zoom)*{u}", "ih/2-(ih/zoom/2)"
    if motion == "drift_left":
        return "1.14", f"(iw-iw/zoom)*(1-{u})", "ih/2-(ih/zoom/2)"
    return f"1.02+0.14*{u}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"


def render_keyframe_kenburns_clip(
    ctx: Any,
    html_doc: str,
    beat_dur: float,
    clip_out: Path,
    motion: str = "push_in",
    fps: int = 24,
    vw: int = 1920,
    vh: int = 1080,
    overlay_video: Path | None = None,
    overlay_photo: Path | None = None,
    is_monochrome: bool = False,
    keyframe_ratio: float = 0.80,
    video_codec: str = "libx264",
) -> Path:
    """
    Capture 1 crisp keyframe PNG from Chromium at `beat_dur * keyframe_ratio`
    (when cards/labels/charts have settled), then animate + encode via FFmpeg.
    """
    clip_out.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(12, int(round(beat_dur * fps)))
    t_seek = max(0.05, min(beat_dur, beat_dur * keyframe_ratio))
    omit_bg = (overlay_video is not None and overlay_video.exists()) or (
        overlay_photo is not None and overlay_photo.exists()
    )

    keyframe_png = clip_out.with_suffix(".kf.png")
    fast_html = strip_heavy_blur_css(html_doc)

    pg = ctx.new_page()
    try:
        pg.set_content(fast_html, wait_until="domcontentloaded")
        pg.evaluate("() => document.fonts ? Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 800))]) : Promise.resolve()")
        pg.evaluate(
            f"() => {{ if (typeof window.renderAt === 'function') {{ window.renderAt({t_seek:.4f}, {beat_dur:.4f}, {beat_dur:.4f}, '{motion}', []); }} return new Promise(r => requestAnimationFrame(() => r())); }}"
        )
        pg.screenshot(path=str(keyframe_png), type="png", omit_background=omit_bg)
    finally:
        pg.close()

    if video_codec == "h264_mf":
        enc_args = ["-c:v", "h264_mf", "-b:v", "6M", "-maxrate", "9M"]
    else:
        enc_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"]

    kw = _win_popen_kwargs()
    try:
        if overlay_video is not None and overlay_video.exists():
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-stream_loop", "-1", "-i", str(overlay_video),
                "-loop", "1", "-t", f"{beat_dur:.4f}", "-i", str(keyframe_png),
                "-filter_complex",
                f"[0:v]scale={vw}:{vh}:force_original_aspect_ratio=increase,crop={vw}:{vh},eq=contrast=1.08:brightness=-0.03:saturation=0.90[v0];"
                f"[1:v]scale={vw}:{vh},format=rgba[ov];"
                "[v0][ov]overlay=0:0:shortest=1,format=yuv420p[out]",
                "-map", "[out]", "-t", f"{beat_dur:.4f}", "-r", str(fps),
                *enc_args, "-g", str(fps * 2), "-bf", "0", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-an", str(clip_out),
            ]
        elif overlay_photo is not None and overlay_photo.exists():
            # RULE B: Upscale 4x first (7680x4320) with centered float zoom + smooth Lanczos downscale
            zx, xx, yx = _zoompan_expr(motion, n_frames, subtle=True)
            bw = "hue=s=0,eq=contrast=1.20:brightness=-0.03," if is_monochrome else ""
            w4, h4 = vw * 4, vh * 4
            fc = (
                f"[0:v]scale={w4}:{h4}:force_original_aspect_ratio=increase:flags=lanczos,crop={w4}:{h4},{bw}"
                f"zoompan=z='{zx}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n_frames}:s={vw}x{vh}:fps={fps},"
                f"scale={vw}:{vh}:flags=lanczos,fps={fps},setsar=1,format=rgba[v0];"
                f"[1:v]scale={vw}:{vh},format=rgba[ov];"
                "[v0][ov]overlay=0:0:shortest=1,format=yuv420p[out]"
            )
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(overlay_photo),
                "-loop", "1", "-t", f"{beat_dur:.4f}", "-i", str(keyframe_png),
                "-filter_complex", fc,
                "-map", "[out]", "-t", f"{beat_dur:.4f}", "-r", str(fps),
                *enc_args, "-g", str(fps * 2), "-bf", "0", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-an", str(clip_out),
            ]
        else:
            # RULE A: NEVER apply FFmpeg zoompan to graphics/slides/cards/maps/charts containing text or thin borders
            fc = (
                f"[0:v]scale={vw}:{vh}:flags=lanczos,fps={fps},setsar=1,format=yuv420p[out]"
            )
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-loop", "1", "-t", f"{beat_dur:.4f}", "-i", str(keyframe_png),
                "-filter_complex", fc,
                "-map", "[out]", "-t", f"{beat_dur:.4f}", "-r", str(fps),
                *enc_args, "-g", str(fps * 2), "-bf", "0", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-an", str(clip_out),
            ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kw)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode("utf-8", errors="ignore")[-500:])
    finally:
        keyframe_png.unlink(missing_ok=True)
    return clip_out


def cap_visual_cuts(
    scenes: list[dict],
    durs: list[float],
    max_cuts: int = 56,
    fps: int = 24,
) -> tuple[list[dict], list[float]]:
    """
    Keep total visual cuts within <= max_cuts (45-60 range) by merging adjacent
    sub-beats from the same parent scene while preserving exact total audio duration.
    """
    if len(scenes) <= max_cuts:
        return scenes, durs

    sc_list = [dict(s) for s in scenes]
    dur_list = [float(d) for d in durs]

    while len(sc_list) > max_cuts:
        # Prefer merging adjacent cuts sharing the same parent scene prefix (e.g. '03_1_*' & '03_2_*')
        best_idx = -1
        best_combined = 1e9
        for i in range(len(sc_list) - 1):
            p1 = str(sc_list[i].get("id") or "").split("_", 1)[0]
            p2 = str(sc_list[i + 1].get("id") or "").split("_", 1)[0]
            if p1 == p2 and p1:
                comb = dur_list[i] + dur_list[i + 1]
                if comb < best_combined:
                    best_combined = comb
                    best_idx = i
        if best_idx < 0:
            # Fallback: merge shortest adjacent pair (never merge index 0 cold open)
            start_i = 1 if len(sc_list) > 2 else 0
            best_idx = min(range(start_i, len(sc_list) - 1), key=lambda idx: dur_list[idx] + dur_list[idx + 1])

        a = sc_list[best_idx]
        b = sc_list[best_idx + 1]
        merged = dict(a)
        merged["narration"] = (str(a.get("narration") or "").strip() + " " + str(b.get("narration") or "").strip()).strip()
        merged["subtitle"] = merged["narration"]
        merged_dur = round(round((dur_list[best_idx] + dur_list[best_idx + 1]) * fps) / float(fps), 6)

        sc_list[best_idx : best_idx + 2] = [merged]
        dur_list[best_idx : best_idx + 2] = [merged_dur]

    return sc_list, dur_list
