from __future__ import annotations
import hashlib, json, sys
from pathlib import Path
from typing import Any
from PIL import Image

from src.paths import THUMB_HISTORY_DIR

HIST_DIR = THUMB_HISTORY_DIR
HIST_DIR.mkdir(parents=True, exist_ok=True)


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _dhash64(p: Path) -> int:
    im = Image.open(p).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata())
    bits = 0
    for r in range(8):
        base = r * 9
        for c in range(8):
            bits = (bits << 1) | (1 if px[base + c] > px[base + c + 1] else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _hist_path(channel_key: str) -> Path:
    safe = "".join(c if c.isalnum() or c == "_" else "_" for c in channel_key.lower())
    return HIST_DIR / f"thumb_history_{safe}.json"


def load_history(channel_key: str, last_n: int = 10) -> list[dict[str, Any]]:
    hp = _hist_path(channel_key)
    if not hp.exists():
        return []
    try:
        data = json.loads(hp.read_text(encoding="utf-8"))
        return list(data)[-last_n:] if isinstance(data, list) else []
    except Exception:
        return []


def check_thumbnail_unique(
    channel_key: str,
    thumb_path: Path,
    layout_archetype: str = "",
    last_n: int = 10,
    max_dhash_dist: int = 8,
) -> tuple[bool, str]:
    """
    Returns (is_unique, reason).
    Blocks exact SHA-256 matches, perceptual dHash near-duplicates,
    and consecutive identical layout archetypes within the last N uploads.
    """
    if not thumb_path.exists():
        return False, "missing_file"
    sha = _sha256(thumb_path)
    dh = _dhash64(thumb_path)
    hist = load_history(channel_key, last_n=last_n)

    for idx, entry in enumerate(reversed(hist)):
        if entry.get("sha256") == sha:
            return False, f"exact_sha256_match (upload -{idx+1}: {entry.get('title','')})"
        prev_dh = entry.get("dhash")
        if prev_dh is not None and _hamming(dh, int(prev_dh)) <= max_dhash_dist:
            return False, f"near_duplicate_dhash (dist={_hamming(dh, int(prev_dh))}, upload -{idx+1})"
    if layout_archetype and hist and str(hist[-1].get("layout") or "").lower() == layout_archetype.lower():
        return False, f"consecutive_layout_repeat ({layout_archetype})"
    return True, "ok"


def record_thumbnail(
    channel_key: str,
    thumb_path: Path,
    title: str = "",
    layout_archetype: str = "",
    last_n: int = 10,
) -> dict[str, Any]:
    hist = load_history(channel_key, last_n=last_n)
    entry = {
        "title": str(title)[:80],
        "file": thumb_path.name,
        "sha256": _sha256(thumb_path),
        "dhash": str(_dhash64(thumb_path)),
        "layout": str(layout_archetype or "").strip(),
    }
    hist.append(entry)
    hist = hist[-last_n:]
    _hist_path(channel_key).write_text(json.dumps(hist, indent=2), encoding="utf-8")
    return entry


if __name__ == "__main__":
    test_ch = "_selftest_channel"
    tmp_dir = HIST_DIR / "_tmp"
    tmp_dir.mkdir(exist_ok=True)
    p1 = tmp_dir / "t1.jpg"
    p2 = tmp_dir / "t2.jpg"
    Image.new("RGB", (128, 72), (30, 80, 140)).save(p1)
    Image.new("RGB", (128, 72), (31, 80, 141)).save(p2)  # near-duplicate

    _hist_path(test_ch).unlink(missing_ok=True)
    ok1, r1 = check_thumbnail_unique(test_ch, p1, layout_archetype="split_red")
    assert ok1, f"Expected first thumb ok, got {r1}"
    record_thumbnail(test_ch, p1, title="Ep 1", layout_archetype="split_red")

    ok2, r2 = check_thumbnail_unique(test_ch, p2, layout_archetype="center_card")
    assert not ok2, "Expected near-duplicate to be blocked!"
    print(f"[PASS] First thumb: {r1} | Near-duplicate blocked: {r2}")

    # Cleanup self-test files
    _hist_path(test_ch).unlink(missing_ok=True)
    p1.unlink(missing_ok=True)
    p2.unlink(missing_ok=True)
    tmp_dir.rmdir()