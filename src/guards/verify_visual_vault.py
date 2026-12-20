from __future__ import annotations
import hashlib, sys
from pathlib import Path

from src.paths import VAULT_DIR

VAULT = VAULT_DIR
MANIFEST = VAULT / "manifest.sha256"

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def write_manifest() -> int:
    rows = []
    for p in sorted(VAULT.rglob("*")):
        if p.is_file() and p != MANIFEST:
            rows.append(f"{sha256_file(p)}  {p.relative_to(VAULT).as_posix()}")
    MANIFEST.write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"[MANIFEST WRITTEN] {len(rows)} files hashed -> {MANIFEST}")
    return len(rows)

def verify_manifest() -> None:
    if not MANIFEST.exists():
        raise RuntimeError(f"VISUAL_VAULT_TAMPERED: Missing {MANIFEST}")
    expected = {}
    for ln in MANIFEST.read_text(encoding="utf-8").splitlines():
        if "  " not in ln:
            continue
        digest, rel = ln.split("  ", 1)
        expected[rel] = digest.strip().lower()
    actual_files = {
        p.relative_to(VAULT).as_posix(): p
        for p in VAULT.rglob("*")
        if p.is_file() and p != MANIFEST
    }
    missing = sorted(set(expected) - set(actual_files))
    extra = sorted(set(actual_files) - set(expected))
    changed = [rel for rel, dig in expected.items() if rel in actual_files and sha256_file(actual_files[rel]) != dig]
    if missing or extra or changed:
        raise RuntimeError(
            f"VISUAL_VAULT_TAMPERED | changed={changed[:5]} missing={missing[:5]} extra={extra[:5]}"
        )
    print(f"[VAULT OK] {len(expected)} locked files match SHA-256 manifest.")

if __name__ == "__main__":
    if "--write" in sys.argv:
        write_manifest()
    else:
        verify_manifest()