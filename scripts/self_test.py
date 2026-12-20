"""Standalone offline self-test for core integrity, dedupe, pacing, and cadence guards.

Runs entirely inside a temporary directory with zero external API calls.
Usage:
    python scripts/self_test.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_thumb_dedupe(tmp: Path) -> None:
    os.environ["THUMB_HISTORY_DIR"] = str(tmp / "thumb_history")
    from src.guards import thumb_dedupe_guard as tdg

    tdg.HIST_DIR = tmp / "thumb_history"
    tdg.HIST_DIR.mkdir(parents=True, exist_ok=True)

    p1 = tmp / "thumb_1.jpg"
    p2 = tmp / "thumb_2_near_dup.jpg"
    p3 = tmp / "thumb_3_distinct.jpg"

    Image.new("RGB", (128, 72), (30, 80, 140)).save(p1)
    Image.new("RGB", (128, 72), (31, 80, 141)).save(p2)  # perceptual near-duplicate

    distinct = Image.new("RGB", (128, 72), (235, 228, 214))
    for x in range(0, 64):
        for y in range(0, 72):
            distinct.putpixel((x, y), (18, 22, 28))
    distinct.save(p3)

    ch = "archival_demo"
    ok1, r1 = tdg.check_thumbnail_unique(ch, p1, layout_archetype="split_plate")
    assert ok1, f"Expected first thumbnail to pass, got: {r1}"
    tdg.record_thumbnail(ch, p1, title="Demo Episode 1", layout_archetype="split_plate")

    ok2, r2 = tdg.check_thumbnail_unique(ch, p1, layout_archetype="center_card")
    assert not ok2 and "exact_sha256_match" in r2, f"Expected SHA-256 block, got: {r2}"

    ok3, r3 = tdg.check_thumbnail_unique(ch, p2, layout_archetype="center_card")
    assert not ok3 and "near_duplicate_dhash" in r3, f"Expected dHash block, got: {r3}"

    ok4, r4 = tdg.check_thumbnail_unique(ch, p3, layout_archetype="split_plate")
    assert not ok4 and "consecutive_layout_repeat" in r4, f"Expected layout repeat block, got: {r4}"

    ok5, r5 = tdg.check_thumbnail_unique(ch, p3, layout_archetype="center_card")
    assert ok5, f"Expected distinct thumbnail + new layout to pass, got: {r5}"

    print("[PASS] thumb_dedupe_guard: SHA-256, dHash, and layout-repeat blocks verified.")


def test_visual_vault(tmp: Path) -> None:
    from src.guards import verify_visual_vault as vvv

    vault_dir = tmp / "mock_vault"
    (vault_dir / "templates").mkdir(parents=True, exist_ok=True)
    tpl = vault_dir / "templates" / "demo_template.py"
    tpl.write_text("TEMPLATE_VERSION = 1\n", encoding="utf-8")

    vvv.VAULT = vault_dir
    vvv.MANIFEST = vault_dir / "manifest.sha256"

    count = vvv.write_manifest()
    assert count == 1, f"Expected 1 hashed file, got {count}"
    vvv.verify_manifest()

    # Tamper simulation
    tpl.write_text("TEMPLATE_VERSION = 2  # unauthorized edit\n", encoding="utf-8")
    tamper_caught = False
    try:
        vvv.verify_manifest()
    except RuntimeError as exc:
        tamper_caught = "VISUAL_VAULT_TAMPERED" in str(exc)
    assert tamper_caught, "Expected VISUAL_VAULT_TAMPERED on modified file!"
    print("[PASS] verify_visual_vault: manifest write, verify, and tamper detection verified.")


def test_variety_and_av_sync() -> None:
    from src.guards.visual_variety_guard import (
        enforce_no_loop_plan,
        lock_subbeat_durations_to_wavs,
    )

    wav_durs = [3.65 + (i % 7) * 0.21 for i in range(225)]
    sub_weights = [[1.0] if i % 4 else [0.55, 0.45] for i in range(225)]
    locked = lock_subbeat_durations_to_wavs(wav_durs, sub_weights, fps=24)
    drift = abs(sum(sum(g) for g in locked) - sum(wav_durs))
    assert drift < 0.05, f"AV drift exceeded 0.05s: {drift:.4f}s"

    narr_samples = [
        "Cargo routed from offshore ports through Zurich and Singapore.",
        "Revenue surged 420% from twelve million to sixty-two million dollars.",
        "The declassified filing memo contradicted the internal audit ledger.",
        "Investigator reviewed the final harbor logbook entry.",
        "Inside the empty warehouse, every shipping crate sat untouched.",
    ]
    for ch, loop3 in [
        (
            "archival_demo",
            ["archival_dark_relief_date_map", "archival_parchment_desk", "archival_polaroid_board"],
        ),
        (
            "noir_telemetry_demo",
            ["telemetry_double_ledger_glitch", "telemetry_waterfall_chart", "telemetry_corridor_map"],
        ),
    ]:
        sb = [
            {"id": i, "template": loop3[i % 3], "narration": narr_samples[i % len(narr_samples)]}
            for i in range(225)
        ]
        _, rep = enforce_no_loop_plan(sb, ch, target_minutes=15.0)
        assert rep["max_graph_uses"] <= 2
        assert rep["total_map_uses"] <= rep["map_cap"]
        assert rep["consec_graphic_dupes"] == 0 and rep["consec_frame_dupes"] == 0

    print(f"[PASS] visual_variety_guard: 225-beat AV drift={drift:.4f}s (<0.05s), zero consecutive dupes.")


def test_cadence_guard(tmp: Path) -> None:
    from src.orchestrator.cadence_guard import can_publish_now, run_self_test

    res = run_self_test()
    assert res["cadence_guard_self_test"] == "PASS"

    tracker = tmp / "tracker.json"
    now = dt.datetime.now(dt.timezone.utc)
    tracker.write_text(
        json.dumps([{"video_id": "v1", "channel_key": "archival_demo", "published_at": now.isoformat()}]),
        encoding="utf-8",
    )
    chk = can_publish_now("archival_demo", tracker_path=tracker, now=now)
    assert chk["allowed"] is False
    print("[PASS] cadence_guard: 72h gap and 2/week rolling cap verified.")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="doc_engine_selftest_") as td:
        tmp = Path(td)
        test_thumb_dedupe(tmp)
        test_visual_vault(tmp)
        test_variety_and_av_sync()
        test_cadence_guard(tmp)
    print("\n[ALL SELF-TESTS PASSED]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
