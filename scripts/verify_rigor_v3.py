#!/usr/bin/env python3
"""Verify the v3 rigourization report and output manifest hashes."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default=str(ROOT / "reports" / "entropy_assessment_v3.json"))
    ap.add_argument("--manifest", default=str(ROOT / "entropy_assessment_v3" / "provenance_manifest_v3.json"))
    args = ap.parse_args()
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    bad = []
    for item in manifest.get("files", []):
        p = ROOT / item["path"]
        if not p.exists():
            bad.append((item["path"], "missing"))
        elif _sha(p) != item["sha256"]:
            bad.append((item["path"], "sha_mismatch"))
    print(f"report_schema={report.get('schema')}")
    print(f"manifest_files={len(manifest.get('files', []))} mismatches={len(bad)}")
    print(f"protected_unchanged_during_run={report['historical_files']['unchanged_during_v3_run']}")
    for row in report.get("summary_table", []):
        print(f"  {row['source_key']:6s} {row['stream']:24s} {row['global_min_entropy_bits_per_byte']:.6f} bits/byte")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())