#!/usr/bin/env python3
"""Build reports/repo_manifest.json for 光年一瞬 / Lightyear Moment v1.0.0.

Verifies all protected historical artifacts, checks public root mirrors against
the legacy archive copies, scans for accidental secret/salt/raw-payload fields,
runs the unittest suite (unless --skip-tests), and writes a release manifest
containing hashes for every tracked repository file (except VCS metadata,
caches, release archives, and the manifest itself).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lightyear_moment import __version__  # noqa: E402
from lightyear_moment.config import (  # noqa: E402
    CSPRNG_INFO_LABEL,
    DOMAIN_LABEL_NOTE,
    MERGE_HASH_MIX_LABEL,
    OUTPUTS_DIR,
    PROTECTED_ARTIFACTS,
    REPORTS_DIR,
    WHITEN_DOMAIN_LABEL,
)

SKIP_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".cache", ".venv", "venv", "dist", "build", "lightyear_moment.egg-info",
}
SKIP_SUFFIXES = {".pyc", ".pyo"}
TEXT_SUFFIXES = {".py", ".md", ".json", ".csv", ".toml", ".txt", ".cff", ".yml", ".yaml", ".cfg", ".ini"}
SCAN_PATTERNS = {
    "salt_hex_assignment": re.compile(r"salt_hex\s*[:=]\s*[\"'][0-9a-fA-F]{16,}"),
    "salt_literal_json": re.compile(r"\"salt\"\s*:\s*\"[0-9a-fA-F]{16,}\""),
    "seed_literal_json": re.compile(r"\"(?:seed|internal_seed)\"\s*:\s*\"[0-9a-fA-F]{16,}\""),
    "private_salt_value_assignment": re.compile(r"private_salt_value\s*[:=]"),
    "internal_seed_hex": re.compile(r"internal_seed_hex"),
    "raw_payload_hex": re.compile(r"raw_payload_hex"),
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_repo_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.suffix in SKIP_SUFFIXES:
                continue
            if p.name.endswith(".tar.gz"):
                continue
            if p.name == ".gitignore":
                yield p
            else:
                yield p


def check_protected(root: Path) -> dict:
    artifacts = {}
    for rel, expected in sorted(PROTECTED_ARTIFACTS.items()):
        p = root / rel
        actual = sha256_file(p) if p.exists() else None
        artifacts[rel] = {
            "expected_sha256": expected,
            "actual_sha256": actual,
            "exists": p.exists(),
            "unchanged": bool(actual == expected),
        }
    return {
        "count": len(artifacts),
        "all_unchanged": bool(artifacts and all(v["unchanged"] for v in artifacts.values())),
        "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "artifacts": artifacts,
    }


def check_public_mirrors(root: Path) -> dict:
    legacy_root = root / "pulsar_entropy"
    checks = []
    all_match = True
    for sub, pub in (("outputs", OUTPUTS_DIR), ("reports", REPORTS_DIR)):
        legacy_dir = legacy_root / sub
        if not legacy_dir.exists():
            continue
        for p in sorted(legacy_dir.iterdir()):
            if not p.is_file():
                continue
            mirror = Path(pub) / p.name
            same = mirror.exists() and sha256_file(mirror) == sha256_file(p)
            all_match = all_match and same
            checks.append({
                "legacy_path": str(p.relative_to(root)).replace("\\", "/"),
                "public_path": str(mirror.relative_to(root)).replace("\\", "/"),
                "sha256": sha256_file(p),
                "mirror_exists": mirror.exists(),
                "match": bool(same),
            })
    return {"all_match": bool(all_match), "checks": checks}


def scan_sensitive(root: Path) -> dict:
    matches = []
    scanned = 0
    for p in iter_repo_files(root):
        if p.suffix.lower() not in TEXT_SUFFIXES and p.name != ".gitignore":
            continue
        # Binary raw observations are not text-scanned.
        if p.name.endswith((".rf", ".fits", ".fil", ".sigmf-data")):
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        if rel in ("scripts/build_repo_manifest.py", "reports/repo_manifest.json"):
            # The scanner's own regex literals and prior scan report would self-match.
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        scanned += 1
        for name, pat in SCAN_PATTERNS.items():
            for m in pat.finditer(text):
                # Do not copy the actual matched secret value into the report.
                line = text.count("\n", 0, m.start()) + 1
                matches.append({"file": rel, "line": line, "pattern": name})
    return {
        "scanned_text_files": scanned,
        "patterns_checked": sorted(SCAN_PATTERNS),
        "matches": matches,
        "passed": len(matches) == 0,
        "note": ("Negative test assertions containing literal field names are not matched; "
                 "the scan targets actual secret-like assignments/literals and raw payload fields."),
    }


def run_unittests(root: Path) -> dict:
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=900)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"Ran (\d+) tests?", out)
    ran = int(m.group(1)) if m else None
    mf = re.search(r"failures=(\d+)", out)
    me = re.search(r"errors=(\d+)", out)
    ok = bool(proc.returncode == 0 and re.search(r"(?m)^OK\b", out))
    return {
        "command": "python -m unittest discover -s tests -t . -v",
        "returncode": proc.returncode,
        "ran": ran,
        "failures": int(mf.group(1)) if mf else 0,
        "errors": int(me.group(1)) if me else 0,
        "ok": ok,
        "tail": "\n".join(out.strip().splitlines()[-8:]) if not ok else None,
    }


def load_json(path: Path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def build_tree(root: Path) -> str:
    lines = [root.name + "/"]

    def walk(d: Path, prefix: str):
        entries = []
        for p in sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            if p.name in SKIP_DIRS or p.suffix in SKIP_SUFFIXES or p.name.endswith(".tar.gz"):
                continue
            if p.name == "repo_manifest.json" and p.parent.name == "reports":
                continue
            entries.append(p)
        for i, p in enumerate(entries):
            last = i == len(entries) - 1
            branch = "└─ " if last else "├─ "
            lines.append(prefix + branch + p.name + ("/" if p.is_dir() else ""))
            if p.is_dir():
                walk(p, prefix + ("   " if last else "│  "))

    walk(root, "")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build reports/repo_manifest.json")
    ap.add_argument("--out", default=str(REPORTS_DIR / "repo_manifest.json"))
    ap.add_argument("--skip-tests", action="store_true")
    args = ap.parse_args(argv)

    root = REPO_ROOT
    out_path = Path(args.out)

    protected = check_protected(root)
    mirrors = check_public_mirrors(root)
    sensitive = scan_sensitive(root)
    tests = {"status": "skipped_by_flag"} if args.skip_tests else run_unittests(root)

    files = {}
    total_bytes = 0
    for p in iter_repo_files(root):
        rel = str(p.relative_to(root)).replace("\\", "/")
        if rel == "reports/repo_manifest.json":
            continue
        files[rel] = {"sha256": sha256_file(p), "size_bytes": p.stat().st_size}
        total_bytes += p.stat().st_size

    validation = load_json(REPORTS_DIR / "decimal_validation.json") or {}
    obs = load_json(REPORTS_DIR / "anniversary_observed.json") or {}
    phase = load_json(REPORTS_DIR / "anniversary_phase_extrapolated.json") or {}

    manifest = {
        "project": "光年一瞬 / Lightyear Moment",
        "repository": "lightyear-moment",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "domain_labels": {
            "whiten": WHITEN_DOMAIN_LABEL,
            "csprng_expand": CSPRNG_INFO_LABEL,
            "merge_hash_mix": MERGE_HASH_MIX_LABEL,
            "note": DOMAIN_LABEL_NOTE,
        },
        "protected_artifacts": protected,
        "public_mirror_checks": mirrors,
        "sensitive_scan": sensitive,
        "unittest_results": tests,
        "decimal_validation_key_results": validation.get("key_results"),
        "two_sample_comparison": {
            k: (validation.get("two_sample_comparison") or {}).get(k)
            for k in ("indistinguishable_at_alpha_0.05", "conclusion")
        } if validation else None,
        "anniversary_test_summary": {
            "observed_mode": {
                "anchor_mode": obs.get("anchor_mode"),
                "observed_waveform_at_anchor": obs.get("observed_waveform_at_anchor"),
                "selected_pulsar": (obs.get("selected_pulsar") or {}).get("name"),
                "digits": (obs.get("generation") or {}).get("digits"),
                "source_file_sha256": obs.get("source_file_sha256"),
            } if obs else None,
            "phase_extrapolated_mode": {
                "anchor_mode": phase.get("anchor_mode"),
                "observed_waveform_at_anchor": phase.get("observed_waveform_at_anchor"),
                "selected_pulsar": (phase.get("selected_pulsar") or {}).get("name"),
                "digits": (phase.get("generation") or {}).get("digits"),
                "source_file_sha256": phase.get("source_file_sha256"),
                "strict_disclaimer_cn": (phase.get("phase_extrapolation") or {}).get("strict_disclaimer_cn"),
            } if phase else None,
        },
        "repository_files_sha256": files,
        "repository_file_count_excluding_manifest": len(files),
        "repository_total_bytes_excluding_manifest": total_bytes,
        "excluded_from_file_manifest": [
            ".git/", "__pycache__/", "*.pyc", "*.tar.gz", "reports/repo_manifest.json"
        ],
        "directory_tree_text": build_tree(root),
        "honesty_boundaries": [
            "First-hand raw PSRFITS observations only; no timing residuals, synthetic data, or ordinary random files masquerading as pulsar observations.",
            ".fil and SigMF adapters are fixture-only verified; no real .fil/SigMF observation is present.",
            "phase_extrapolated is explicit opt-in and never presented as observed_window or real-time waveform at the anchor instant.",
            "Statistical non-rejection is not a cryptographic proof; leftover-hash-lemma/min-entropy analysis is not formalized.",
            "Private salt, internal seed, and raw observation payload content are never written to outputs, reports, or terminal output.",
            "33 sealed stage 0-3 artifacts remain at original paths with unchanged SHA-256; new v1 domain labels do not retroactively alter sealed outputs.",
        ],
    }

    if not protected["all_unchanged"]:
        print("ERROR: protected artifacts changed", file=sys.stderr)
    if not mirrors["all_match"]:
        print("ERROR: public mirror mismatch", file=sys.stderr)
    if not sensitive["passed"]:
        print("ERROR: sensitive scan matches found", file=sys.stderr)
    if not args.skip_tests and not tests.get("ok"):
        print("ERROR: unittest failed:\n" + str(tests.get("tail")), file=sys.stderr)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print("repo_manifest written:", out_path)
    print("protected_artifacts.all_unchanged =", protected["all_unchanged"], f"({protected['count']} artifacts)")
    print("public_mirror_checks.all_match =", mirrors["all_match"])
    print("sensitive_scan.passed =", sensitive["passed"])
    if not args.skip_tests:
        print("unittest:", tests.get("ran"), "tests", "OK" if tests.get("ok") else "FAILED")
    print("manifest files:", len(files), "total bytes:", total_bytes)
    if not protected["all_unchanged"] or not mirrors["all_match"] or not sensitive["passed"]:
        return 2
    if not args.skip_tests and not tests.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())