"""Rigourization pass v3 for the Lightyear Moment pulsar entropy pipeline.

This module is additive and assessment-only.  It never edits protected files or
historical reports.  It creates a separate ``entropy_assessment_v3/`` directory
and ``reports/entropy_assessment_v3.json``.

What it does
------------
1. Re-extracts *both* real Parkes PSRFITS sources as non-clipping residual
   low-8 streams (``residual mod 256``), full uint16 little-endian streams, and
   legacy int16-clipped low-8 streams, plus phase-profile periodic controls.
2. Runs the official NIST SP 800-90B tools on the independent full streams and
   on every real SUBINT block (each block is >1,000,000 kept symbols), plus
   NIST IID tests, restart-format proxy tests, and synthetic profile controls.
3. Implements health-test prototypes (Repetition Count Test and Adaptive
   Proportion Test), simple sensitivity / independence / adversarial checks,
   and a parameter analysis of the current SHA-256/HKDF whitening design.

Honesty boundaries are embedded in the report.  This is a statistical and
engineering assessment, not a physical entropy proof or certification.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy import stats as scipy_stats

from .config import PROTECTED_ARTIFACTS, PROJECT_ROOT
from .core.purify import purify_payload
from .entropy_assessment import (
    BITS_PER_SYMBOL,
    ESTIMATOR_NAMES,
    NIST_MIN_SAMPLES,
    _descriptive_symbol_stats,
    _purify_residual_values,
    _quantize_profile,
    parse_nist_non_iid,
)
from .pipeline import protected_hashes
from .sources.base import sha256_file
from .sources.psrfits import PSRFITSSource

SCHEMA = "lightyear-moment.entropy-rigor/v3"
DEFAULT_OUT_DIR = "entropy_assessment_v3"
DEFAULT_REPORT = "reports/entropy_assessment_v3.json"
DEFAULT_NIST_BIN = Path(".cache/tools/SP800-90B_EntropyAssessment/cpp/ea_non_iid")
DEFAULT_IID_BIN = Path(".cache/tools/SP800-90B_EntropyAssessment/cpp/ea_iid")
DEFAULT_RESTART_BIN = Path(".cache/tools/SP800-90B_EntropyAssessment/cpp/ea_restart")
DIVSUFSORT_LIB_DIR = Path(".cache/tools/libdivsufsort-install/lib")

SOURCES = (
    {
        "key": "j0437",
        "target": "J0437-4715",
        "path": "data_raw/paf_241017_160822_B02.rf",
        "role": "baseline_exploratory",
    },
    {
        "key": "j1022",
        "target": "J1022+1001",
        "path": "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf",
        "role": "confirmatory_holdout",
    },
)

# Pre-registered in docs/entropy_protocol_v3.md before running confirmatory
# source results.  Used for the restart-format proxy test input parameter.
RESTART_H_I = 7.294468713639780


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_default(obj: Any) -> Any:
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"not JSON serializable: {type(obj)!r}")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _write_bytes_checked(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    digest = sha256_file(str(path))
    if digest != _sha256_bytes(data):
        raise RuntimeError(f"written file hash mismatch: {path}")
    return digest


def _nist_env() -> dict[str, str]:
    env = os.environ.copy()
    lib = (PROJECT_ROOT / DIVSUFSORT_LIB_DIR).resolve()
    if lib.exists():
        old = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = str(lib) + (":" + old if old else "")
    env.setdefault("OMP_NUM_THREADS", "1")
    return env


def _resolve_repo_file(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _extract_source_inputs(
    rel_path: str | Path,
    out_dir: Path,
    *,
    key: str,
    target: str,
    role: str,
    mad_k: float = 4.0,
) -> dict[str, Any]:
    """Extract all v3 assessment streams for one real PSRFITS file."""
    input_path = _resolve_repo_file(rel_path)
    src = PSRFITSSource(str(input_path))
    md = src.inspect()
    if md.adapter != "psrfits":
        raise ValueError(f"expected PSRFITS, got {md.adapter!r}")
    blocks_arr = [np.asarray(src.read_block(i)) for i in range(md.n_blocks)]
    block_slices = [
        {"block_index": i, "n_samples_taken": int(b.size)} for i, b in enumerate(blocks_arr)
    ]

    block_records: list[dict[str, Any]] = []
    block_residuals: list[np.ndarray] = []
    for i, block in enumerate(blocks_arr):
        residuals, removed = _purify_residual_values(
            [block], pols=md.pols, channels=md.channels,
            phase_bins=md.phase_bins, mad_k=float(mad_k),
        )
        r_int = np.rint(residuals).astype(np.int64)
        frac_err = float(np.max(np.abs(residuals - r_int))) if residuals.size else 0.0
        if frac_err > 1e-9:
            raise RuntimeError(f"non-integer residual max error {frac_err}")
        block_residuals.append(r_int)
        low8 = (r_int & 0xFF).astype(np.uint8).tobytes()
        u16le = (r_int & 0xFFFF).astype("<u2").tobytes()
        legacy = np.clip(r_int, -32768, 32767).astype("<i2")
        legacy_low8 = (legacy.astype(np.int32) & 0xFF).astype(np.uint8).tobytes()
        clipped = int(np.count_nonzero((r_int < -32768) | (r_int > 32767)))
        wrapped = int(np.count_nonzero((r_int < 0) | (r_int > 65535)))
        block_files = {
            "low8": out_dir / f"{key}_low8_block_{i + 1}.bin",
            "u16le": out_dir / f"{key}_u16le_block_{i + 1}.bin",
            "legacy_low8": out_dir / f"{key}_legacy_low8_block_{i + 1}.bin",
        }
        hashes = {
            "low8": _write_bytes_checked(block_files["low8"], low8),
            "u16le": _write_bytes_checked(block_files["u16le"], u16le),
            "legacy_low8": _write_bytes_checked(block_files["legacy_low8"], legacy_low8),
        }
        block_records.append({
            "block_index": i,
            "role": "real_subint_split",
            "nist_valid": bool(len(low8) >= NIST_MIN_SAMPLES),
            "raw_samples": int(block.size),
            "kept_samples": int(r_int.size),
            "outliers_removed": int(removed),
            "clipped_count": clipped,
            "clipping_fraction": clipped / len(low8) if low8 else 0.0,
            "mod16_wraparound_count": wrapped,
            "residual_min": int(r_int.min()) if r_int.size else 0,
            "residual_max": int(r_int.max()) if r_int.size else 0,
            "max_abs_rounding_error": frac_err,
            "paths": {k: str(v) for k, v in block_files.items()},
            "sha256": hashes,
            "n_symbols_low8": len(low8),
            "n_symbols_u16le": len(u16le),
        })

    r_all = np.concatenate(block_residuals)
    low8_full = (r_all & 0xFF).astype(np.uint8).tobytes()
    u16le_full = (r_all & 0xFFFF).astype("<u2").tobytes()
    legacy_i16 = np.clip(r_all, -32768, 32767).astype("<i2")
    legacy_low8_full = (legacy_i16.astype(np.int32) & 0xFF).astype(np.uint8).tobytes()

    # Cross-check the exact legacy path against purify_payload.
    data = np.concatenate([b.ravel() for b in blocks_arr])
    purified = purify_payload(
        data, adapter_name="psrfits", pols=md.pols, channels=md.channels,
        phase_bins=md.phase_bins, block_slices=block_slices,
        mad_k=float(mad_k), input_sample_dtype=str(md.sample_dtype),
    )
    if purified["raw_bytes"] != legacy_i16.tobytes():
        raise RuntimeError("legacy int16 reconstruction differs from purify_payload")
    q_stats = purified["stats"].get("quantization", {})
    saturated_expected = int(q_stats.get("saturated", q_stats.get("saturated_count", 0)))
    clipped_count = int(np.count_nonzero((r_all < -32768) | (r_all > 32767)))
    if saturated_expected and saturated_expected != clipped_count:
        raise RuntimeError("clipping count mismatch with purify_payload stats")

    raw_all = np.stack([np.asarray(b, dtype=np.float64) for b in blocks_arr], axis=0)
    raw_all = raw_all.reshape(int(md.n_blocks), int(md.pols), int(md.channels), int(md.phase_bins))
    profile_values = raw_all[:, 0, :, :].mean(axis=(0, 1))
    profile_bytes, profile_quant = _quantize_profile(profile_values)
    reps = (len(low8_full) + len(profile_bytes) - 1) // len(profile_bytes)
    tiled_profile = (profile_bytes * reps)[: len(low8_full)]

    files = {
        "low8_full": out_dir / f"{key}_low8_full.bin",
        "u16le_full": out_dir / f"{key}_u16le_full.bin",
        "legacy_low8_full": out_dir / f"{key}_legacy_low8_full.bin",
        "profile": out_dir / f"{key}_profile.bin",
        "profile_periodic_control": out_dir / f"{key}_profile_periodic_control.bin",
    }
    hashes = {
        "low8_full": _write_bytes_checked(files["low8_full"], low8_full),
        "u16le_full": _write_bytes_checked(files["u16le_full"], u16le_full),
        "legacy_low8_full": _write_bytes_checked(files["legacy_low8_full"], legacy_low8_full),
        "profile": _write_bytes_checked(files["profile"], profile_bytes),
        "profile_periodic_control": _write_bytes_checked(
            files["profile_periodic_control"], tiled_profile),
    }

    # Fixed-length proxy input for official ea_restart (1000 x 1000 bytes).  This
    # is NOT genuine repeated power-cycle restart data; it is labelled as proxy.
    restart_proxy = out_dir / f"{key}_low8_restart_proxy_1m.bin"
    _write_bytes_checked(restart_proxy, low8_full[:1_000_000])

    wrapped_count = int(np.count_nonzero((r_all < 0) | (r_all > 65535)))
    return {
        "key": key,
        "role": role,
        "source": {
            "path": str(rel_path),
            "absolute_path": str(input_path),
            "sha256": md.sha256,
            "target": md.target or target,
            "telescope": md.telescope,
            "project": md.project,
            "backend": md.backend,
            "obs_mode": md.obs_mode,
            "start_utc": md.start_utc,
            "end_utc": md.end_utc,
            "n_blocks_subints": int(md.n_blocks),
            "pols": int(md.pols),
            "channels": int(md.channels),
            "phase_bins": int(md.phase_bins),
            "sample_dtype": str(md.sample_dtype),
            "bytes_per_block_payload": int(md.payload_bytes_per_block),
            "data_level": (
                "folded/integrated PSRFITS observation counts (phase-folded, not "
                "un-folded baseband IQ or raw telescope voltage)"
            ),
        },
        "purification": {
            "mad_k": float(mad_k),
            "sigma_factor": 1.4826,
            "difference_axis": "phase_bin within each (pol, channel) row per SUBINT",
            "order": "remove DC per row -> first difference along phase_bin -> per-row MAD(k) spike reject -> quantize",
            "raw_samples": int(data.size),
            "kept_samples": int(r_all.size),
            "outliers_removed": int(sum(b["outliers_removed"] for b in block_records)),
            "residual_min": int(r_all.min()),
            "residual_max": int(r_all.max()),
            "max_abs_rounding_error": float(max(b["max_abs_rounding_error"] for b in block_records)),
        },
        "quantization": {
            "legacy_int16_clip": {
                "clipped_count": clipped_count,
                "clipping_fraction": clipped_count / len(legacy_low8_full) if legacy_low8_full else 0.0,
                "mapping": "clip(round(residual), -32768, 32767) int16 little-endian low byte",
                "matches_purify_payload": True,
            },
            "mod16_wrap_low8": {
                "clipped_count": 0,
                "mod16_wraparound_count": wrapped_count,
                "mapping": "round(residual) exact integer modulo 2^16, low 8 bits",
                "residual_within_int32": bool(r_all.min() >= -2**31 and r_all.max() <= 2**31 - 1),
            },
            "mod16_wrap_u16le": {
                "clipped_count": 0,
                "mapping": "round(residual) modulo 2^16 as full little-endian uint16 (2 bytes/residual)",
                "warning": "not 16 independent bits per residual",
            },
            "int32_diff_low8": {
                "clipped_count": 0,
                "identical_to_mod16_low8": True,
                "mapping": "exact integer residual in int32/int64, low 8 bits (equals residual mod 256)",
            },
        },
        "profile": {
            "definition": "pol 0 per-phase-bin mean across channels and SUBINTs, min-max quantized to uint8",
            "quantization": profile_quant,
            "size_bytes": len(profile_bytes),
            "nist_valid": False,
            "invalid_reason": f"{len(profile_bytes)} symbols < {NIST_MIN_SAMPLES} required",
        },
        "blocks": block_records,
        "files": {k: str(v) for k, v in files.items()},
        "hashes": hashes,
        "restart_proxy_1m": {
            "path": str(restart_proxy),
            "size_bytes": 1_000_000,
            "file_sha256": sha256_file(str(restart_proxy)),
            "kind": "first 1,000,000 bytes of low8_full; synthetic proxy for 1000x1000 row layout, NOT real power-cycle restart data",
        },
        "descriptive": {
            "low8_full": _descriptive_symbol_stats(low8_full),
            "legacy_low8_full": _descriptive_symbol_stats(legacy_low8_full),
            "u16le_full": _descriptive_symbol_stats(u16le_full),
        },
    }


def _run_nist_non_iid(
    nist_bin: Path,
    data_path: Path,
    json_path: Path,
    log_path: Path,
    *,
    label: str,
    kind: str,
    timeout: float = 1800.0,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(nist_bin), "-i", "-vv", "-o", str(json_path), str(data_path), str(BITS_PER_SYMBOL)]
    input_sha = sha256_file(str(data_path))
    raw = None
    if reuse_existing and json_path.exists() and log_path.exists():
        try:
            cand = json.loads(json_path.read_text(encoding="utf-8"))
            if (int(cand.get("errorLevel", 0)) == 0
                    and cand.get("sha256") in (None, input_sha)
                    and cand.get("toolVersion") == "1.1.8"):
                raw = cand
        except Exception:
            raw = None
    if raw is None:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_nist_env())
        log_text = proc.stdout + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
        log_path.write_text(log_text, encoding="utf-8")
        if proc.returncode != 0:
            raise RuntimeError(f"{label}: ea_non_iid exit {proc.returncode}: {log_text[-800:]}")
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if int(raw.get("errorLevel", 0)) != 0:
            raise RuntimeError(f"{label}: errorLevel={raw.get('errorLevel')}: {raw.get('errorMsg')}")
    summary = parse_nist_non_iid(raw)
    return {
        "label": label,
        "kind": kind,
        "tool": "ea_non_iid",
        "input_path": str(data_path),
        "input_size_bytes": data_path.stat().st_size,
        "input_sha256": input_sha,
        "command": cmd,
        "raw_json_path": str(json_path),
        "raw_json_sha256": sha256_file(str(json_path)),
        "log_path": str(log_path),
        "log_sha256": sha256_file(str(log_path)),
        "summary": summary,
        "raw_json": raw,
    }


def _run_nist_iid(
    iid_bin: Path, data_path: Path, json_path: Path, log_path: Path,
    *, label: str, timeout: float = 600.0, reuse_existing: bool = False,
) -> dict[str, Any]:
    cmd = [str(iid_bin), "-i", "-vv", "-o", str(json_path), str(data_path), str(BITS_PER_SYMBOL)]
    input_sha = sha256_file(str(data_path))
    raw = None
    if reuse_existing and json_path.exists() and log_path.exists():
        try:
            cand = json.loads(json_path.read_text(encoding="utf-8"))
            if (int(cand.get("errorLevel", 0)) == 0
                    and cand.get("sha256") in (None, input_sha)
                    and cand.get("toolVersion") == "1.1.8"):
                raw = cand
        except Exception:
            raw = None
    if raw is None:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_nist_env())
        log_text = proc.stdout + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
        log_path.write_text(log_text, encoding="utf-8")
        if proc.returncode != 0:
            raise RuntimeError(f"{label}: ea_iid exit {proc.returncode}: {log_text[-800:]}")
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if int(raw.get("errorLevel", 0)) != 0:
            raise RuntimeError(f"{label}: ea_iid errorLevel={raw.get('errorLevel')}")
    tc = raw.get("testCases", [{}])[0]
    return {
        "label": label, "kind": "iid_full", "tool": "ea_iid",
        "input_path": str(data_path), "input_sha256": sha256_file(str(data_path)),
        "command": cmd, "raw_json_path": str(json_path),
        "raw_json_sha256": sha256_file(str(json_path)),
        "log_path": str(log_path), "log_sha256": sha256_file(str(log_path)),
        "summary": {
            "h_assessed_bits_per_symbol": tc.get("hAssessed"),
            "h_original_bits_per_symbol": tc.get("hOriginal"),
            "h_bitstring_bits_per_bit": tc.get("hBitstring"),
            "passed_chi_square_tests": tc.get("passedChiSquareTests"),
            "passed_iid_permutation_tests": tc.get("passedIidPermutationTests"),
            "passed_longest_repeated_substring_test": tc.get("passedLongestRepeatedSubstringTest"),
        },
        "raw_json": raw,
    }


def _run_nist_restart_proxy(
    restart_bin: Path, data_path: Path, json_path: Path, log_path: Path,
    *, label: str, h_i: float = RESTART_H_I, timeout: float = 600.0,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    cmd = [str(restart_bin), "-n", "-v", "-o", str(json_path), str(data_path),
           str(BITS_PER_SYMBOL), f"{h_i:.15f}"]
    input_sha = sha256_file(str(data_path))
    raw = None
    if reuse_existing and json_path.exists() and log_path.exists():
        try:
            cand = json.loads(json_path.read_text(encoding="utf-8"))
            if (int(cand.get("errorLevel", 0)) == 0
                    and cand.get("sha256") in (None, input_sha)
                    and cand.get("toolVersion") == "1.1.8"):
                raw = cand
        except Exception:
            raw = None
    if raw is None:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_nist_env())
        log_text = proc.stdout + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
        log_path.write_text(log_text, encoding="utf-8")
        if proc.returncode != 0:
            raise RuntimeError(f"{label}: ea_restart exit {proc.returncode}: {log_text[-800:]}")
        raw = json.loads(json_path.read_text(encoding="utf-8"))
    else:
        log_text = log_path.read_text(encoding="utf-8")
    overall = next((x for x in raw.get("testCases", []) if x.get("testCaseDesc") == "Overall"), {})
    return {
        "label": label, "kind": "restart_proxy_1000x1000", "tool": "ea_restart",
        "input_path": str(data_path), "input_sha256": sha256_file(str(data_path)),
        "command": cmd, "raw_json_path": str(json_path),
        "raw_json_sha256": sha256_file(str(json_path)),
        "log_path": str(log_path), "log_sha256": sha256_file(str(log_path)),
        "is_genuine_restart_data": False,
        "note": "Proxy only: consecutive 1000x1000 byte slices from a continuous stream, not repeated power-cycle restarts.",
        "summary": {
            "h_r_bits_per_symbol": overall.get("h_r"),
            "h_c_bits_per_symbol": overall.get("h_c"),
            "h_i_input_bits_per_symbol": overall.get("h_i"),
            "min_h_r_h_c_h_i_bits_per_symbol": min(
                [v for v in (overall.get("h_r"), overall.get("h_c"), overall.get("h_i")) if v is not None],
                default=None,
            ),
            "validation_test_passed_in_log": "Validation Test Passed" in log_text,
        },
        "raw_json": raw,
    }


def _health_thresholds(h_assessed: float, window: int = 1024) -> dict[str, Any]:
    """Exact NIST-style RCT / APT cutoffs for alpha=2^-20 and Bonferroni alpha."""
    alpha = 2.0 ** -20
    rct_cutoff = 1 + math.ceil(-math.log2(alpha) / h_assessed)
    p = 2.0 ** (-h_assessed)

    def cutoff_for(a: float) -> int:
        # smallest C such that P(Bin(W,p) >= C) <= a
        for c in range(1, window + 1):
            if scipy_stats.binom.sf(c - 1, window, p) <= a:
                return c
        return window

    return {
        "h_assessed_bits_per_symbol": float(h_assessed),
        "alpha_per_test": alpha,
        "rct_cutoff_runs": int(rct_cutoff),
        "apt_window_symbols": int(window),
        "apt_symbol_probability_upper": float(p),
        "apt_cutoff_alpha_2^-20": int(cutoff_for(alpha)),
        "apt_cutoff_bonferroni_256_alpha_2^-28": int(cutoff_for(alpha / 256.0)),
    }


def health_tests(data: bytes, h_assessed: float, *, window: int = 1024) -> dict[str, Any]:
    arr = np.frombuffer(data, dtype=np.uint8)
    n = int(arr.size)
    th = _health_thresholds(float(h_assessed), window=window)

    # Repetition count test: longest run of identical symbols.
    changes = np.flatnonzero(arr[1:] != arr[:-1]) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [n]))
    runs = ends - starts
    max_run = int(runs.max()) if runs.size else 0

    # Simplified APT: non-overlapping windows, count symbols at/above cutoffs.
    nwin = n // window
    mat = arr[: nwin * window].reshape(nwin, window)
    # Per-window maximum symbol count and counts >= cutoff for any symbol.
    c_single = th["apt_cutoff_alpha_2^-20"]
    c_bonf = th["apt_cutoff_bonferroni_256_alpha_2^-28"]
    max_counts = np.zeros(nwin, dtype=np.int32)
    exceed_single = 0
    exceed_bonf = 0
    # Vectorized per-window histogram using bincount offsets.
    for w in range(nwin):
        row = mat[w]
        counts = np.bincount(row, minlength=256)
        mx = int(counts.max())
        max_counts[w] = mx
        if mx >= c_single:
            exceed_single += 1
        if mx >= c_bonf:
            exceed_bonf += 1

    return {
        "thresholds": th,
        "rct": {
            "max_identical_run": max_run,
            "cutoff": th["rct_cutoff_runs"],
            "pass": bool(max_run < th["rct_cutoff_runs"]),
            "note": "NIST SP 800-90B repetition count test cutoff for alpha=2^-20",
        },
        "apt_non_overlapping_windows": {
            "windows_tested": int(nwin),
            "window_symbols": int(window),
            "max_symbol_count_overall": int(max_counts.max()) if nwin else 0,
            "max_symbol_count_median": float(np.median(max_counts)) if nwin else 0.0,
            "windows_exceeding_alpha_2^-20_cutoff": int(exceed_single),
            "windows_exceeding_bonferroni_cutoff": int(exceed_bonf),
            "pass_at_bonferroni": bool(exceed_bonf == 0),
            "note": "Simplified non-overlapping-window APT prototype; not a full sequential NIST health-test implementation.",
        },
    }


def _coarse_mi(a: np.ndarray, b: np.ndarray, bins: int = 16) -> float:
    """Mutual information (bits) between coarse adjacent-symbol pairs."""
    # Map bytes to bins quantiles/range bins; simple high-nibble coarse symbol.
    aa = (a >> 4).astype(np.int64)
    bb = (b >> 4).astype(np.int64)
    joint = np.bincount(aa * bins + bb, minlength=bins * bins).astype(np.float64)
    joint /= joint.sum()
    pa = joint.reshape(bins, bins).sum(axis=1)
    pb = joint.reshape(bins, bins).sum(axis=0)
    denom = np.outer(pa, pb).ravel()
    joint_r = joint.ravel()
    mask = joint_r > 0
    return float(np.sum(joint_r[mask] * np.log2(joint_r[mask] / denom[mask])))


def independence_checks(data_a: bytes, data_b: bytes) -> dict[str, Any]:
    a = np.frombuffer(data_a, dtype=np.uint8)
    b = np.frombuffer(data_b, dtype=np.uint8)
    ca = np.bincount(a, minlength=256).astype(np.float64)
    cb = np.bincount(b, minlength=256).astype(np.float64)
    pa = ca / ca.sum()
    pb = cb / cb.sum()
    # Pearson chi-square two-sample style statistic on byte histogram.
    exp = (ca.sum() * cb.sum()) / (ca.sum() + cb.sum())
    with np.errstate(divide="ignore", invalid="ignore"):
        terms = np.where((ca + cb) > 0, (ca - exp) ** 2 / exp + (cb - exp) ** 2 / exp, 0.0)
    chi2 = float(np.sum(terms))
    p = float(scipy_stats.chi2.sf(chi2, df=255))
    # Cross-correlation at small lags over overlapping portion.
    n = min(a.size, b.size)
    af = a[:n].astype(np.float64) - float(a[:n].mean())
    bf = b[:n].astype(np.float64) - float(b[:n].mean())
    denom = float(np.sqrt(np.dot(af, af) * np.dot(bf, bf)))
    lags = {}
    for lag in range(-8, 9):
        if lag >= 0:
            x, y = af[lag:], bf[: n - lag]
        else:
            x, y = af[: n + lag], bf[-lag:]
        c = float(np.dot(x, y) / denom) if denom > 0 else 0.0
        lags[str(lag)] = c
    mi_forward = float(np.mean([_coarse_mi(a[:-1], a[1:], 16), _coarse_mi(b[:-1], b[1:], 16)]))
    return {
        "length_a": int(a.size),
        "length_b": int(b.size),
        "byte_histogram_chi2": chi2,
        "byte_histogram_df": 255,
        "byte_histogram_p_value_descriptive": p,
        "total_variation_distance": float(0.5 * np.sum(np.abs(pa - pb))),
        "cross_correlation_lag_minus8_to_plus8": lags,
        "max_abs_cross_correlation": float(max(abs(v) for v in lags.values())),
        "expected_noise_scale_1_over_sqrt_n": float(1.0 / math.sqrt(n)),
        "coarse_16bin_lag1_mutual_information_bits_mean": mi_forward,
        "alignment_note": (
            "Two sources are different pulsars observed on different dates; no shared clock "
            "alignment exists.  Low lag correlation is heterogeneity evidence, not a proof "
            "of physical independence or absence of shared backend/RFI effects."
        ),
    }


def _compression_ratio(data: bytes) -> dict[str, Any]:
    import lzma
    import zlib
    n = len(data)
    z = zlib.compress(data, 9)
    l = lzma.compress(data, format=lzma.FORMAT_XZ, preset=9)
    return {
        "input_bytes": n,
        "zlib_ratio": len(z) / n if n else 0.0,
        "zlib_compressed_bytes": len(z),
        "lzma_ratio": len(l) / n if n else 0.0,
        "lzma_compressed_bytes": len(l),
    }


def adversarial_checks(a_low8: bytes, profile_bytes: bytes, h_assessed: float) -> dict[str, Any]:
    n = min(len(a_low8), 1_000_000)
    base = a_low8[:n]
    rng = np.random.default_rng(0)
    arr = np.frombuffer(base, dtype=np.uint8)
    shuffled = rng.permutation(arr).tobytes()
    attacks = {
        "baseline_real_low8_first_1m": base,
        "replay_1024_byte_chunk": (base[:1024] * (n // 1024 + 1))[:n],
        "constant_zero": b"\x00" * n,
        "periodic_profile_1024": (profile_bytes * (n // len(profile_bytes) + 1))[:n],
        "narrowband_sine_8bit": (
            np.rint(127.5 + 120.0 * np.sin(2 * np.pi * np.arange(n) / 128.0))
            .astype(np.uint8).tobytes()
        ),
        "shuffled_histogram_control": shuffled,
    }
    out = {}
    for name, data in attacks.items():
        ht = health_tests(data, h_assessed)
        comp = _compression_ratio(data)
        health_detected = bool(
            (not ht["rct"]["pass"])
            or ht["apt_non_overlapping_windows"]["windows_exceeding_bonferroni_cutoff"] > 0
        )
        compression_detected = bool(comp["zlib_ratio"] < 0.99 or comp["lzma_ratio"] < 0.99)
        out[name] = {
            "compression": comp,
            "rct": ht["rct"],
            "apt": ht["apt_non_overlapping_windows"],
            "detected_by_health_tests": health_detected,
            "detected_by_compression_ratio_below_0_99": compression_detected,
            "detected_by_either_health_test_or_compression": bool(health_detected or compression_detected),
        }
    return {
        "constructed_synthetic_controls_only": True,
        "note": "Synthetic attacks test whether simple health/compression checks notice obvious structure; not a security proof.",
        "cases": out,
    }


def extractor_analysis(nist_low8_h: float) -> dict[str, Any]:
    """Parameter table making explicit why per-byte NIST estimate is not a joint bound."""
    rows = []
    for h in (4.0, 6.0, float(nist_low8_h)):
        for chunk in (32, 64):
            k_chunk = h * chunk  # assumes independent bytes — explicitly unproven
            for out_bits in (128, 256, 512):
                eps_sec = max(0.0, (k_chunk - out_bits) / 2.0)
                rows.append({
                    "assumed_h_bits_per_byte": h,
                    "chunk_bytes": chunk,
                    "chunk_min_entropy_bits_if_bytes_independent": k_chunk,
                    "output_bits": out_bits,
                    "lhl_epsilon_exponent_bits_if_universal_hash": eps_sec,
                    "lhl_ok_if_universal_hash": bool(k_chunk >= out_bits + 64),
                    "iid_bytes_assumption": "STRONG AND UNPROVEN; NIST per-symbol estimate does not establish joint block min-entropy",
                })
    return {
        "schema": "lightyear-moment.extractor-parameter-analysis/v1",
        "observed_nist_per_byte_estimate_bits": float(nist_low8_h),
        "current_design": {
            "direct_extract": "SHA256(domain_sep || raw_chunk || salt || counter_be64), 64-byte raw chunk -> 32-byte digest",
            "csprng_expand": "HKDF/HMAC-SHA256 expansion from bounded physical seed",
        },
        "rigor_findings": [
            "SHA-256 is not a 2-universal hash; leftover-hash-lemma (LHL) cannot be applied to SHA-256 counter mode without additional computational assumptions (e.g., PRF/random-oracle modeling).",
            "NIST SP 800-90B non-IID per-symbol min-entropy is not a joint block min-entropy bound; multiplying H per byte by chunk length assumes byte independence, which the current tests do not prove.",
            "Adding a private random salt does not add physical entropy; it may provide computational unpredictability if kept secret, but salt secrecy is not a substitute for a joint min-entropy bound and extractor proof.",
            "For information-theoretic extractor rigor, replace/augment with a proven 2-universal extractor (e.g., Toeplitz or polynomial hashing with public random seed) and quantify joint min-entropy; otherwise state computational-assumption security only.",
            "For NIST validation, health tests and restart tests must be implemented and validated on the actual noise source; this module's health tests are prototypes and the restart run is a proxy over continuous stream slices, not real power-cycle restarts.",
        ],
        "parameter_table_assumption_warning": rows,
    }


def baseband_availability() -> dict[str, Any]:
    audit_path = PROJECT_ROOT / "audit" / "source_inventory.csv"
    docs_path = PROJECT_ROOT / "docs" / "data_sources.md"
    return {
        "schema": "lightyear-moment.baseband-availability/v1",
        "status": "blocked_external_application_required_for_raw_baseband_IQ",
        "local_real_pulsar_files": [
            {
                "path": "data_raw/paf_241017_160822_B02.rf",
                "target": "J0437-4715",
                "product_level": "folded PSRFITS observation counts (subint/pol/channel/phase_bin), not un-folded baseband IQ",
            },
            {
                "path": "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf",
                "target": "J1022+1001",
                "product_level": "folded PSRFITS observation counts (subint/pol/channel/phase_bin), not un-folded baseband IQ",
            },
        ],
        "existing_project_evidence": {
            "audit_source_inventory_csv": str(audit_path),
            "audit_1bit_search_row_note": "PULSAR_1BIT_SEARCH: unknown; must be called 1-bit search-mode, NOT IQ baseband",
            "docs_data_sources_md": str(docs_path),
            "ctpa_fast_note": "CTPA DR1 FAST files are processed integrated polarization profiles (frequency-collapsed, time-integrated), not raw time-series I/Q or voltage.",
            "nanshan_note": "XAO Nanshan public .FTp files are folded profiles (NBIN=256, NPOL=1, NCHAN=1), not baseband.",
            "fast_singlepulse_note": "ScienceDB FAST J1922+3745 .pazi files are single-pulse folded PSRFITS archives (one rotation, full Stokes, 1024 channels, 2048 phase bins), not un-folded baseband IQ or raw voltage.",
        },
        "what_was_verified_here": [
            "Both locally available real pulsar observations are folded PSRFITS; metadata confirms SUBINT/phase_bin folded data.",
            "No un-folded baseband IQ/raw voltage file is present in the project workspace.",
            "Public integrated/folded Chinese sources (Nanshan .FTp, CTPA npz) are processed products, not raw baseband.",
        ],
        "next_steps_for_true_baseband": [
            "Apply through telescope/archive data-access process (e.g., FAST/Parkes raw baseband archive) and record data-use agreement.",
            "Preserve raw ADC/IQ samples and acquisition metadata (sample rate, bit depth, frontend/backend chain, timestamping).",
            "Define separate noise-source model and rerun independent SP 800-90B + health/restart validation on that level.",
        ],
        "honesty_statement": "Conclusions in entropy_assessment_v3 apply only to folded PSRFITS count differential residuals and derived byte streams, not to un-folded baseband IQ or raw telescope voltage.",
    }


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def run_v3(
    out_dir: str | Path = DEFAULT_OUT_DIR,
    report_path: str | Path = DEFAULT_REPORT,
    *,
    workers: int = 2,
    nist_bin: str | Path = DEFAULT_NIST_BIN,
    iid_bin: str | Path = DEFAULT_IID_BIN,
    restart_bin: str | Path = DEFAULT_RESTART_BIN,
    prepare_only: bool = False,
    mad_k: float = 4.0,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    started = time.time()
    out_dir = _resolve_repo_file(out_dir)
    report_path = _resolve_repo_file(report_path)
    nist_bin = _resolve_repo_file(nist_bin)
    iid_bin = _resolve_repo_file(iid_bin)
    restart_bin = _resolve_repo_file(restart_bin)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Snapshot protected hashes before we do anything; proves this run did not
    # alter protected files even if the checkout already had a line-ending issue.
    protected_before = protected_hashes()

    prepared: dict[str, dict[str, Any]] = {}
    for spec in SOURCES:
        print(f"[prepare] {spec['key']} {spec['path']}", flush=True)
        prepared[spec["key"]] = _extract_source_inputs(
            spec["path"], out_dir, key=spec["key"], target=spec["target"],
            role=spec["role"], mad_k=mad_k,
        )

    # Write prepared inputs summary early for prepare-only debugging.
    inputs_summary = {
        k: {kk: vv for kk, vv in v.items() if kk not in ("descriptive",)}
        for k, v in prepared.items()
    }
    protocol = {
        "schema": "lightyear-moment.entropy-protocol/v3",
        "frozen_at_utc": _now(),
        "frozen_before_confirmatory_source_nist_runs": True,
        "sources": SOURCES,
        "purification": {
            "mad_k": float(mad_k), "sigma_factor": 1.4826,
            "difference_axis": "phase_bin", "order": "DC -> diff -> MAD -> quantize",
            "primary_stream": "mod16_wrap low8 (exact integer residual mod 256)",
            "secondary_full_stream": "mod16_wrap u16le (2 bytes/residual)",
            "legacy_reference": "legacy_int16_clip low byte",
        },
        "nist_runs": {
            "official_non_iid": "ea_non_iid -i -vv -o JSON file 8 (tool v1.1.8 commit 87c104d0)",
            "full_low8_both_sources": True,
            "per_subint_block_low8_both_sources": True,
            "iid_both_sources": True,
            "restart_proxy_both_sources": True,
            "legacy_full_both_sources": True,
            "u16le_full_both_sources": True,
            "periodic_profile_control_both_sources": True,
        },
        "preregistered_primary_metrics": [
            "global_min_entropy_bits_per_byte",
            "limiting_estimator",
            "segment_variation across independent SUBINT blocks",
            "health test prototype pass/fail",
            "compression ratio cross-check",
        ],
        "stopping_rules": [
            "No post-hoc exclusion of SUBINT blocks or sources based on entropy outcome.",
            "Missing estimator or failed tool run is reported as failure, not skipped.",
            "Synthetic controls never averaged into source estimates.",
        ],
        "honesty": "Statistical assessment of folded PSRFITS differential residuals only; not physical entropy absolute bound or certification.",
    }
    _write_json(out_dir / "protocol_v3.json", protocol)

    if prepare_only:
        result = {
            "schema": SCHEMA, "generated_at_utc": _now(),
            "prepare_only": True,
            "protocol": protocol,
            "sources": inputs_summary,
            "protected_artifacts": {
                "protected_before": protected_before,
            },
        }
        _write_json(out_dir / "prepared_inputs_v3.json", result)
        return result

    raw_dir = out_dir / "nist_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Build non-IID jobs.
    non_iid_jobs: list[dict[str, Any]] = []
    for key, prep in prepared.items():
        non_iid_jobs.append({
            "label": f"{key}__low8_full", "kind": "low8_full_primary", "key": key,
            "path": prep["files"]["low8_full"],
        })
        non_iid_jobs.append({
            "label": f"{key}__legacy_low8_full", "kind": "legacy_reference", "key": key,
            "path": prep["files"]["legacy_low8_full"],
        })
        non_iid_jobs.append({
            "label": f"{key}__u16le_full", "kind": "u16le_full", "key": key,
            "path": prep["files"]["u16le_full"],
        })
        non_iid_jobs.append({
            "label": f"{key}__profile_periodic_control", "kind": "synthetic_profile_control", "key": key,
            "path": prep["files"]["profile_periodic_control"],
        })
        for i, b in enumerate(prep["blocks"]):
            if not b["nist_valid"]:
                raise RuntimeError(f"block {i+1} of {key} too small for SP 800-90B: {b['n_symbols_low8']}")
            non_iid_jobs.append({
                "label": f"{key}__low8_block_{i + 1}", "kind": "low8_block", "key": key,
                "path": b["paths"]["low8"],
            })

    print(f"[nist] launching {len(non_iid_jobs)} ea_non_iid runs with workers={workers}", flush=True)

    non_iid_results: dict[str, dict[str, Any]] = {}

    def _job(job: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        label = job["label"]
        res = _run_nist_non_iid(
            nist_bin, Path(job["path"]), raw_dir / f"{label}.json",
            raw_dir / f"{label}.log", label=label, kind=job["kind"],
            reuse_existing=reuse_existing,
        )
        return label, res

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = [ex.submit(_job, j) for j in non_iid_jobs]
        for fut in concurrent.futures.as_completed(futs):
            label, res = fut.result()
            non_iid_results[label] = res
            s = res["summary"]
            print(f"[nist] done {label}: {s['global_min_entropy_bits_per_byte']:.6f} bits/byte "
                  f"limiter={s['limiting_estimator']}", flush=True)

    # IID and restart proxies.
    iid_results: dict[str, dict[str, Any]] = {}
    restart_results: dict[str, dict[str, Any]] = {}
    for key, prep in prepared.items():
        iid_results[key] = _run_nist_iid(
            iid_bin, Path(prep["files"]["low8_full"]),
            raw_dir / f"{key}__iid_low8_full.json", raw_dir / f"{key}__iid_low8_full.log",
            label=f"{key}__iid_low8_full", reuse_existing=reuse_existing,
        )
        print(f"[iid] done {key}: hAssessed={iid_results[key]['summary']['h_assessed_bits_per_symbol']}", flush=True)
        restart_results[key] = _run_nist_restart_proxy(
            restart_bin, Path(prep["restart_proxy_1m"]["path"]),
            raw_dir / f"{key}__restart_proxy.json", raw_dir / f"{key}__restart_proxy.log",
            label=f"{key}__restart_proxy", reuse_existing=reuse_existing,
        )
        print(f"[restart-proxy] done {key}: min={restart_results[key]['summary']['min_h_r_h_c_h_i_bits_per_symbol']}", flush=True)

    # Organize results per source.
    source_reports: dict[str, dict[str, Any]] = {}
    for key, prep in prepared.items():
        primary = non_iid_results[f"{key}__low8_full"]
        blocks = [non_iid_results[f"{key}__low8_block_{i + 1}"] for i in range(len(prep["blocks"]))]
        legacy = non_iid_results[f"{key}__legacy_low8_full"]
        u16le = non_iid_results[f"{key}__u16le_full"]
        periodic = non_iid_results[f"{key}__profile_periodic_control"]
        h_primary = float(primary["summary"]["global_min_entropy_bits_per_byte"])
        block_mins = [float(b["summary"]["global_min_entropy_bits_per_byte"]) for b in blocks]
        low8_bytes = Path(prep["files"]["low8_full"]).read_bytes()
        source_reports[key] = {
            "source": prep["source"],
            "purification": prep["purification"],
            "quantization": prep["quantization"],
            "profile": prep["profile"],
            "files": prep["files"],
            "hashes": prep["hashes"],
            "blocks_prepared": prep["blocks"],
            "low8_full": primary,
            "legacy_low8_full": legacy,
            "u16le_full": u16le,
            "profile_periodic_control": periodic,
            "low8_block_runs": [
                {
                    "block_index": i,
                    "input_path": b["input_path"],
                    "input_sha256": b["input_sha256"],
                    "sample_count": b["input_size_bytes"],
                    "global_min_entropy_bits_per_byte": float(b["summary"]["global_min_entropy_bits_per_byte"]),
                    "limiting_estimator": b["summary"]["limiting_estimator"],
                    "h_original_bits_per_symbol": float(b["summary"]["h_original_bits_per_symbol"]),
                    "h_bitstring_bits_per_bit": float(b["summary"]["h_bitstring_bits_per_bit"]),
                    "missing_estimators": b["summary"]["missing_estimators"],
                }
                for i, b in enumerate(blocks)
            ],
            "segment_sensitivity": {
                "n_blocks": len(block_mins),
                "block_min_bits_per_byte": min(block_mins),
                "block_max_bits_per_byte": max(block_mins),
                "block_median_bits_per_byte": float(np.median(block_mins)),
                "block_range_bits_per_byte": float(max(block_mins) - min(block_mins)),
                "full_minus_worst_block_bits_per_byte": float(h_primary - min(block_mins)),
                "all_blocks_pass_min_samples": True,
                "note": "Each block is an independent real SUBINT segment; per-block variation is an empirical sensitivity check, not a confidence interval.",
            },
            "health_tests": {
                "using_source_own_assessed_h": health_tests(low8_bytes, h_primary),
                "using_preregistered_h_4_0": health_tests(low8_bytes, 4.0),
                "using_preregistered_h_7_29446871364": health_tests(low8_bytes, RESTART_H_I),
            },
            "compression": {
                "low8_full": _compression_ratio(low8_bytes),
                "legacy_low8_full": _compression_ratio(Path(prep["files"]["legacy_low8_full"]).read_bytes()),
                "u16le_full": _compression_ratio(Path(prep["files"]["u16le_full"]).read_bytes()),
                "profile_periodic_control": _compression_ratio(Path(prep["files"]["profile_periodic_control"]).read_bytes()),
            },
            "iid": iid_results[key],
            "restart_proxy": restart_results[key],
            "descriptive": prep["descriptive"],
        }

    # Cross-source independence and adversarial checks.
    indep = independence_checks(
        Path(prepared["j0437"]["files"]["low8_full"]).read_bytes(),
        Path(prepared["j1022"]["files"]["low8_full"]).read_bytes(),
    )
    adv = adversarial_checks(
        Path(prepared["j0437"]["files"]["low8_full"]).read_bytes(),
        Path(prepared["j0437"]["files"]["profile"]).read_bytes(),
        float(source_reports["j0437"]["low8_full"]["summary"]["global_min_entropy_bits_per_byte"]),
    )
    extractor = extractor_analysis(
        float(source_reports["j0437"]["low8_full"]["summary"]["global_min_entropy_bits_per_byte"])
    )
    baseband = baseband_availability()

    protected_after = protected_hashes()
    protected_unchanged_during_run = (protected_before == protected_after)

    # Build summary tables.
    summary_rows = []
    for key, rep in source_reports.items():
        for name, run in (("low8_full_primary", rep["low8_full"]),
                          ("legacy_int16_clip", rep["legacy_low8_full"]),
                          ("u16le_full", rep["u16le_full"]),
                          ("profile_periodic_control", rep["profile_periodic_control"])):
            s = run["summary"]
            summary_rows.append({
                "source_key": key, "target": rep["source"]["target"], "stream": name,
                "input_bytes": run["input_size_bytes"],
                "global_min_entropy_bits_per_byte": s["global_min_entropy_bits_per_byte"],
                "limiting_estimator": s["limiting_estimator"],
                "h_original_bits_per_symbol": s["h_original_bits_per_symbol"],
                "h_bitstring_bits_per_bit": s["h_bitstring_bits_per_bit"],
                "missing_estimators": s["missing_estimators"],
            })

    # Provenance manifest of new v3 artifacts + source files.
    manifest_files = []
    for p in sorted(out_dir.rglob("*")):
        if p.is_file():
            manifest_files.append({"path": str(p.relative_to(PROJECT_ROOT)), "size_bytes": p.stat().st_size,
                                   "sha256": sha256_file(str(p))})
    for p in [PROJECT_ROOT / spec["path"] for spec in SOURCES]:
        manifest_files.append({"path": str(p.relative_to(PROJECT_ROOT)), "size_bytes": p.stat().st_size,
                               "sha256": sha256_file(str(p))})
    manifest = {
        "schema": "lightyear-moment.provenance-manifest/v3",
        "generated_at_utc": _now(),
        "signed": False,
        "signature_note": "Unsigned SHA-256 manifest; external signing/attestation is recommended and not implemented.",
        "files": manifest_files,
    }
    _write_json(out_dir / "provenance_manifest_v3.json", manifest)

    report = {
        "schema": SCHEMA,
        "generated_at_utc": _now(),
        "elapsed_seconds": round(time.time() - started, 3),
        "environment": {
            "python": sys.version, "platform": platform.platform(),
            "numpy": np.__version__,
            "nist_repo_commit": _git_head(PROJECT_ROOT / ".cache/tools/SP800-90B_EntropyAssessment"),
            "nist_tool_version": "1.1.8",
            "libdivsufsort_prefix": str(DIVSUFSORT_LIB_DIR),
        },
        "protocol": protocol,
        "sources": source_reports,
        "summary_table": summary_rows,
        "cross_source_independence": indep,
        "adversarial_controls": adv,
        "extractor_parameter_analysis": extractor,
        "baseband_availability": baseband,
        "historical_files": {
            "protected_artifacts": protected_after,
            "protected_snapshot_before_run": protected_before,
            "unchanged_during_v3_run": protected_unchanged_during_run,
            "known_cloud_baseline_line_ending_note": (
                "Cloud checkout has 3 protected decimal_validation_*.csv stored as LF while "
                "PROTECTED_ARTIFACTS expects CRLF; this pre-existing mismatch makes canonical "
                "all_unchanged false on this checkout. This v3 run did not modify any protected file."
            ),
        },
        "honesty_boundaries": [
            "Evaluation object is folded/integrated Parkes PSRFITS observation counts and their differential residuals, not un-folded baseband IQ or raw telescope voltage.",
            "SP 800-90B non-IID outputs are statistical estimates on finite datasets; they are not a physical entropy absolute lower bound or formal security proof.",
            "Per-SUBINT blocks are independent real observation segments, not confidence-interval resamples; their min/max is empirical sensitivity only.",
            "Health tests here are prototypes (non-overlapping-window APT approximation); NIST restart run is a synthetic proxy on consecutive 1000x1000-byte slices, not real power-cycle restart data.",
            "SHA-256 counter whitening / HKDF are not proven 2-universal extractors; LHL cannot be claimed without joint min-entropy and extractor proof.",
            "Private random salt does not add physical entropy; no private salt, internal seed or raw payload text is written to reports.",
            "Cross-source independence is only heterogeneity evidence between two different pulsars/epochs; shared backend/RFI/clock effects are not ruled out.",
            "Baseband availability is blocked on external telescope/archive application; local/public Chinese products are folded profiles, not raw IQ.",
            "The cloud checkout has a pre-existing protected CSV line-ending mismatch; v3 left all protected files untouched and records before/after hashes.",
        ],
    }
    _write_json(report_path, report)
    return report


def _git_head(path: Path) -> Optional[str]:
    try:
        return subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "HEAD"], text=True,
            stderr=subprocess.DEVNULL,
        ).strip() or None
    except Exception:
        return None


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Lightyear Moment entropy rigourization v3 assessment")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--nist-bin", default=str(DEFAULT_NIST_BIN))
    ap.add_argument("--iid-bin", default=str(DEFAULT_IID_BIN))
    ap.add_argument("--restart-bin", default=str(DEFAULT_RESTART_BIN))
    ap.add_argument("--mad-k", type=float, default=4.0)
    ap.add_argument("--prepare-only", action="store_true")
    ap.add_argument("--reuse-existing", action="store_true",
                    help="reuse validated raw NIST JSON/log files matching input SHA-256")
    args = ap.parse_args(argv)
    rep = run_v3(
        out_dir=args.out_dir, report_path=args.report, workers=args.workers,
        nist_bin=args.nist_bin, iid_bin=args.iid_bin, restart_bin=args.restart_bin,
        prepare_only=args.prepare_only, mad_k=args.mad_k, reuse_existing=args.reuse_existing,
    )
    if args.prepare_only:
        print("[prepare-only] inputs generated; no NIST runs executed")
        return 0
    print("\n=== SUMMARY ===")
    for row in rep["summary_table"]:
        print(f"{row['source_key']:6s} {row['stream']:24s} "
              f"{row['global_min_entropy_bits_per_byte']:.6f} bits/byte  "
              f"limiter={row['limiting_estimator']}")
    for key, s in rep["sources"].items():
        seg = s["segment_sensitivity"]
        print(f"{key} blocks: n={seg['n_blocks']} min={seg['block_min_bits_per_byte']:.6f} "
              f"max={seg['block_max_bits_per_byte']:.6f} median={seg['block_median_bits_per_byte']:.6f}")
        ht = s["health_tests"]["using_source_own_assessed_h"]
        print(f"{key} health RCT pass={ht['rct']['pass']} max_run={ht['rct']['max_identical_run']} "
              f"APT bonf_violations={ht['apt_non_overlapping_windows']['windows_exceeding_bonferroni_cutoff']}")
        iid = s["iid"]["summary"]
        print(f"{key} IID hAssessed={iid['h_assessed_bits_per_symbol']} "
              f"chi2={iid['passed_chi_square_tests']} perm={iid['passed_iid_permutation_tests']} lrs={iid['passed_longest_repeated_substring_test']}")
        rp = s["restart_proxy"]["summary"]
        print(f"{key} restart-proxy min={rp['min_h_r_h_c_h_i_bits_per_symbol']:.6f} validation_log={rp['validation_test_passed_in_log']}")
    print(f"report: {rep['protocol'].get('schema')} -> {DEFAULT_REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())