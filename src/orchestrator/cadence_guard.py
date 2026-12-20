"""
Publishing Cadence Guard (cadence_guard.py)
-------------------------------------------
Enforces two hard long-form publishing limits per channel using `published_tracker.json`:
  1. Maximum 2 long-form videos per rolling 7-day (168-hour) window.
  2. Minimum 72-hour gap between any two long-form publishes on the same channel.

Public API:
  can_publish_now(channel_id)     -> dict
  next_eligible_slot(channel_id)  -> datetime (UTC)
  record_publish(...)             -> dict

CLI:
  python cadence_guard.py --self-test
  python -m src.orchestrator.cadence_guard --channel archival_demo
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
TRACKER_FILE = BASE_DIR / "published_tracker.json"

MAX_VIDEOS_PER_7_DAYS = 2
ROLLING_WINDOW_HOURS = 168.0  # 7 * 24h
MIN_GAP_HOURS = 72.0


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    raw = str(ts).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _load_tracker_entries(tracker_path: Path = TRACKER_FILE) -> list[dict[str, Any]]:
    if not tracker_path.exists():
        return []
    raw = json.loads(tracker_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("videos"), list):
        return raw["videos"]
    return []


def _channel_longform_timestamps(
    channel_id: str,
    tracker_path: Path = TRACKER_FILE,
) -> list[dt.datetime]:
    entries = _load_tracker_entries(tracker_path)
    out: list[dt.datetime] = []
    for item in entries:
        ch = str(item.get("channel_key") or item.get("channel_id") or "").strip()
        if ch != channel_id:
            continue
        fmt = str(item.get("format") or "long").lower()
        if fmt == "short" or item.get("is_short"):
            continue
        pub_dt = _parse_iso(item.get("published_at") or item.get("publish_at"))
        if pub_dt:
            out.append(pub_dt)
    out.sort()
    return out


def next_eligible_slot(
    channel_id: str,
    tracker_path: Path = TRACKER_FILE,
    now: dt.datetime | None = None,
) -> dt.datetime:
    """
    Compute the earliest UTC datetime when `channel_id` satisfies BOTH:
      - >= 72h since the most recent long-form publish
      - < 2 long-form publishes in the rolling 168h (7-day) window
    """
    now_dt = now or _utc_now()
    timestamps = _channel_longform_timestamps(channel_id, tracker_path=tracker_path)
    if not timestamps:
        return now_dt

    candidate = now_dt
    last_pub = timestamps[-1]
    gap_clear = last_pub + dt.timedelta(hours=MIN_GAP_HOURS)
    if gap_clear > candidate:
        candidate = gap_clear

    # Ensure rolling 168h window ending at `candidate` has < MAX_VIDEOS_PER_7_DAYS
    while True:
        win_start = candidate - dt.timedelta(hours=ROLLING_WINDOW_HOURS)
        in_window = [ts for ts in timestamps if win_start < ts <= candidate]
        if len(in_window) < MAX_VIDEOS_PER_7_DAYS:
            break
        # Wait until the oldest blocking publish exits the 168h rolling window
        oldest_blocking = in_window[-MAX_VIDEOS_PER_7_DAYS]
        candidate = oldest_blocking + dt.timedelta(hours=ROLLING_WINDOW_HOURS, seconds=1)

    return candidate


def can_publish_now(
    channel_id: str,
    tracker_path: Path = TRACKER_FILE,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """
    Evaluate whether `channel_id` may publish a long-form video right now.
    """
    now_dt = now or _utc_now()
    timestamps = _channel_longform_timestamps(channel_id, tracker_path=tracker_path)
    win_start = now_dt - dt.timedelta(hours=ROLLING_WINDOW_HOURS)
    recent_7d = [ts for ts in timestamps if win_start < ts <= now_dt]

    hours_since_last: float | None = None
    if timestamps:
        hours_since_last = round((now_dt - timestamps[-1]).total_seconds() / 3600.0, 2)

    slot = next_eligible_slot(channel_id, tracker_path=tracker_path, now=now_dt)
    allowed = slot <= now_dt

    reasons: list[str] = []
    if hours_since_last is not None and hours_since_last < MIN_GAP_HOURS:
        reasons.append(f"min_72h_gap_violation ({hours_since_last:.1f}h < {MIN_GAP_HOURS:.0f}h)")
    if len(recent_7d) >= MAX_VIDEOS_PER_7_DAYS:
        reasons.append(f"weekly_cap_reached ({len(recent_7d)}/{MAX_VIDEOS_PER_7_DAYS} in rolling 7d)")

    return {
        "channel_id": channel_id,
        "allowed": allowed,
        "reason": "; ".join(reasons) if reasons else "eligible",
        "recent_7d_count": len(recent_7d),
        "max_7d_count": MAX_VIDEOS_PER_7_DAYS,
        "hours_since_last": hours_since_last,
        "min_gap_hours": MIN_GAP_HOURS,
        "next_eligible_utc": slot.replace(microsecond=0).isoformat(),
    }


def record_publish(
    channel_id: str,
    video_id: str,
    episode_dir: str | Path,
    published_at: str | None = None,
    current_variant: str = "A",
    tracker_path: Path = TRACKER_FILE,
) -> dict[str, Any]:
    entries = _load_tracker_entries(tracker_path)
    pub_iso = published_at or _utc_now().replace(microsecond=0).isoformat()
    rec = {
        "video_id": video_id,
        "channel_key": channel_id,
        "episode_dir": str(episode_dir),
        "published_at": pub_iso,
        "current_variant": current_variant,
        "used_variants": [current_variant],
        "format": "long",
    }
    entries.append(rec)
    tracker_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tracker_path.with_name(f"{tracker_path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, tracker_path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return rec


def run_self_test() -> dict[str, Any]:
    """Verify both 72h gap block and 2-videos/week rolling cap offline."""
    now = dt.datetime(2026, 12, 18, 12, 0, 0, tzinfo=dt.timezone.utc)
    with tempfile.TemporaryDirectory(prefix="cadence_test_") as td:
        tmp_tracker = Path(td) / "published_tracker.json"

        # Case 1: 72-hour gap block (published 30h ago)
        t_30h = (now - dt.timedelta(hours=30)).isoformat()
        tmp_tracker.write_text(json.dumps([
            {"video_id": "v1", "channel_key": "archival_demo", "published_at": t_30h}
        ]), encoding="utf-8")
        c1 = can_publish_now("archival_demo", tracker_path=tmp_tracker, now=now)
        assert c1["allowed"] is False, f"Expected 72h block, got {c1}"
        assert "min_72h_gap_violation" in c1["reason"]
        s1 = next_eligible_slot("archival_demo", tracker_path=tmp_tracker, now=now)
        assert round((s1 - now).total_seconds() / 3600.0, 1) == 42.0

        # Case 2: 2-videos/week cap (published 100h ago & 150h ago -> >72h gap, but 2 in 7d)
        t_100h = (now - dt.timedelta(hours=100)).isoformat()
        t_150h = (now - dt.timedelta(hours=150)).isoformat()
        tmp_tracker.write_text(json.dumps([
            {"video_id": "v1", "channel_key": "noir_telemetry_demo", "published_at": t_150h},
            {"video_id": "v2", "channel_key": "noir_telemetry_demo", "published_at": t_100h},
        ]), encoding="utf-8")
        c2 = can_publish_now("noir_telemetry_demo", tracker_path=tmp_tracker, now=now)
        assert c2["allowed"] is False, f"Expected weekly cap block, got {c2}"
        assert "weekly_cap_reached" in c2["reason"]
        s2 = next_eligible_slot("noir_telemetry_demo", tracker_path=tmp_tracker, now=now)
        wait_h = (s2 - now).total_seconds() / 3600.0
        assert 17.9 <= wait_h <= 18.1, f"Expected ~18h wait until 150h video exits 168h window, got {wait_h}"

        # Case 3: Eligible channel (no recent videos)
        c3 = can_publish_now("fresh_demo", tracker_path=tmp_tracker, now=now)
        assert c3["allowed"] is True

        return {
            "cadence_guard_self_test": "PASS",
            "case_1_72h_gap_block": c1,
            "case_2_weekly_cap_block": c2,
            "case_3_clean_channel": c3,
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="YouTube Long-Form Publishing Cadence Guard")
    ap.add_argument("--self-test", action="store_true", help="Run offline 72h + 2/week verification")
    ap.add_argument("--channel", help="Check publish eligibility for a channel_id")
    ap.add_argument("--tracker", default=str(TRACKER_FILE), help="Path to published_tracker.json")
    args = ap.parse_args(argv)

    if args.self_test:
        print(json.dumps(run_self_test(), indent=2))
        return 0
    if args.channel:
        print(json.dumps(can_publish_now(args.channel, tracker_path=Path(args.tracker)), indent=2))
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
