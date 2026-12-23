#!/usr/bin/env python3
"""Verify (and optionally re-download/verify) the two real raw observations.

This script never fabricates data.  It checks size + SHA-256 against the sealed
provenance record and, when given ``--download-url``, writes the file only after
the downloaded bytes match the expected hash.

Examples:
  python scripts/verify_observations.py
  python scripts/verify_observations.py --target extra --path /tmp/paf_241013_233305_B01.rf
  python scripts/verify_observations.py --target extra --download-url <CSIRO_DAP_URL> --out /tmp/extra.rf
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

TARGETS = {
    "primary": {
        "filename": "paf_241017_160822_B02.rf",
        "relpath": "data_raw/paf_241017_160822_B02.rf",
        "size_bytes": 9529920,
        "sha256": "5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d",
        "target_pulsar": "J0437-4715",
        "attribution": (
            "Parkes PSRFITS, project P737, backend Boreas; no original CSIRO DAP sidecar "
            "was present in the sealed project record, so collection/dataObjectId are not asserted."
        ),
    },
    "extra": {
        "filename": "paf_241013_233305_B01.rf",
        "relpath": "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf",
        "size_bytes": 7156800,
        "sha256": "99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239",
        "target_pulsar": "J1022+1001",
        "attribution": (
            "CSIRO Data Access Portal collection csiro:77994, dataObjectId 2981037v001, "
            "https://data.csiro.au/collection/csiro:77994"
        ),
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file(path: Path, expected: dict) -> tuple[bool, str]:
    if not path.exists():
        return False, f"missing: {path}"
    size = path.stat().st_size
    digest = sha256_file(path)
    ok = bool(size == expected["size_bytes"] and digest == expected["sha256"])
    detail = (
        f"size={size} expected_size={expected['size_bytes']} "
        f"sha256={digest} expected_sha256={expected['sha256']} match={ok}"
    )
    return ok, detail


def download_and_verify(url: str, out_path: Path, expected: dict) -> int:
    if out_path.exists():
        ok, detail = verify_file(out_path, expected)
        if ok:
            print(f"already verified, not overwriting: {out_path}")
            print(" ", detail)
            return 0
        print(f"refusing to overwrite existing mismatching file: {out_path}", file=sys.stderr)
        print(f"  {detail}", file=sys.stderr)
        return 2
    out_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "lightyear-moment/1.0.0 verify-observations"})
    fd, tmp_name = tempfile.mkstemp(prefix="lightyear_dl_", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as dst, urllib.request.urlopen(req, timeout=120) as src:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
        ok, detail = verify_file(tmp_path, expected)
        if not ok:
            print("ERROR: downloaded file failed provenance verification; not saving.", file=sys.stderr)
            print(f"  {detail}", file=sys.stderr)
            return 2
        os.replace(tmp_path, out_path)
        print(f"downloaded and verified: {out_path}")
        print(f"  {detail}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: download/verify failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify real Parkes PSRFITS observations by size and SHA-256")
    ap.add_argument("--target", choices=["primary", "extra", "all"], default="all")
    ap.add_argument("--path", default=None, help="alternative local file path to verify for the chosen target")
    ap.add_argument("--download-url", default=None, help="optional URL; bytes are saved only if hash matches")
    ap.add_argument("--out", default=None, help="output path for --download-url (required with --download-url)")
    args = ap.parse_args(argv)

    names = ["primary", "extra"] if args.target == "all" else [args.target]
    if args.download_url:
        if args.target == "all" or not args.out:
            print("ERROR: --download-url requires a single --target and --out PATH", file=sys.stderr)
            return 2
        return download_and_verify(args.download_url, Path(args.out), TARGETS[args.target])

    all_ok = True
    for name in names:
        exp = TARGETS[name]
        if args.path:
            if args.target == "all":
                print("ERROR: --path requires a single --target", file=sys.stderr)
                return 2
            p = Path(args.path)
        else:
            p = REPO_ROOT / exp["relpath"]
        ok, detail = verify_file(p, exp)
        all_ok = all_ok and ok
        print(f"[{name}] {exp['target_pulsar']} {p}")
        print(f"  {detail}")
        print(f"  attribution: {exp['attribution']}")
        print(f"  expected_filename: {exp['filename']}")
    if not all_ok:
        print("VERIFICATION FAILED", file=sys.stderr)
        return 1
    print("ALL OBSERVATION FILES VERIFIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())