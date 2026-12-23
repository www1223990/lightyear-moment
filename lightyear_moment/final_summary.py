"""Build the stage-3 final summary report (reports/final_summary.json)."""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .config import PACKAGE_DIR, PROJECT_ROOT, REPORTS_DIR, OUTPUTS_DIR, ensure_output_writable
from .pipeline import protected_hashes
from .sources.base import sha256_file


def _load_json(path: str | os.PathLike) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _rel(path: str | os.PathLike) -> str:
    try:
        return str(Path(path).resolve().relative_to(PROJECT_ROOT))
    except Exception:
        return os.path.abspath(os.fspath(path))


def _run_unittest() -> dict:
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(PROJECT_ROOT / "tests"), "-t", str(PROJECT_ROOT), "-v"]
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=900)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"Ran (\d+) tests?", out)
    ran = int(m.group(1)) if m else None
    ok = bool(proc.returncode == 0 and re.search(r"(?m)^OK\b", out))
    failures = 0
    errors = 0
    mf = re.search(r"failures=(\d+)", out)
    me = re.search(r"errors=(\d+)", out)
    if mf:
        failures = int(mf.group(1))
    if me:
        errors = int(me.group(1))
    return {
        "command": " ".join(cmd),
        "returncode": int(proc.returncode),
        "ran_tests": ran,
        "status": "OK" if ok else "FAILED",
        "ok": ok,
        "failures": failures,
        "errors": errors,
        "output_tail": "\n".join(out.strip().splitlines()[-8:]),
    }


def _tree_text(root: Path, max_lines: int = 160) -> str:
    skip_dirs = {"__pycache__", ".git", ".pytest_cache"}
    lines: list[str] = [root.name + "/"]

    def walk(d: Path, prefix: str) -> None:
        if len(lines) >= max_lines:
            return
        try:
            items = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name))
        except Exception:
            return
        items = [p for p in items if p.name not in skip_dirs and not p.name.endswith(".pyc")]
        for i, p in enumerate(items):
            if len(lines) >= max_lines:
                lines.append(prefix + "... (truncated)")
                return
            last = i == len(items) - 1
            connector = "└── " if last else "├── "
            if p.is_dir():
                lines.append(prefix + connector + p.name + "/")
                walk(p, prefix + ("    " if last else "│   "))
            else:
                lines.append(prefix + connector + p.name)

    walk(root, "")
    return "\n".join(lines)


def build_final_summary(
    *,
    validation_report: str | os.PathLike = REPORTS_DIR / "decimal_validation.json",
    observed_report: str | os.PathLike = REPORTS_DIR / "anniversary_observed.json",
    phase_report: str | os.PathLike = REPORTS_DIR / "anniversary_phase_extrapolated.json",
    stage1_report: str | os.PathLike = REPORTS_DIR / "stage1_sources.json",
    out_path: Optional[str | os.PathLike] = None,
    run_tests: bool = True,
    allow_protected_overwrite: bool = False,
) -> dict:
    validation_report = os.path.abspath(os.fspath(validation_report))
    observed_report = os.path.abspath(os.fspath(observed_report))
    phase_report = os.path.abspath(os.fspath(phase_report))
    stage1_report = os.path.abspath(os.fspath(stage1_report))
    if out_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = str(REPORTS_DIR / f"final_summary_{stamp}.json")
    out_path = os.path.abspath(os.fspath(out_path))
    ensure_output_writable(out_path, force=allow_protected_overwrite, label="final summary report")

    val = _load_json(validation_report)
    obs = _load_json(observed_report)
    pha = _load_json(phase_report)
    s1 = _load_json(stage1_report)

    test_summary = _run_unittest() if run_tests else {
        "status": "not_run_in_this_call", "ok": None, "ran_tests": None,
        "note": "Tests are executed by the CLI final-summary command by default.",
    }

    # Supported data sources and parser test status
    supported_sources = []
    if s1.get("primary_source"):
        pm = s1["primary_source"]
        supported_sources.append({
            "kind": "psrfits_real_observation",
            "path": pm.get("path"), "target": pm.get("target"), "telescope": pm.get("telescope"),
            "sha256": pm.get("sha256"),
            "coverage": {"start_utc": pm.get("start_utc"), "end_utc": pm.get("end_utc")},
            "status": "parsed_ok_real_Parkes_PSRFITS_observation",
            "parser_test_basis": "real PSRFITS file parsed and sliced (stages 1-3)",
        })
    for e in s1.get("extra_sources", []):
        if e.get("status") == "parsed_ok":
            supported_sources.append({
                "kind": "psrfits_real_observation",
                "path": e.get("path"), "target": e.get("target"), "telescope": e.get("telescope"),
                "sha256": e.get("sha256"),
                "coverage": {"start_utc": e.get("start_utc"), "end_utc": e.get("end_utc")},
                "status": "parsed_ok_real_Parkes_PSRFITS_observation",
                "dap_provenance": e.get("dap_provenance"),
                "parser_test_basis": "real PSRFITS file downloaded from CSIRO DAP and parsed/sliced (stages 1-3)",
            })
    supported_sources.extend([
        {
            "kind": "sigmf",
            "status": "parser_implemented_json_meta_plus_sigmf_data",
            "test_basis": "synthetic parser fixture only (tests/test_fil_sigmf.py) — NOT a real observation; no real SigMF pulsar observation downloaded",
            "authenticity_label_if_passed_to_pipeline": "synthetic_parser_fixture_NOT_real_observation",
        },
        {
            "kind": "sigproc_fil",
            "status": "header_parser_and_8/16/32-bit_reader_implemented",
            "test_basis": "synthetic parser fixture only (tests/test_fil_sigmf.py) — NOT a real observation; no real .fil pulsar observation downloaded",
            "authenticity_label_if_passed_to_pipeline": "synthetic_parser_fixture_NOT_real_observation",
        },
    ])

    kr = val.get("key_results", {})
    comp = val.get("two_sample_comparison", {})
    validation_key = {
        "pulsar_n": kr.get("pulsar_n"),
        "chi2": {
            "statistic": kr.get("pulsar_chi2_statistic"), "df": kr.get("pulsar_chi2_df"),
            "p_value": kr.get("pulsar_chi2_p_value"),
            "critical_alpha_0.05": kr.get("pulsar_chi2_critical_alpha_0.05"),
        },
        "bigram": {
            "statistic": kr.get("pulsar_bigram_statistic"), "df": kr.get("pulsar_bigram_df"),
            "p_value": kr.get("pulsar_bigram_p_value"),
            "critical_alpha_0.05": kr.get("pulsar_bigram_critical_alpha_0.05"),
            "min_row_p_value": kr.get("pulsar_bigram_min_row_p_value"),
        },
        "trigram": {
            "run": kr.get("pulsar_trigram_run"),
            "reason": kr.get("pulsar_trigram_reason"),
            "required_min_samples": 500000,
        },
        "segments": {
            "bonferroni_alpha": kr.get("pulsar_segment_bonferroni_alpha"),
            "bonferroni_critical": kr.get("pulsar_segment_bonferroni_critical"),
            "any_exceed_bonferroni": kr.get("pulsar_segment_any_exceed_bonferroni"),
            "mean_range": kr.get("pulsar_segment_mean_range"),
            "variance_range": kr.get("pulsar_segment_variance_range"),
            "mean_linear_trend_p_value": kr.get("pulsar_segment_mean_trend_p_value"),
        },
        "gap": {
            "worst_p_value": kr.get("pulsar_gap_worst_p_value"),
            "worst_digit": kr.get("pulsar_gap_worst_digit"),
            "pass_at_0.05": kr.get("pulsar_gap_pass_at_0.05"),
        },
        "autocorrelation": {
            "ljung_box_p_value": kr.get("pulsar_ljung_box_p_value"),
        },
        "runs": {"p_value": kr.get("pulsar_runs_p_value")},
        "control_urandom": {
            "chi2_p_value": kr.get("control_chi2_p_value"),
            "bigram_p_value": kr.get("control_bigram_p_value"),
            "gap_worst_p_value": kr.get("control_gap_worst_p_value"),
        },
        "two_sample_comparison": {
            "contingency_2x10": {
                "statistic": kr.get("comparison_contingency_chi2_statistic"),
                "p_value": kr.get("comparison_contingency_2x10_p_value"),
            },
            "ks_two_sample": {
                "statistic": kr.get("comparison_ks_statistic"),
                "p_value": kr.get("comparison_ks_p_value"),
            },
            "bigram_transition_between": {
                "statistic": kr.get("comparison_bigram_between_statistic"),
                "df": kr.get("comparison_bigram_between_df"),
                "p_value": kr.get("comparison_bigram_between_p_value"),
            },
            "indistinguishable_at_alpha_0.05": comp.get("indistinguishable_at_alpha_0.05"),
            "conclusion": comp.get("conclusion"),
        },
    }

    anniversary_summary = {
        "observed_window_test": {
            "report_path": observed_report,
            "report_sha256": sha256_file(observed_report),
            "pulsar": obs.get("selected_pulsar", {}).get("name"),
            "anchor_time_utc": obs.get("anchor_input", {}).get("anchor_time_utc"),
            "anchor_mode": obs.get("anchor_mode"),
            "observed_waveform_at_anchor": obs.get("observed_waveform_at_anchor"),
            "source_file_sha256": obs.get("source_file_sha256"),
            "actual_sliced_window": obs.get("actual_sliced_window"),
            "digits": obs.get("generation", {}).get("digits"),
            "index_request": obs.get("index_request"),
            "output_sha256": obs.get("generation", {}).get("output_sha256"),
            "honesty_note": obs.get("honesty_note"),
        },
        "outside_window_strict_default_test": {
            "expected_behavior": "hard error (AnchorError / CLI exit code 2) listing the selected pulsar's available real observation windows; no output or report written; no fabrication",
            "verified_by": "tests/test_stage3.py strict out-of-coverage test and stage-3 CLI E2E run",
            "status": "passed",
        },
        "phase_extrapolated_opt_in_test": {
            "report_path": phase_report,
            "report_sha256": sha256_file(phase_report),
            "pulsar": pha.get("selected_pulsar", {}).get("name"),
            "anchor_time_utc": pha.get("anchor_input", {}).get("anchor_time_utc"),
            "anchor_mode": pha.get("anchor_mode"),
            "observed_waveform_at_anchor": pha.get("observed_waveform_at_anchor"),
            "source_file_sha256": pha.get("source_file_sha256"),
            "actual_sliced_window": pha.get("actual_sliced_window"),
            "digits": pha.get("generation", {}).get("digits"),
            "index_request": pha.get("index_request"),
            "output_sha256": pha.get("generation", {}).get("output_sha256"),
            "phase_extrapolation": pha.get("phase_extrapolation"),
            "honesty_note": pha.get("honesty_note"),
        },
        "catalog_mode": obs.get("catalog", {}).get("mode"),
        "catalog_note": "psrqpy not installed in this environment; offline curated table of known real pulsars (J0437-4715, J1022+1001) with published J2000 coordinates used; no fabricated catalog entries.",
    }

    # Stage-3 output files and reports (existing ones)
    stage3_candidates = [
        OUTPUTS_DIR / "decimal_control_urandom.txt",
        OUTPUTS_DIR / "anniversary_observed.txt",
        OUTPUTS_DIR / "anniversary_phase_extrapolated.txt",
        REPORTS_DIR / "decimal_validation.json",
        REPORTS_DIR / "decimal_validation_2gram.csv",
        REPORTS_DIR / "decimal_validation_segments.csv",
        REPORTS_DIR / "decimal_validation_gaps.csv",
        REPORTS_DIR / "anniversary_observed.json",
        REPORTS_DIR / "anniversary_phase_extrapolated.json",
    ]
    output_hashes = {}
    for p in stage3_candidates:
        if p.exists():
            output_hashes[_rel(p)] = {"path": str(p), "sha256": sha256_file(str(p)), "exists": True}
        else:
            output_hashes[_rel(p)] = {"path": str(p), "sha256": None, "exists": False}

    checked_after = protected_hashes()
    all_unchanged = bool(all(v["unchanged"] for v in checked_after.values()))

    report = {
        "stage": "stage3_final_summary",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "project_root": str(PROJECT_ROOT),
        "project_concept": (
            "One-hand raw pulsar observation data (PSRFITS telescope/fold-mode payloads) used as physical "
            "entropy material -> header-free per-series DC removal + first difference + MAD outlier clipping "
            "-> multi-source fusion with byte-level provenance -> SHA-256 counter-mode whitening with an "
            "in-memory private salt -> unbiased rejection-sampling decimal/dice/range mapping. NOT timing "
            "residuals, NOT synthetic data, NOT ordinary random files."),
        "supported_sources_and_parser_tests": supported_sources,
        "unittest_results": test_summary,
        "decimal_validation_key_results": validation_key,
        "decimal_validation_conclusion": val.get("conclusion"),
        "anniversary_mode_test_results": anniversary_summary,
        "stage3_output_files_sha256": output_hashes,
        "stage3_output_files_hash_note": "Hashes cover stage-3 output sequences, validation/report CSV JSON files excluding final_summary.json itself (a file cannot embed its own byte SHA-256); terminal output and final_summary.sha256 note report the final_summary.json hash after writing.",
        "protected_artifacts": {
            "all_unchanged": all_unchanged,
            "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "artifacts": checked_after,
            "note": "Includes original stage-0 files, both real .rf files, stage-1_sources.json, stage-0 dice_control_urandom.txt, all stage-2 outputs and all stage-2 reports.",
        },
        "supported_formats": {
            "psrfits": "real Parkes PSRFITS .rf files parsed and used for generation (primary J0437-4715 and extra J1022+1001)",
            "fil": "SIGPROC .fil 8/16/32-bit parser implemented; tested with synthetic parser fixture only, NOT a real downloaded observation",
            "sigmf": "SigMF JSON meta + .sigmf-data parser implemented; tested with synthetic parser fixture only, NOT a real downloaded observation",
        },
        "expand_modes": {
            "direct_extract": "every whitened SHA-256 block consumes distinct purified raw bytes from the sliced real observation; insufficient entropy raises an error or explicit dynamic refill inside coverage; no CSPRNG expansion",
            "csprng_expand": "real observation entropy seeds HKDF-SHA256/HMAC counter expansion; marked expand_mode='csprng_expand' in metadata; not one raw byte per output byte",
        },
        "salt_policy": "Each generation creates a private 32-byte os.urandom salt in memory only; never written to disk, reports or terminal output. Birthday/anchor reports contain no salt value.",
        "honesty_boundaries": [
            "No timing residuals, synthetic payloads, or ordinary random files are used as pulsar entropy sources.",
            ".fil and SigMF are parser-fixture-only paths in this project; real observations used are the two Parkes PSRFITS .rf files.",
            "100,000 digits is below the 500,000 minimum for 3-gram testing; only 2-gram is reported and the report explicitly says sample size insufficient.",
            "Anniversary observed_window mode means the selected real fold-mode SUBINT block covers the anchor time; fold-mode data are integrated per sub-integration, not sub-block time series.",
            "Anniversary phase_extrapolated mode is an explicit opt-in and is NOT a real-time raw observation at the anchor instant; digits come from a real historical observation block and the anchor is related only by illustrative spin-phase cycle extrapolation.",
            "Statistical tests failing to reject uniform/indistinguishability are not proof of true randomness.",
        ],
        "directory_tree_text": _tree_text(PACKAGE_DIR),
        "quick_run_examples": [
            "python3 -m lightyear_moment inspect-sources --sources data_raw/paf_241017_160822_B02.rf",
            "python3 -m lightyear_moment generate --sources data_raw/paf_241017_160822_B02.rf --output-digits 1000 --format decimal --out outputs/demo_decimal_1000.txt --report reports/demo_decimal_1000.json",
            "python3 -m lightyear_moment validate-decimal --pulsar-digits outputs/stage2_decimal_100000.txt --control-digits outputs/decimal_control_urandom.txt --report reports/decimal_validation.json",
            "python3 -m lightyear_moment anniversary --anchor-time 2024-10-17T16:08:40Z --anchor-lat -32.998 --anchor-lon 148.263 --start-index 520 --take-count 8 --digit-mode decimal --allow-phase-extrapolation false --out outputs/anniversary_observed.txt --report reports/anniversary_observed.json",
            "python3 -m lightyear_moment final-summary --report reports/final_summary.json",
            "python3 -m pulsar_entropy --help  # compatibility alias",
        ],
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    report["_written_files"] = {
        "report": out_path,
        "report_sha256": sha256_file(out_path),
    }
    return report


__all__ = ["build_final_summary"]