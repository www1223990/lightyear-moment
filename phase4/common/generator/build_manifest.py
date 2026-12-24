#!/usr/bin/env python3
"""Build MANIFEST.json and phase4_deliverables.zip for phase4 deliverables."""
from __future__ import annotations
import hashlib, json, zipfile
from datetime import datetime, timezone
from pathlib import Path

PHASE4 = Path(__file__).resolve().parents[2]
ROOT = PHASE4.parent
ZIP_PATH = ROOT / "phase4_deliverables.zip"
MANIFEST = PHASE4 / "MANIFEST.json"
EXCLUDE_DIRS = {"__pycache__", ".ipynb_checkpoints"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".pid", ".tmp"}


def sha256_file(p: Path):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def included_files():
    out = []
    for p in sorted(PHASE4.rglob("*")):
        if not p.is_file(): continue
        if any(part in EXCLUDE_DIRS for part in p.parts): continue
        if p.name == "MANIFEST.json" or p == ZIP_PATH: continue
        if p.suffix in EXCLUDE_SUFFIX: continue
        if p.name.startswith("."): continue
        out.append(p)
    return out


def main():
    files = included_files()
    entries = []
    total = 0
    for p in files:
        size = p.stat().st_size
        total += size
        entries.append({"path": str(p.relative_to(PHASE4)), "bytes": size, "sha256": sha256_file(p)})
    manifest = {
        "project": "多源物理随机数生成器长期运行实验（第四阶段）",
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "root": str(PHASE4),
        "file_count": len(entries),
        "total_bytes_uncompressed": total,
        "archive": {"path": str(ZIP_PATH), "note": "SHA-256 written to sibling phase4_deliverables.zip.sha256; archive contains this manifest plus all listed files"},
        "files": entries,
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # zip includes MANIFEST.json and all included files; paths relative to chat project root so phase4/... is preserved
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(PHASE4.rglob("*")):
            if not p.is_file(): continue
            if any(part in EXCLUDE_DIRS for part in p.parts): continue
            if p.suffix in EXCLUDE_SUFFIX: continue
            if p.name.startswith("."): continue
            if p == ZIP_PATH: continue
            zf.write(p, arcname=str(p.relative_to(ROOT)))
    zh = sha256_file(ZIP_PATH)
    (ROOT / "phase4_deliverables.zip.sha256").write_text(f"{zh}  phase4_deliverables.zip\n", encoding="utf-8")
    print("files", len(entries), "uncompressed bytes", total)
    print("zip", ZIP_PATH, ZIP_PATH.stat().st_size, "sha256", zh)


if __name__ == "__main__":
    main()