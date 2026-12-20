"""
Crash-Proof Checkpoints & Full Visual Continuity (checkpoint_manager.py)
------------------------------------------------------------------------
Protects multi-step documentary episode builds against power cuts, laptop
shutdowns, or internet drops using:
  1. Frozen Blueprint (`episode_state.json`) saved before rendering starts.
  2. Granular Atomic Checkpoints (`checkpoint.json`) per step & exact index.
  3. Atomic temp-file + os.replace() writes and ffprobe stream/duration checks.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def atomic_write_json(path: Path | str, data: dict[str, Any]) -> Path:
    """Write JSON atomically using a sibling temp file + os.replace()."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target


def verify_media_ffprobe(
    file_path: Path | str,
    media_type: str | None = None,
    min_duration: float = 0.01,
) -> tuple[bool, float, str]:
    """
    Verify a rendered .wav or .mp4 file using ffprobe.
    Returns (is_valid, duration_seconds, detail_message).
    """
    p = Path(file_path)
    if not p.exists() or not p.is_file() or p.stat().st_size == 0:
        return False, 0.0, "file missing or empty"

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name:format=duration",
        "-of",
        "json",
        str(p),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            **_subprocess_kwargs(),
        )
    except Exception as exc:
        return False, 0.0, f"ffprobe failed to execute: {exc}"

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
        return False, 0.0, f"ffprobe error: {err}"

    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return False, 0.0, f"invalid ffprobe json: {exc}"

    streams = info.get("streams") or []
    if not streams:
        return False, 0.0, "no media streams found"

    if media_type in ("audio", "video"):
        if not any(s.get("codec_type") == media_type for s in streams):
            return False, 0.0, f"missing required {media_type} stream"

    fmt_dur_raw = (info.get("format") or {}).get("duration")
    try:
        duration = float(fmt_dur_raw) if fmt_dur_raw is not None else 0.0
    except (TypeError, ValueError):
        duration = 0.0

    if duration <= min_duration:
        return False, duration, f"duration {duration:.4f}s <= {min_duration}s"

    return True, duration, "ok"


def atomic_finalize_media(
    tmp_path: Path | str,
    final_path: Path | str,
    media_type: str | None = None,
    verify: bool = True,
) -> Path:
    """
    Verify a temp media file with ffprobe (if verify=True) and atomically move
    it into final_path via os.replace().
    """
    src = Path(tmp_path)
    dst = Path(final_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if verify:
        ok, dur, msg = verify_media_ffprobe(src, media_type=media_type)
        if not ok:
            raise RuntimeError(f"Media verification failed for {src.name}: {msg} (dur={dur:.3f}s)")
    os.replace(src, dst)
    return dst


def _default_checkpoint(total_chunks: int = 0, total_scenes: int = 0) -> dict[str, Any]:
    now = _utc_now_iso()
    return {
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "steps": {
            "script": False,
            "tts_chunks": {
                "total": int(total_chunks),
                "completed": [],
                "files": {},
            },
            "media_assets": False,
            "visual_scenes": {
                "total": int(total_scenes),
                "completed": [],
                "files": {},
            },
            "final_mux": False,
            "thumbnails": False,
            "shorts": False,
        },
    }


def _state_path(episode_dir: Path | str) -> Path:
    return Path(episode_dir) / "episode_state.json"


def _checkpoint_path(episode_dir: Path | str) -> Path:
    return Path(episode_dir) / "checkpoint.json"


def init_episode_state(
    episode_dir: Path | str,
    channel_key: str,
    topic: str,
    full_script: str,
    tts_chunks: list[Any],
    storyboard: list[dict[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    """
    Save the frozen episode blueprint (`episode_state.json`) before rendering
    starts, and initialize `checkpoint.json` if it does not already exist.
    If `episode_state.json` already exists on resume, it is loaded and returned
    to preserve 100% of the frozen plan.
    """
    ep_dir = Path(episode_dir)
    ep_dir.mkdir(parents=True, exist_ok=True)
    sp = _state_path(ep_dir)
    cp = _checkpoint_path(ep_dir)

    if sp.exists():
        state = load_episode_state(ep_dir)
    else:
        now = _utc_now_iso()
        state = {
            "version": 1,
            "created_at": now,
            "updated_at": now,
            "channel_key": channel_key,
            "topic": topic,
            "full_script": full_script,
            "ordered_tts_chunks": list(tts_chunks),
            "storyboard": list(storyboard),
        }
        if extra:
            state["extra"] = extra
        atomic_write_json(sp, state)

    if not cp.exists():
        ckpt = _default_checkpoint(
            total_chunks=len(state.get("ordered_tts_chunks") or []),
            total_scenes=len(state.get("storyboard") or []),
        )
        if state.get("full_script"):
            ckpt["steps"]["script"] = True
        atomic_write_json(cp, ckpt)

    return state


def load_episode_state(episode_dir: Path | str) -> dict[str, Any]:
    """Load the frozen `episode_state.json` blueprint for an episode."""
    sp = _state_path(episode_dir)
    if not sp.exists():
        raise FileNotFoundError(f"episode_state.json not found in {episode_dir}")
    with open(sp, "r", encoding="utf-8") as f:
        return json.load(f)


def load_checkpoint(episode_dir: Path | str) -> dict[str, Any]:
    """Load `checkpoint.json` (or return a fresh default structure if absent)."""
    cp = _checkpoint_path(episode_dir)
    if not cp.exists():
        return _default_checkpoint()
    with open(cp, "r", encoding="utf-8") as f:
        return json.load(f)


def save_checkpoint(episode_dir: Path | str, data: dict[str, Any]) -> Path:
    """Atomically save `checkpoint.json`."""
    data["updated_at"] = _utc_now_iso()
    return atomic_write_json(_checkpoint_path(episode_dir), data)


def mark_step_done(episode_dir: Path | str, step_name: str, value: Any = True) -> dict[str, Any]:
    """Mark a top-level step (`script`, `media_assets`, `final_mux`, `thumbnails`, `shorts`) done."""
    ckpt = load_checkpoint(episode_dir)
    ckpt.setdefault("steps", {})[step_name] = value
    save_checkpoint(episode_dir, ckpt)
    return ckpt


def _is_indexed_item_done(
    episode_dir: Path | str,
    group_key: str,
    idx: int,
    file_path: Path | str | None,
    media_type: str,
) -> bool:
    ckpt = load_checkpoint(episode_dir)
    group = (ckpt.get("steps") or {}).get(group_key) or {}
    completed = set(int(i) for i in (group.get("completed") or []))
    if int(idx) not in completed:
        return False

    target = Path(file_path) if file_path is not None else None
    if target is None:
        recorded = (group.get("files") or {}).get(str(idx))
        if recorded:
            target = Path(recorded)
            if not target.is_absolute():
                target = Path(episode_dir) / target

    if target is not None:
        ok, _, _ = verify_media_ffprobe(target, media_type=media_type)
        return ok
    return True


def _mark_indexed_item_done(
    episode_dir: Path | str,
    group_key: str,
    idx: int,
    file_path: Path | str | None,
    media_type: str,
    verify: bool = True,
) -> dict[str, Any]:
    if verify and file_path is not None:
        ok, dur, msg = verify_media_ffprobe(file_path, media_type=media_type)
        if not ok:
            raise RuntimeError(
                f"Cannot mark {group_key}[{idx}] done; ffprobe check failed for {file_path}: {msg} (dur={dur:.3f}s)"
            )

    ckpt = load_checkpoint(episode_dir)
    steps = ckpt.setdefault("steps", {})
    group = steps.setdefault(group_key, {"total": 0, "completed": [], "files": {}})
    completed = sorted(set(int(i) for i in (group.get("completed") or [])) | {int(idx)})
    group["completed"] = completed
    if int(group.get("total", 0)) < len(completed):
        group["total"] = max(int(group.get("total", 0)), int(idx) + 1)

    if file_path is not None:
        ep_dir = Path(episode_dir).resolve()
        fp = Path(file_path).resolve()
        try:
            rel = fp.relative_to(ep_dir)
            group.setdefault("files", {})[str(idx)] = str(rel).replace("\\", "/")
        except ValueError:
            group.setdefault("files", {})[str(idx)] = str(fp)

    save_checkpoint(episode_dir, ckpt)
    return ckpt


def is_chunk_done(
    episode_dir: Path | str,
    idx: int,
    chunk_path: Path | str | None = None,
) -> bool:
    """Return True if TTS chunk `idx` is recorded complete and passes ffprobe."""
    return _is_indexed_item_done(episode_dir, "tts_chunks", idx, chunk_path, "audio")


def mark_chunk_done(
    episode_dir: Path | str,
    idx: int,
    chunk_path: Path | str | None = None,
    verify: bool = True,
) -> dict[str, Any]:
    """Verify (optional ffprobe) and atomically mark TTS chunk `idx` complete."""
    return _mark_indexed_item_done(episode_dir, "tts_chunks", idx, chunk_path, "audio", verify=verify)


def is_scene_done(
    episode_dir: Path | str,
    idx: int,
    scene_path: Path | str | None = None,
) -> bool:
    """Return True if visual scene `idx` is recorded complete and passes ffprobe."""
    return _is_indexed_item_done(episode_dir, "visual_scenes", idx, scene_path, "video")


def mark_scene_done(
    episode_dir: Path | str,
    idx: int,
    scene_path: Path | str | None = None,
    verify: bool = True,
) -> dict[str, Any]:
    """Verify (optional ffprobe) and atomically mark visual scene `idx` complete."""
    return _mark_indexed_item_done(episode_dir, "visual_scenes", idx, scene_path, "video", verify=verify)


def get_resume_summary(episode_dir: Path | str) -> dict[str, Any]:
    """Return a concise summary of completed vs. remaining work for an episode."""
    ep_dir = Path(episode_dir)
    ckpt = load_checkpoint(ep_dir)
    steps = ckpt.get("steps") or {}

    tts = steps.get("tts_chunks") or {}
    tts_total = int(tts.get("total") or 0)
    tts_done = sorted(int(i) for i in (tts.get("completed") or []))
    tts_next = next((i for i in range(tts_total) if i not in set(tts_done)), tts_total)

    vis = steps.get("visual_scenes") or {}
    vis_total = int(vis.get("total") or 0)
    vis_done = sorted(int(i) for i in (vis.get("completed") or []))
    vis_next = next((i for i in range(vis_total) if i not in set(vis_done)), vis_total)

    return {
        "episode_dir": str(ep_dir),
        "has_state": _state_path(ep_dir).exists(),
        "has_checkpoint": _checkpoint_path(ep_dir).exists(),
        "script_done": bool(steps.get("script")),
        "media_assets_done": bool(steps.get("media_assets")),
        "tts_completed": len(tts_done),
        "tts_total": tts_total,
        "next_tts_index": tts_next,
        "scenes_completed": len(vis_done),
        "scenes_total": vis_total,
        "next_scene_index": vis_next,
        "final_mux_done": bool(steps.get("final_mux")),
        "thumbnails_done": bool(steps.get("thumbnails")),
        "shorts_done": bool(steps.get("shorts")),
    }
