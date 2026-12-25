"""SP 800-90B non-IID entropy assessment for purified PSRFITS residual streams.

This module is deliberately assessment-only: it reuses ``purify_payload`` from
``lightyear_moment.core.purify`` to obtain the exact int16 residual bytes that the
existing pipeline would feed to whitening, derives an explicitly-defined 8-bit
symbol stream from them, and runs the official NIST ``ea_non_iid`` binary.

What is measured
----------------
* ``entropy_input_diff.bin``: 8-bit symbols equal to the low byte of each
  little-endian int16 residual returned by ``purify_payload``.  This is the
  primary representation because it matches the byte stream actually consumed by
  the existing pipeline's int16 quantizer.
* ``entropy_input_profile.bin``: the phase-folded mean profile (first PSRFITS
  polarization product, averaged across channels and SUBINTs), linearly
  min-max quantized to 8-bit symbols.  It has only ``phase_bins`` samples (1024
  for the Parkes files) and therefore cannot be validly assessed by SP 800-90B,
  which requires at least 1,000,000 samples.
* ``entropy_input_profile_periodic_control.bin``: the 1024-symbol profile
  repeated to the length of the diff stream.  This is an explicitly synthetic,
  strictly-periodic control used only to show the estimator's response to a
  deterministic periodic component; it is not a physical entropy measurement.
* A quantizer-sensitivity stream, ``entropy_input_diff_unclipped.bin``: low
  byte of the un-clipped integer residuals (mod 256), reported separately
  because the existing int16 quantizer saturates residuals outside
  [-32768, 32767] and this saturation materially affects the estimate.

Nothing in this module modifies protected files or existing reports; callers
choose new output paths and the generated report contains only statistics,
hashes and provenance metadata (never raw payloads, salts or seeds).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import shutil
import subprocess
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .core.purify import _series_mad_clip, first_difference, purify_payload, remove_dc
from .sources.base import sha256_file
from .sources.psrfits import PSRFITSSource

SCHEMA = "lightyear-moment.entropy-assessment/v1"
NIST_MIN_SAMPLES = 1_000_000
BITS_PER_SYMBOL = 8
DEFAULT_NIST_REPO = Path(".cache/tools/SP800-90B_EntropyAssessment")
DEFAULT_NIST_BIN = DEFAULT_NIST_REPO / "cpp" / "ea_non_iid"

# The ten non-IID estimators of SP 800-90B Section 6.3, in the order emitted
# by the official tool (plus the Overall summary handled separately).
ESTIMATOR_NAMES = (
    "Most Common Value",
    "Collision Test (for bit strings only)",
    "Markov Test (for bit strings only)",
    "Compression Test (for bit strings only)",
    "T-Tuple Test",
    "LRS Test",
    "Multi Most Common in Window Test",
    "Lag Prediction Test",
    "Multi Markov Model with Counting Test (MultiMMC)",
    "LZ78Y Test",
)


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


def _write_bytes_checked(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    if sha256_file(str(path)) != _sha256_bytes(data):
        raise RuntimeError(f"written file hash mismatch: {path}")


def _purify_residual_values(
    blocks: list[np.ndarray], *, pols: int, channels: int, phase_bins: int, mad_k: float = 4.0
) -> tuple[np.ndarray, int]:
    """Reproduce ``purify_payload``'s per-series phase-axis residuals as float64.

    ``purify_payload`` returns only the final int16 bytes and aggregate stats.  We
    need the pre-clipping float residuals solely to report the un-clipped
    quantizer-sensitivity stream; the primary clipped path always uses
    ``purify_payload``'s returned ``raw_bytes`` directly and this helper is
    cross-checked against it.
    """
    kept: list[np.ndarray] = []
    removed = 0
    for block in blocks:
        arr = np.asarray(block, dtype=np.float64)
        expected = int(pols) * int(channels) * int(phase_bins)
        if arr.size != expected:
            raise ValueError(f"unexpected block size {arr.size}, expected {expected}")
        x = arr.reshape(int(pols) * int(channels), int(phase_bins))
        y = first_difference(remove_dc(x, axis=-1), axis=-1)
        clean, removed_per_row, _ = _series_mad_clip(y, float(mad_k))
        removed += int(np.sum(removed_per_row))
        kept.append(clean)
    if not kept:
        raise ValueError("no residual values produced")
    return np.concatenate(kept), removed


def _quantize_profile(profile_values: np.ndarray) -> tuple[bytes, dict[str, Any]]:
    """Linear min-max quantize a profile to 8-bit symbols (0..255)."""
    v = np.asarray(profile_values, dtype=np.float64).ravel()
    if v.size == 0:
        raise ValueError("empty profile")
    finite = np.isfinite(v)
    if not np.all(finite):
        raise ValueError("profile contains non-finite values")
    lo = float(np.min(v))
    hi = float(np.max(v))
    if hi > lo:
        q = np.rint((v - lo) / (hi - lo) * 255.0)
    else:
        q = np.zeros(v.size, dtype=np.float64)
    q = np.clip(q, 0, 255).astype(np.uint8)
    return q.tobytes(), {
        "mapping": "linear min_max_to_0_255",
        "source_min": lo,
        "source_max": hi,
        "unique_symbols": int(len(np.unique(q))),
        "symbol_min": int(q.min()),
        "symbol_max": int(q.max()),
    }


def _descriptive_symbol_stats(data: bytes) -> dict[str, Any]:
    arr = np.frombuffer(data, dtype=np.uint8)
    counts = np.bincount(arr, minlength=256)
    nz = counts[counts > 0].astype(np.float64)
    p = nz / float(arr.size)
    # Descriptive only: empirical Shannon / plug-in min-entropy of this finite
    # sample, NOT a SP 800-90B assessment and NOT a physical entropy bound.
    shannon = float(-np.sum(p * np.log2(p))) if arr.size else 0.0
    plug_min = float(-np.log2(float(np.max(p)))) if arr.size else 0.0
    return {
        "sample_count": int(arr.size),
        "alphabet_size": 256,
        "observed_unique_symbols": int(np.count_nonzero(counts)),
        "most_common_symbol": int(np.argmax(counts)),
        "most_common_count": int(np.max(counts)),
        "most_common_fraction": float(np.max(counts) / arr.size) if arr.size else 0.0,
        "empirical_shannon_entropy_bits_per_symbol_descriptive": shannon,
        "empirical_plugin_min_entropy_bits_per_symbol_descriptive": plug_min,
        "symbol_histogram_counts": [int(x) for x in counts.tolist()],
    }


def extract_psrfits_inputs(
    input_path: str | Path,
    out_dir: str | Path,
    *,
    mad_k: float = 4.0,
    profile_pol_index: int = 0,
) -> dict[str, Any]:
    """Read a real PSRFITS file and write diff/profile assessment inputs."""
    input_path = Path(input_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    src = PSRFITSSource(str(input_path))
    md = src.inspect()
    if md.adapter != "psrfits":
        raise ValueError(f"expected PSRFITS source, got adapter={md.adapter!r}")
    if not (md.pols and md.channels and md.phase_bins):
        raise ValueError("PSRFITS metadata is missing pols/channels/phase_bins")
    if not (0 <= int(profile_pol_index) < int(md.pols)):
        raise ValueError(f"profile_pol_index out of range 0..{md.pols - 1}")

    blocks = [src.read_block(i) for i in range(md.n_blocks)]
    data = np.concatenate([np.asarray(b).ravel() for b in blocks])
    block_slices = [
        {"block_index": i, "n_samples_taken": int(np.asarray(b).size)}
        for i, b in enumerate(blocks)
    ]

    purified = purify_payload(
        data,
        adapter_name="psrfits",
        pols=md.pols,
        channels=md.channels,
        phase_bins=md.phase_bins,
        block_slices=block_slices,
        mad_k=float(mad_k),
        input_sample_dtype=str(md.sample_dtype),
    )
    stats = purified["stats"]
    raw_i16 = purified["raw_bytes"]
    q16 = np.frombuffer(raw_i16, dtype="<i2")
    if q16.size != int(stats["kept_samples"]):
        raise RuntimeError("purified int16 byte count does not match kept_samples")

    # Primary stream: low byte of the exact int16 values consumed by whitening.
    diff_bytes = (q16.astype(np.int32) & 0xFF).astype(np.uint8).tobytes()

    residuals, removed_check = _purify_residual_values(
        blocks, pols=md.pols, channels=md.channels,
        phase_bins=md.phase_bins, mad_k=float(mad_k),
    )
    if residuals.size != q16.size:
        raise RuntimeError(
            f"residual helper count {residuals.size} != purify_payload kept {q16.size}")
    if removed_check != int(stats["outliers_removed"]):
        raise RuntimeError(
            f"residual helper outliers {removed_check} != purify_payload {stats['outliers_removed']}")
    max_frac_error = float(np.max(np.abs(residuals - np.rint(residuals)))) if residuals.size else 0.0
    r_clipped = np.clip(np.rint(residuals), -32768, 32767).astype("<i2")
    if r_clipped.tobytes() != raw_i16:
        raise RuntimeError("residual helper does not reproduce purify_payload int16 bytes")

    # Sensitivity stream: exact integer residual mod 256 before int16 clipping.
    if max_frac_error > 1e-9:
        raise RuntimeError(f"residuals are not integer-valued (max error {max_frac_error})")
    r_int = np.rint(residuals).astype(np.int64)
    unclipped_bytes = (r_int & 0xFF).astype(np.uint8).tobytes()

    # Folded profile mean: first polarization product, averaged over channels and
    # SUBINTs per phase bin, then min-max quantized to 8-bit.
    raw_all = np.stack([np.asarray(b, dtype=np.float64) for b in blocks], axis=0)
    raw_all = raw_all.reshape(int(md.n_blocks), int(md.pols), int(md.channels), int(md.phase_bins))
    profile_values = raw_all[:, int(profile_pol_index), :, :].mean(axis=(0, 1))
    profile_bytes, profile_quant = _quantize_profile(profile_values)
    if len(profile_bytes) != int(md.phase_bins):
        raise RuntimeError("profile length is not phase_bins")

    # Synthetic periodic control: repeat the 1024-bin profile to diff length.
    reps = (len(diff_bytes) + len(profile_bytes) - 1) // len(profile_bytes)
    tiled_profile_bytes = (profile_bytes * reps)[: len(diff_bytes)]

    paths = {
        "diff": out_dir / "entropy_input_diff.bin",
        "diff_unclipped": out_dir / "entropy_input_diff_unclipped.bin",
        "profile": out_dir / "entropy_input_profile.bin",
        "profile_periodic_control": out_dir / "entropy_input_profile_periodic_control.bin",
    }
    _write_bytes_checked(paths["diff"], diff_bytes)
    _write_bytes_checked(paths["diff_unclipped"], unclipped_bytes)
    _write_bytes_checked(paths["profile"], profile_bytes)
    _write_bytes_checked(paths["profile_periodic_control"], tiled_profile_bytes)

    diff_desc = _descriptive_symbol_stats(diff_bytes)
    unclipped_desc = _descriptive_symbol_stats(unclipped_bytes)
    profile_desc = _descriptive_symbol_stats(profile_bytes)
    tiled_desc = _descriptive_symbol_stats(tiled_profile_bytes)

    return {
        "source": {
            "path": str(input_path),
            "absolute_path": str(input_path.resolve()),
            "sha256": md.sha256,
            "filesize_bytes": int(md.filesize_bytes),
            "target": md.target,
            "telescope": md.telescope,
            "project": md.project,
            "backend": md.backend,
            "obs_mode": md.obs_mode,
            "start_utc": md.start_utc,
            "end_utc": md.end_utc,
            "duration_seconds": md.duration_seconds,
            "n_blocks_subints": int(md.n_blocks),
            "pols": int(md.pols),
            "channels": int(md.channels),
            "phase_bins": int(md.phase_bins),
            "samples_per_block": int(md.samples_per_block),
            "sample_dtype": str(md.sample_dtype),
            "byte_order": md.byte_order,
            "payload_bytes_per_block": int(md.payload_bytes_per_block),
        },
        "purification": {
            "function": "lightyear_moment.core.purify.purify_payload",
            "mad_k": float(mad_k),
            "sigma_factor": 1.4826,
            "difference_axis": "phase_bin (last axis within each (pol, channel) row per SUBINT)",
            "detrend_linear": False,
            "layout": "PSRFITS DATA payload reshaped as (pol, channel, phase_bin) per SUBINT",
            "stats": stats,
            "residual_integer_max_frac_error": max_frac_error,
            "helper_matches_purify_payload_int16_bytes": True,
            "outliers_removed_check": int(removed_check),
        },
        "inputs": {
            "diff": {
                "path": str(paths["diff"]),
                "size_bytes": len(diff_bytes),
                "sha256": _sha256_bytes(diff_bytes),
                "symbol_count": len(diff_bytes),
                "symbol_bits": BITS_PER_SYMBOL,
                "symbol_mapping": "low 8 bits of the little-endian int16 residual from purify_payload (two's-complement modulo 256; high byte discarded)",
                "derived_from": "purify_payload.raw_bytes (<i2 little-endian)",
                "description_stats": diff_desc,
                "int16_saturation_count": int(stats["quantization"]["saturated"]),
                "int16_saturation_fraction": (
                    float(stats["quantization"]["saturated"]) / float(len(diff_bytes))
                    if diff_bytes else 0.0
                ),
            },
            "diff_unclipped_sensitivity": {
                "path": str(paths["diff_unclipped"]),
                "size_bytes": len(unclipped_bytes),
                "sha256": _sha256_bytes(unclipped_bytes),
                "symbol_count": len(unclipped_bytes),
                "symbol_bits": BITS_PER_SYMBOL,
                "symbol_mapping": "exact integer residual mod 256 (low 8 bits before int16 clipping)",
                "purpose": "quantizer-sensitivity check only; primary reported stream is the clipped int16 low-byte stream above",
                "description_stats": unclipped_desc,
            },
            "profile": {
                "path": str(paths["profile"]),
                "size_bytes": len(profile_bytes),
                "sha256": _sha256_bytes(profile_bytes),
                "symbol_count": len(profile_bytes),
                "symbol_bits": BITS_PER_SYMBOL,
                "definition": "first PSRFITS polarization product, mean across channels and SUBINTs for each phase bin",
                "profile_pol_index": int(profile_pol_index),
                "polarization_note": "PSRFITS POL_TYPE for the primary file is AABBCRCI; index 0 is the first polarization product (AA). Polarization products are not average across.",
                "quantization": profile_quant,
                "description_stats": profile_desc,
                "nist_valid": False,
                "nist_invalid_reason": (
                    f"only {len(profile_bytes)} symbols; SP 800-90B non-IID requires at least "
                    f"{NIST_MIN_SAMPLES} samples"
                ),
            },
            "profile_periodic_control": {
                "path": str(paths["profile_periodic_control"]),
                "size_bytes": len(tiled_profile_bytes),
                "sha256": _sha256_bytes(tiled_profile_bytes),
                "symbol_count": len(tiled_profile_bytes),
                "symbol_bits": BITS_PER_SYMBOL,
                "synthetic": True,
                "definition": "entropy_input_profile.bin repeated to the diff stream length (strictly periodic synthetic control)",
                "description_stats": tiled_desc,
            },
        },
    }


def parse_nist_non_iid(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract all ten estimator values and the official overall result."""
    cases = raw.get("testCases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("NIST JSON has no testCases list")
    overall = None
    estimators: list[dict[str, Any]] = []
    for tc in cases:
        desc = str(tc.get("testCaseDesc", ""))
        if desc == "Overall":
            overall = tc
            continue
        if desc not in ESTIMATOR_NAMES:
            continue
        literal = None
        for key in ("hOriginal", "tTupleRes", "lrsRes"):
            if key in tc and tc[key] is not None:
                literal = float(tc[key])
                break
        bit = None
        for key in ("hBitstring", "binTTupleRes", "binLrsRes"):
            if key in tc and tc[key] is not None:
                bit = float(tc[key])
                break
        bit_x8 = bit * BITS_PER_SYMBOL if bit is not None else None
        candidates = [v for v in (literal, bit_x8) if v is not None]
        estimators.append({
            "estimator": desc,
            "literal_symbol_min_entropy_bits_per_symbol": literal,
            "bitstring_min_entropy_bits_per_bit": bit,
            "bitstring_scaled_to_8bit_symbol_estimate": bit_x8,
            "min_per_symbol_candidate": min(candidates) if candidates else None,
            "binary_only_bitstring_estimator": literal is None,
            "raw_test_case": tc,
        })
    if overall is None:
        raise ValueError("NIST JSON has no Overall testCase")

    found_names = {e["estimator"] for e in estimators}
    missing = [name for name in ESTIMATOR_NAMES if name not in found_names]
    if missing:
        raise ValueError(f"NIST JSON is missing estimators: {missing}")

    candidate_values = [
        e["min_per_symbol_candidate"] for e in estimators
        if e["min_per_symbol_candidate"] is not None
    ]
    literal_values = [
        e["literal_symbol_min_entropy_bits_per_symbol"] for e in estimators
        if e["literal_symbol_min_entropy_bits_per_symbol"] is not None
    ]
    bit_values = [
        e["bitstring_min_entropy_bits_per_bit"] for e in estimators
        if e["bitstring_min_entropy_bits_per_bit"] is not None
    ]
    global_min = float(overall["hAssessed"])
    min_candidate = min(candidate_values) if candidate_values else None
    if min_candidate is None or abs(global_min - min_candidate) > 1e-6:
        raise ValueError(
            f"overall hAssessed {global_min} inconsistent with estimator minimum {min_candidate}")
    limiting = [
        e["estimator"] for e in estimators
        if e["min_per_symbol_candidate"] is not None
        and abs(e["min_per_symbol_candidate"] - global_min) <= 1e-9
    ]
    return {
        "estimators": estimators,
        "estimator_order": list(ESTIMATOR_NAMES),
        "missing_estimators": missing,
        "overall_raw_test_case": overall,
        "h_original_bits_per_symbol": float(overall["hOriginal"]),
        "h_bitstring_bits_per_bit": float(overall["hBitstring"]),
        "h_bitstring_scaled_to_8bit_symbol_bits_per_symbol": float(overall["hBitstring"]) * BITS_PER_SYMBOL,
        "global_min_entropy_bits_per_symbol": global_min,
        "global_min_entropy_bits_per_byte": global_min,  # 1 symbol == 1 byte
        "limiting_estimator": limiting[0] if len(limiting) == 1 else limiting,
        "min_literal_symbol_estimator_bits_per_symbol": min(literal_values) if literal_values else None,
        "min_bitstring_estimator_bits_per_bit": min(bit_values) if bit_values else None,
        "symbol_word_size_bits": int(overall.get("dataWordSize", BITS_PER_SYMBOL)),
    }


def run_ea_non_iid(
    nist_bin: str | Path,
    data_path: str | Path,
    *,
    json_path: str | Path,
    log_path: str | Path,
    bits_per_symbol: int = BITS_PER_SYMBOL,
    index: Optional[int] = None,
    samples: Optional[int] = None,
    timeout: float = 600.0,
) -> tuple[list[str], dict[str, Any]]:
    """Run official ``ea_non_iid -i -vv -o JSON`` and return command + parsed JSON."""
    nist_bin = Path(nist_bin)
    if not nist_bin.exists():
        raise FileNotFoundError(f"NIST ea_non_iid binary not found: {nist_bin}")
    data_path = Path(data_path)
    json_path = Path(json_path)
    log_path = Path(log_path)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [str(nist_bin), "-i", "-vv", "-o", str(json_path)]
    if index is not None or samples is not None:
        if index is None or samples is None:
            raise ValueError("index and samples must be provided together")
        cmd += ["-l", f"{int(index)},{int(samples)}"]
    cmd += [str(data_path), str(int(bits_per_symbol))]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    log_text = proc.stdout
    if proc.stderr:
        log_text += "\n[stderr]\n" + proc.stderr
    log_path.write_text(log_text, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(
            f"NIST ea_non_iid failed (exit {proc.returncode}); see {log_path}\n"
            + log_text[-1000:]
        )
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if int(raw.get("errorLevel", 0)) != 0:
        raise RuntimeError(f"NIST ea_non_iid reported errorLevel={raw.get('errorLevel')}: {raw.get('errorMsg')}")
    return cmd, raw


def compression_stats(data: bytes) -> dict[str, Any]:
    z = zlib.compress(data, 9)
    l = lzma.compress(data, format=lzma.FORMAT_XZ, preset=9)
    n = len(data)
    return {
        "input_bytes": n,
        "zlib": {
            "level": 9,
            "compressed_bytes": len(z),
            "ratio": len(z) / n if n else 0.0,
            "bits_per_symbol_if_naive": (8.0 * len(z) / n) if n else 0.0,
        },
        "lzma": {
            "format": "xz",
            "preset": 9,
            "compressed_bytes": len(l),
            "ratio": len(l) / n if n else 0.0,
            "bits_per_symbol_if_naive": (8.0 * len(l) / n) if n else 0.0,
        },
    }


def _resolve_nist_bin(explicit: Optional[str | Path]) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.exists():
            raise FileNotFoundError(f"explicit NIST binary does not exist: {p}")
        return p
    env = os.environ.get("LIGHTYEAR_NIST_EA_BIN")
    if env and Path(env).exists():
        return Path(env)
    for candidate in (DEFAULT_NIST_BIN, Path(".cache/tools/SP800-90B_EntropyAssessment/cpp/ea_non_iid")):
        if candidate.exists():
            return candidate
    which = shutil.which("ea_non_iid")
    if which:
        return Path(which)
    raise FileNotFoundError(
        "official NIST ea_non_iid binary not found; build usnistgov/SP800-90B_EntropyAssessment "
        "(make -C cpp non_iid) or pass --nist-bin"
    )


def _repo_commit(repo: Optional[str | Path]) -> Optional[str]:
    if not repo:
        return None
    p = Path(repo)
    try:
        out = subprocess.check_output(
            ["git", "-C", str(p), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        return out or None
    except Exception:
        return None


def run_assessment(
    input_path: str | Path,
    out_dir: str | Path,
    report_path: str | Path,
    *,
    nist_bin: Optional[str | Path] = None,
    nist_repo: Optional[str | Path] = None,
    nist_selftest_note: Optional[str] = None,
    mad_k: float = 4.0,
    profile_pol_index: int = 0,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Full end-to-end assessment: PSRFITS -> inputs -> official NIST -> report."""
    started = time.time()
    out_dir = Path(out_dir)
    report_path = Path(report_path)
    nist_bin_path = _resolve_nist_bin(nist_bin)
    prepared = extract_psrfits_inputs(
        input_path, out_dir, mad_k=mad_k, profile_pol_index=profile_pol_index
    )
    inputs = prepared["inputs"]
    raw_dir = out_dir / "nist_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    def _run(label: str, path: str, data_len: int) -> dict[str, Any]:
        cmd, raw = run_ea_non_iid(
            nist_bin_path, path,
            json_path=raw_dir / f"{label}.json",
            log_path=raw_dir / f"{label}.log",
            bits_per_symbol=BITS_PER_SYMBOL,
            timeout=timeout,
        )
        summary = parse_nist_non_iid(raw)
        return {
            "status": "ok",
            "input_path": path,
            "input_sha256": _sha256_bytes(Path(path).read_bytes()),
            "sample_count": int(data_len),
            "command": cmd,
            "raw_json_path": str(raw_dir / f"{label}.json"),
            "raw_log_path": str(raw_dir / f"{label}.log"),
            "summary": summary,
            "raw_json": raw,
        }

    diff_run = _run("diff_full", inputs["diff"]["path"], inputs["diff"]["size_bytes"])
    unclipped_run = _run(
        "diff_unclipped_full",
        inputs["diff_unclipped_sensitivity"]["path"],
        inputs["diff_unclipped_sensitivity"]["size_bytes"],
    )
    periodic_run = _run(
        "profile_periodic_control_full",
        inputs["profile_periodic_control"]["path"],
        inputs["profile_periodic_control"]["size_bytes"],
    )

    # Compression: compare diff against equal-length synthetic periodic control;
    # standalone 1024-byte profile is reported separately (length/overhead makes
    # its ratio not directly comparable).
    comp_diff = compression_stats(Path(inputs["diff"]["path"]).read_bytes())
    comp_profile = compression_stats(Path(inputs["profile"]["path"]).read_bytes())
    comp_periodic = compression_stats(Path(inputs["profile_periodic_control"]["path"]).read_bytes())

    profile_actual_summary = {
        "status": "not_valid_insufficient_samples",
        "reason": inputs["profile"]["nist_invalid_reason"],
        "sample_count": inputs["profile"]["symbol_count"],
        "required_min_samples": NIST_MIN_SAMPLES,
        "raw_json": None,
        "descriptive_stats": inputs["profile"]["description_stats"],
        "note": (
            "Official SP 800-90B non-IID assessment was not run on the 1024-sample profile. "
            "Descriptive empirical statistics are reported only for context; the equal-length "
            "tiled profile is an explicitly synthetic periodic control, not a physical entropy measurement."
        ),
    }

    diff_summary = diff_run["summary"]
    periodic_summary = periodic_run["summary"]
    unclipped_summary = unclipped_run["summary"]
    gmin = diff_summary["global_min_entropy_bits_per_symbol"]
    pmin = periodic_summary["global_min_entropy_bits_per_symbol"]
    umin = unclipped_summary["global_min_entropy_bits_per_symbol"]
    limiting = diff_summary["limiting_estimator"]
    if isinstance(limiting, list):
        limiting = ", ".join(str(x) for x in limiting)

    tool_info = {
        "name": "usnistgov/SP800-90B_EntropyAssessment",
        "binary": str(nist_bin_path),
        "binary_sha256": sha256_file(str(nist_bin_path)),
        "repo_commit": _repo_commit(nist_repo),
        "tool_version_from_json": diff_run["raw_json"].get("toolVersion"),
        "build_note": "built with g++ -std=c++11 -fopenmp -O2 -march=native; make -C cpp non_iid/all",
        "selftest": nist_selftest_note or "not recorded by module",
        "official_repo": "https://github.com/usnistgov/SP800-90B_EntropyAssessment",
        "reference": "NIST SP 800-90B, Section 6.3 non-IID estimators",
    }

    conclusion = {
        "primary_diff_global_min_bits_per_symbol": gmin,
        "primary_diff_global_min_bits_per_byte": gmin,
        "primary_diff_limiting_estimator": limiting,
        "primary_diff_h_original_bits_per_symbol": diff_summary["h_original_bits_per_symbol"],
        "primary_diff_h_bitstring_bits_per_bit": diff_summary["h_bitstring_bits_per_bit"],
        "unclipped_quantizer_sensitivity_global_min_bits_per_byte": umin,
        "unclipped_quantizer_sensitivity_limiting_estimator": (
            ", ".join(unclipped_summary["limiting_estimator"])
            if isinstance(unclipped_summary["limiting_estimator"], list)
            else unclipped_summary["limiting_estimator"]
        ),
        "profile_actual_1024": "not valid for SP 800-90B (only 1024 samples < 1,000,000); no official min-entropy value",
        "profile_periodic_control_global_min_bits_per_byte": pmin,
        "profile_periodic_control_is_synthetic": True,
        "compression_diff_vs_periodic_control": {
            "diff_zlib_ratio": comp_diff["zlib"]["ratio"],
            "diff_lzma_ratio": comp_diff["lzma"]["ratio"],
            "periodic_control_zlib_ratio": comp_periodic["zlib"]["ratio"],
            "periodic_control_lzma_ratio": comp_periodic["lzma"]["ratio"],
            "profile_actual_1024_zlib_ratio": comp_profile["zlib"]["ratio"],
            "profile_actual_1024_lzma_ratio": comp_profile["lzma"]["ratio"],
            "note": "compression ratios are descriptive only, not min-entropy bounds; equal-length comparison uses diff vs tiled periodic control",
        },
        "one_sentence_conclusion_zh": (
            f"在当前净化与 int16 量化口径下，PSRFITS 差分残差的 8-bit 符号流经 NIST SP 800-90B "
            f"非 IID 评估得到全局最小熵估计 {gmin:.6f} bits/symbol（= {gmin:.6f} bits/byte，"
            f"最紧估计器为 {limiting}）；严格 1024-bin 折叠轮廓不满足 NIST 样本量要求，等长周期化"
            f"合成对照为 {pmin:.3e} bits/byte（≈0），该结果只说明派生字节流的统计不可预测性，"
            f"不是脉冲星物理熵或宇宙独立性的证明。"
        ),
        "quantization_sensitivity_note": (
            f"现有 purify_payload 的 int16 量化使 {inputs['diff']['int16_saturation_count']} 个残差"
            f"（{inputs['diff']['int16_saturation_fraction']*100:.2f}%）饱和到 ±32768/±32767，"
            f"对应低字节集中在 0x00/0xFF；绕过 int16 饱和裁剪直接取精确差分残差 mod 256 的"
            f"敏感性口径得到 {umin:.6f} bits/byte。两种口径都应披露，主结果采用与现有白化输入一致的"
            f"int16 低字节口径。"
        ),
    }

    report = {
        "schema": SCHEMA,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(time.time() - started, 3),
        "assessment_subject": "purified PSRFITS phase-differenced residual byte stream (before whitening)",
        "source": prepared["source"],
        "purification": prepared["purification"],
        "inputs": inputs,
        "nist_sp800_90b": {
            "tool": tool_info,
            "bits_per_symbol": BITS_PER_SYMBOL,
            "minimum_required_samples": NIST_MIN_SAMPLES,
            "primary_diff_full_stream": diff_run,
            "diff_unclipped_sensitivity": unclipped_run,
            "profile_actual_1024": profile_actual_summary,
            "profile_periodic_control_synthetic": periodic_run,
        },
        "compression": {
            "diff": comp_diff,
            "profile_actual_1024": comp_profile,
            "profile_periodic_control_same_length": comp_periodic,
            "note": "zlib level 9 and lzma/XZ preset 9; ratios are descriptive and not entropy bounds",
        },
        "conclusion": conclusion,
        "honesty_boundaries": [
            "This is a statistical SP 800-90B non-IID min-entropy estimate for a derived stream under explicit symbolization and estimator assumptions; it is not a physical entropy lower bound, not a proof of unpredictability, and not evidence of cosmic independence.",
            "The assessed data are folded PSRFITS observation counts after per-row DC removal, first difference along phase_bin, per-series MAD clipping (k=4.0) and 8-bit symbolization; they are not unfolded baseband IQ, raw telescope voltages, or timing residuals.",
            "The stream concatenates different polarization products, frequency channels and SUBINTs (and MAD clipping removes samples), so it is a constructed nonstationary symbol stream rather than one homogeneous physical noise source; SP 800-90B model assumptions are at best approximate.",
            "The strict 1024-sample folded profile is below the 1,000,000-sample minimum for SP 800-90B and has no valid official min-entropy estimate; the tiled periodic profile is a synthetic deterministic control (near-zero entropy by construction), not a measurement of real pulse-profile physical entropy.",
            "The int16 quantizer in the existing pipeline saturates residuals outside [-32768, 32767]; the primary estimate uses those quantized int16 low bytes, while the unclipped mod-256 sensitivity estimate is reported separately to expose this quantization sensitivity.",
            "Whitening/output uniformity is outside this assessment and does not increase physical entropy; compression ratios are descriptive cross-checks only.",
            "No private salts, internal seeds, or full raw payload contents are included in the report; only hashes, counts, parameters and statistical summaries are reported.",
        ],
    }

    _write_json(report_path, report)
    return report


def print_summary(report: dict[str, Any], report_path: str | Path) -> None:
    src = report["source"]
    pur = report["purification"]["stats"]
    c = report["conclusion"]
    comp = report["compression"]
    print("=" * 78)
    print("光年一瞬 / Lightyear Moment — PSRFITS SP 800-90B 非 IID 最小熵评估")
    print("=" * 78)
    print(f"来源: {src['path']}  ({src['target']}, {src['n_blocks_subints']} SUBINT x {src['pols']} pol x {src['channels']} chan x {src['phase_bins']} bin)")
    print(f"SHA-256: {src['sha256']}")
    print(f"净化: purify_payload, k={report['purification']['mad_k']}, diff axis={report['purification']['difference_axis']}")
    print(f"      残差={pur['kept_samples']}, 剔除尖峰={pur['outliers_removed']}, int16饱和={report['inputs']['diff']['int16_saturation_count']} ({report['inputs']['diff']['int16_saturation_fraction']*100:.2f}%)")
    print(f"diff 8-bit 符号数: {report['inputs']['diff']['symbol_count']:,}")
    print(f"diff 全局最小熵: {c['primary_diff_global_min_bits_per_byte']:.6f} bits/symbol = {c['primary_diff_global_min_bits_per_byte']:.6f} bits/byte  [最紧估计器: {c['primary_diff_limiting_estimator']}]")
    print(f"  H_original={c['primary_diff_h_original_bits_per_symbol']:.6f} bits/symbol, H_bitstring={c['primary_diff_h_bitstring_bits_per_bit']:.6f} bits/bit")
    print(f"未饱和敏感性口径 (mod 256 before int16 clip): {c['unclipped_quantizer_sensitivity_global_min_bits_per_byte']:.6f} bits/byte  [{c['unclipped_quantizer_sensitivity_limiting_estimator']}]")
    print(f"profile 1024样本: 不满足 NIST 最小样本量 {NIST_MIN_SAMPLES:,}，无有效官方最小熵")
    print(f"等长周期化 profile 合成对照: {c['profile_periodic_control_global_min_bits_per_byte']:.3e} bits/byte (≈0，合成确定性对照)")
    print(f"压缩率 diff: zlib={comp['diff']['zlib']['ratio']:.6f}, lzma={comp['diff']['lzma']['ratio']:.6f}")
    print(f"压缩率等长周期轮廓: zlib={comp['profile_periodic_control_same_length']['zlib']['ratio']:.6f}, lzma={comp['profile_periodic_control_same_length']['lzma']['ratio']:.6f}")
    print(f"压缩率 1024 profile: zlib={comp['profile_actual_1024']['zlib']['ratio']:.6f}, lzma={comp['profile_actual_1024']['lzma']['ratio']:.6f}")
    print("结论:", c["one_sentence_conclusion_zh"])
    print(f"报告: {report_path}")
    print("=" * 78)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m lightyear_moment.entropy_assessment",
        description="SP 800-90B non-IID entropy assessment for purified PSRFITS residual streams",
    )
    ap.add_argument("--input", default="data_raw/paf_241017_160822_B02.rf",
                    help="real PSRFITS .rf input file")
    ap.add_argument("--out-dir", default="entropy_assessment",
                    help="directory for entropy_input_*.bin and raw NIST outputs")
    ap.add_argument("--report", default="reports/entropy_assessment.json",
                    help="path to write the JSON report")
    ap.add_argument("--nist-bin", default=None, help="path to official ea_non_iid binary")
    ap.add_argument("--nist-repo", default=None, help="path to official NIST repository checkout (for commit metadata)")
    ap.add_argument("--nist-selftest-note", default=None, help="optional self-test note to record in report")
    ap.add_argument("--mad-k", type=float, default=4.0, help="MAD clipping k (default 4.0)")
    ap.add_argument("--profile-pol-index", type=int, default=0, help="PSRFITS polarization index used for profile mean (default 0)")
    ap.add_argument("--timeout", type=float, default=900.0, help="per-NIST-run timeout seconds")
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    report = run_assessment(
        args.input, args.out_dir, args.report,
        nist_bin=args.nist_bin,
        nist_repo=args.nist_repo,
        nist_selftest_note=args.nist_selftest_note,
        mad_k=args.mad_k,
        profile_pol_index=args.profile_pol_index,
        timeout=args.timeout,
    )
    print_summary(report, args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())