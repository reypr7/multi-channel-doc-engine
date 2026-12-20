"""
Strict 7-Day Post-Upload Auto-Cleanup (cleanup_manager.py)
----------------------------------------------------------
Manages episode upload status (`status.json`) and safely sweeps heavy
regenerable media files ONLY when an episode is confirmed uploaded AND
at least 7 full days have elapsed since `uploaded_at`.

Permanent metadata, scripts, descriptions, copyright attributions,
final thumbnails, and analytics snapshots are ALWAYS preserved.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.paths import EXPORT_DIR

DEFAULT_EXPORT_DIR = EXPORT_DIR
RETENTION_DAYS = 7

PERMANENT_FILENAMES = {
    "episode_state.json",
    "status.json",
    "script.txt",
    "description.txt",
    "attributions.txt",
    "analytics_snapshot.json",
}

HEAVY_DIR_NAMES = {
    "scenes",
    "audio_chunks",
    "media_cache",
    "_media_cache",
    "frames",
}

HEAVY_MEDIA_EXTENSIONS = {".mp4", ".wav", ".mp3", ".mkv", ".mov", ".tmp"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def mark_uploaded(
    episode_dir: Path | str,
    yt_id: str | None = None,
    fb_id: str | None = None,
) -> Path:
    """Write or update `status.json` with `uploaded: true` and UTC `uploaded_at`."""
    ep_dir = Path(episode_dir)
    if not ep_dir.exists() or not ep_dir.is_dir():
        raise FileNotFoundError(f"Episode directory not found: {ep_dir}")

    status_path = ep_dir / "status.json"
    data: dict[str, Any] = {}
    if status_path.exists():
        try:
            with open(status_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}

    now_iso = _utc_now().isoformat()
    data["uploaded"] = True
    data.setdefault("uploaded_at", now_iso)
    data["updated_at"] = now_iso
    if yt_id:
        data["yt_id"] = yt_id
    if fb_id:
        data["fb_id"] = fb_id

    _atomic_write_json(status_path, data)
    return status_path


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_permanent_file(path: Path, episode_dir: Path) -> bool:
    name_lower = path.name.lower()
    if name_lower in PERMANENT_FILENAMES:
        return True
    # Preserve final thumbnails (.png/.jpg/.jpeg) outside heavy cache/frame dirs
    rel_parts = [p.lower() for p in path.relative_to(episode_dir).parts[:-1]]
    in_heavy_dir = any(
        part in HEAVY_DIR_NAMES or part.endswith("_frames") or part.startswith("media_cache")
        for part in rel_parts
    )
    if not in_heavy_dir and path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
        return True
    return False


def _is_eligible_for_sweep(episode_dir: Path, now: datetime) -> tuple[bool, str]:
    status_path = episode_dir / "status.json"
    if not status_path.exists():
        return False, "missing status.json"
    try:
        with open(status_path, "r", encoding="utf-8") as f:
            status = json.load(f)
    except Exception as exc:
        return False, f"invalid status.json ({exc})"

    if status.get("uploaded") is not True:
        return False, "uploaded != true"

    uploaded_at = _parse_iso_utc(status.get("uploaded_at"))
    if uploaded_at is None:
        return False, "missing/invalid uploaded_at"

    age = now - uploaded_at
    if age < timedelta(days=RETENTION_DAYS):
        return False, f"age {age.days}d < {RETENTION_DAYS}d"

    return True, f"eligible (uploaded {age.days}d ago)"


def _discover_episode_dirs(root_dir: Path) -> list[Path]:
    """Find episode directories under the export root (folders with status.json or episode_state.json or media)."""
    if not root_dir.exists():
        return []
    candidates: set[Path] = set()
    for marker in ("status.json", "episode_state.json"):
        for p in root_dir.rglob(marker):
            if p.is_file():
                candidates.add(p.parent)
    return sorted(candidates)


def _collect_heavy_targets(episode_dir: Path) -> tuple[list[Path], list[Path]]:
    """Return (heavy_files, heavy_dirs) inside episode_dir, never touching permanent files."""
    heavy_files: list[Path] = []
    heavy_dirs: list[Path] = []

    for item in sorted(episode_dir.rglob("*")):
        if item.is_dir():
            name_l = item.name.lower()
            if name_l in HEAVY_DIR_NAMES or name_l.endswith("_frames") or name_l.startswith("media_cache"):
                heavy_dirs.append(item)
            continue

        if _is_permanent_file(item, episode_dir):
            continue

        rel_parts = [p.lower() for p in item.relative_to(episode_dir).parts[:-1]]
        in_heavy_dir = any(
            part in HEAVY_DIR_NAMES or part.endswith("_frames") or part.startswith("media_cache")
            for part in rel_parts
        )
        if in_heavy_dir or item.suffix.lower() in HEAVY_MEDIA_EXTENSIONS:
            heavy_files.append(item)

    return heavy_files, heavy_dirs


def sweep_episodes(
    root_dir: Path | str = DEFAULT_EXPORT_DIR,
    execute: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Scan episode folders under `root_dir`.
    If `execute=False` (dry-run), only reports what would be deleted.
    If `execute=True`, deletes heavy regenerable files for eligible episodes.
    """
    root = Path(root_dir)
    ref_now = now or _utc_now()
    episodes = _discover_episode_dirs(root)

    report: dict[str, Any] = {
        "root": str(root),
        "mode": "execute" if execute else "dry-run",
        "scanned": len(episodes),
        "eligible": 0,
        "skipped": 0,
        "bytes_freed": 0,
        "files_deleted": 0,
        "details": [],
    }

    for ep_dir in episodes:
        ok, reason = _is_eligible_for_sweep(ep_dir, ref_now)
        if not ok:
            report["skipped"] += 1
            report["details"].append({"episode": str(ep_dir), "action": "skip", "reason": reason})
            continue

        report["eligible"] += 1
        heavy_files, heavy_dirs = _collect_heavy_targets(ep_dir)
        ep_bytes = sum(f.stat().st_size for f in heavy_files if f.exists())
        deleted_names: list[str] = []

        for f in heavy_files:
            deleted_names.append(str(f.relative_to(ep_dir)))
            if execute and f.exists():
                f.unlink()

        if execute:
            # Remove empty heavy directories deepest-first
            for d in sorted(heavy_dirs, key=lambda p: len(p.parts), reverse=True):
                if d.exists() and not any(d.iterdir()):
                    d.rmdir()

        report["bytes_freed"] += ep_bytes
        report["files_deleted"] += len(heavy_files)
        report["details"].append(
            {
                "episode": str(ep_dir),
                "action": "delete" if execute else "would-delete",
                "reason": reason,
                "files": len(heavy_files),
                "bytes": ep_bytes,
                "sample": deleted_names[:10],
            }
        )

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="7-Day Post-Upload Auto-Cleanup Manager")
    sub = parser.add_subparsers(dest="command", required=True)

    p_mark = sub.add_parser("mark-uploaded", help="Mark an episode uploaded in status.json")
    p_mark.add_argument("episode_dir", help="Path to the episode folder")
    p_mark.add_argument("--yt-id", default=None, help="YouTube video ID")
    p_mark.add_argument("--fb-id", default=None, help="Facebook video ID")

    p_sweep = sub.add_parser("sweep", help="Sweep eligible episodes older than 7 days")
    p_sweep.add_argument("--root", default=str(DEFAULT_EXPORT_DIR), help="Root folder to scan")
    mode = p_sweep.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Preview deletions without removing files")
    mode.add_argument("--execute", action="store_true", help="Delete heavy regenerable files")

    args = parser.parse_args(argv)
    if args.command == "mark-uploaded":
        out = mark_uploaded(args.episode_dir, yt_id=args.yt_id, fb_id=args.fb_id)
        print(f"Updated upload status: {out}")
        return 0

    if args.command == "sweep":
        res = sweep_episodes(root_dir=args.root, execute=args.execute)
        print(json.dumps(res, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
