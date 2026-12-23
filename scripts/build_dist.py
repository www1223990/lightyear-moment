#!/usr/bin/env python3
"""Build release artifacts: wheel/sdist and optionally a PyInstaller executable.

Usage (from repository root):
  python scripts/build_dist.py --wheel-only
  python scripts/build_dist.py --all

Artifacts go to ``dist/`` (gitignored).  The script never touches protected
historical artifacts and never writes salts/seeds.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def run(cmd: list[str], cwd: Path = REPO_ROOT) -> int:
    print("+", " ".join(cmd))
    return subprocess.call(cmd, cwd=str(cwd))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wheel-only", action="store_true")
    ap.add_argument("--all", action="store_true", help="build wheel/sdist and PyInstaller executable")
    args = ap.parse_args(argv)
    dist = REPO_ROOT / "dist"
    dist.mkdir(exist_ok=True)
    rc = run([sys.executable, "-m", "build", "--wheel", "--sdist", "--outdir", str(dist)])
    if rc != 0:
        print("ERROR: python -m build failed; install build with `pip install build wheel`", file=sys.stderr)
        return rc
    if args.all and not args.wheel_only:
        pkgdist = REPO_ROOT / "packaging" / "dist"
        rc = run([sys.executable, "-m", "PyInstaller", "packaging/lightyear-moment.spec",
                  "--noconfirm", "--clean", "--distpath", str(pkgdist), "--workpath", str(REPO_ROOT / "packaging" / "build")])
        if rc != 0:
            return rc
        for p in pkgdist.iterdir():
            if p.is_file() and p.suffix in (".exe", ""):
                shutil.copy2(p, dist / p.name)
    for p in sorted(dist.iterdir()):
        if p.is_file() and p.suffix in (".whl", ".gz", ".exe", ""):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for c in iter(lambda: f.read(1 << 20), b""):
                    h.update(c)
            print(f"artifact: {p.name} size={p.stat().st_size} sha256={h.hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())