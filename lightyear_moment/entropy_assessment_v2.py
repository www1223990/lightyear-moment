"""SP 800-90B v2 assessment of lossless quantization modes for purified PSRFITS residuals.

This module is assessment-only and additive: it never overwrites the historical
v1 ``entropy_assessment/`` inputs, NIST raw outputs or
``reports/entropy_assessment.json``.  It reuses the production purification
order (per-series mean removal -> first difference along phase_bin -> per-series
MAD k=4.0 spike clipping) and adds opt-in non-clipping quantizers:

* ``mod16_wrap`` with ``mod16_output='low8'`` -> 1 byte/residual;
* ``int32_diff_low8`` -> 1 byte/residual (mathematically identical low-8-bit
  stream to ``mod16_wrap low8`` for the same rounded integer residuals);
* ``mod16_wrap`` with ``mod16_output='u16le'`` -> full little-endian uint16
  wrapped residual bytes, 2 bytes/residual (an extra verification stream).

The v1 legacy low-byte stream is recomputed in memory only for comparison; it is
not written to disk by this module.  The report contains only hashes, counts,
ranges, histograms and statistical summaries; it never includes raw payload
contents, private salts or internal seeds.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import lzma
import os
import subprocess
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .config import (
    DEFAULT_MAD_K,
    DEFAULT_QUANTIZATION_MODE,
    LEGACY_RAW_RF,
    PROJECT_ROOT,
    protected_target,
)
from .core.purify import (
    INT32_LOW8_QUANTIZATION_MODE,
    MOD16_WRAP_QUANTIZATION_MODE,
    _series_mad_clip,
    first_difference,
    purify_payload,
    remove_dc,
)
from .pipeline import protected_hashes
from .sources.base import sha256_file
from .sources.psrfits import PSRFITSSource

SCHEMA = "lightyear-moment.entropy-assessment/v2"
NIST_MIN_SAMPLES = 1_000_000
BITS_PER_SYMBOL = 8
DEFAULT_NIST_BIN = Path(".cache/tools/SP800-90B_EntropyAssessment/cpp/ea_non_iid")
DEFAULT_NIST_REPO = Path(".cache/tools/SP800-90B_EntropyAssessment")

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

# Values from the historical v1 report (kept untouched).  They are embedded as
# a reference because v1 artifacts are not regenerated or modified by v2.
V1_REFERENCE = {
    "report": "reports/entropy_assessment.json (v1, not modified by v2)",
    "legacy_int16_clip": {
        "global_min_entropy_bits_per_symbol": 4.041051647757605,
        "global_min_entropy_bits_per_byte": 4.041051647757605,
        "h_original_bits_per_symbol": 4.041051647757605,
        "h_bitstring_bits_per_bit": 0.5992884823958242,
        "h_bitstring_scaled_to_8bit_symbol": 4.794307859166594,
        "limiting_estimator": "T-Tuple Test",
        "int16_saturation_count": 109440,
        "int16_saturation_fraction": 109440 / 4713650,
    },
    "unclipped_sensitivity": {
        "global_min_entropy_bits_per_symbol": 7.294468713639780,
        "global_min_entropy_bits_per_byte": 7.294468713639780,
        "h_original_bits_per_symbol": 7.669166393255575,
        "h_bitstring_bits_per_bit": 0.9118085892049725,
        "h_bitstring_scaled_to_8bit_symbol": 7.294468713639780,
        "limiting_estimator": "Compression Test (for bit strings only)",
    },
    "profile_actual_1024": {
        "status": "not_valid_insufficient_samples",
        "sample_count": 1024,
        "required_min_samples": NIST_MIN_SAMPLES,
    },
    "profile_periodic_control": {
        "global_min_entropy_bits_per_byte": 4.9388096197249564e-08,
        "limiting_estimator": "T-Tuple Test",
        "synthetic_control_note": "strictly periodic tiled profile; not physical profile entropy",
    },
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_default(obj: Any) -> Any:
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"not JSON serializable: {type(obj)!r}")


def _write_json(path: Path, payload: Any) -> None:
    if protected_target(path) is not None:
        raise ValueError(f"refusing to overwrite protected artifact: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _write_bytes_checked(path: Path, data: bytes) -> None:
    if protected_target(path) is not None:
        raise ValueError(f"refusing to overwrite protected artifact: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    if sha256_file(str(path)) != _sha256_bytes(data):
        raise RuntimeError(f"written file hash mismatch: {path}")


def _write_csv_checked(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    if protected_target(path) is not None:
        raise ValueError(f"refusing to overwrite protected artifact: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    os.replace(tmp, path)


def _purify_residual_values(
    blocks: list[np.ndarray], *, pols: int, channels: int, phase_bins: int,
    mad_k: float = DEFAULT_MAD_K,
) -> tuple[np.ndarray, int]:
    """Reproduce ``purify_payload``'s kept residual values as float64."""
    kept: list[np.ndarray] = []
    removed = 0
    expected = int(pols) * int(channels) * int(phase_bins)
    for block in blocks:
        arr = np.asarray(block, dtype=np.float64)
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


def byte_distribution(data: bytes) -> dict[str, Any]:
    """Descriptive 8-bit byte histogram (not an entropy assessment)."""
    arr = np.frombuffer(data, dtype=np.uint8)
    n = int(arr.size)
    counts = np.bincount(arr, minlength=256)
    nz = counts[counts > 0].astype(np.float64)
    p = nz / float(n) if n else np.empty(0, dtype=np.float64)
    shannon = float(-np.sum(p * np.log2(p))) if n else 0.0
    plugin_min = float(-np.log2(float(np.max(p)))) if n else 0.0
    c0 = int(counts[0])
    cff = int(counts[255])
    return {
        "size_bytes": n,
        "symbol_count": n,
        "symbol_bits": BITS_PER_SYMBOL,
        "alphabet_size": 256,
        "observed_unique_symbols": int(np.count_nonzero(counts)),
        "most_common_symbol": int(np.argmax(counts)) if n else None,
        "most_common_count": int(np.max(counts)) if n else 0,
        "most_common_fraction": float(np.max(counts) / n) if n else 0.0,
        "count_0x00": c0,
        "fraction_0x00": c0 / n if n else 0.0,
        "count_0xFF": cff,
        "fraction_0xFF": cff / n if n else 0.0,
        "count_0x00_0xFF_combined": c0 + cff,
        "fraction_0x00_0xFF_combined": (c0 + cff) / n if n else 0.0,
        "uniform_expected_fraction_per_symbol": 1.0 / 256.0,
        "excess_boundary_fraction_over_uniform": (
            (c0 + cff) / n - 2.0 / 256.0 if n else 0.0
        ),
        "empirical_shannon_entropy_bits_per_symbol_descriptive": shannon,
        "empirical_plugin_min_entropy_bits_per_symbol_descriptive": plugin_min,
        "symbol_histogram_counts": [int(x) for x in counts.tolist()],
    }


def compression_stats(data: bytes) -> dict[str, Any]:
    z = zlib.compress(data, 9)
    xz = lzma.compress(data, format=lzma.FORMAT_XZ, preset=9)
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
            "compressed_bytes": len(xz),
            "ratio": len(xz) / n if n else 0.0,
            "bits_per_symbol_if_naive": (8.0 * len(xz) / n) if n else 0.0,
        },
    }


def _legacy_int16_low8(purified: dict[str, Any]) -> tuple[bytes, int, int]:
    stats = purified["stats"]
    raw_i16 = purified["raw_bytes"]
    q16 = np.frombuffer(raw_i16, dtype="<i2")
    if q16.size != int(stats["kept_samples"]):
        raise RuntimeError("purified int16 byte count does not match kept_samples")
    low8 = (q16.astype(np.int32) & 0xFF).astype(np.uint8).tobytes()
    return low8, int(stats["quantization"]["saturated"]), int(q16.size)


def prepare_inputs(
    input_path: str | Path,
    out_dir: str | Path,
    *,
    mad_k: float = DEFAULT_MAD_K,
) -> dict[str, Any]:
    """Read real PSRFITS, verify residuals and write the v2 input files."""
    input_path = Path(input_path)
    out_dir = Path(out_dir)
    if protected_target(out_dir) is not None:
        raise ValueError(f"refusing to use protected directory: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    src = PSRFITSSource(str(input_path))
    md = src.inspect()
    if md.adapter != "psrfits":
        raise ValueError(f"expected PSRFITS source, got adapter={md.adapter!r}")
    if not (md.pols and md.channels and md.phase_bins):
        raise ValueError("PSRFITS metadata is missing pols/channels/phase_bins")

    blocks = [src.read_block(i) for i in range(md.n_blocks)]
    data = np.concatenate([np.asarray(b).ravel() for b in blocks])
    block_slices = [
        {"block_index": i, "n_samples_taken": int(np.asarray(b).size)}
        for i, b in enumerate(blocks)
    ]

    def _purify(mode: str, m16: str = "low8") -> dict[str, Any]:
        return purify_payload(
            data, adapter_name="psrfits", pols=md.pols, channels=md.channels,
            phase_bins=md.phase_bins, block_slices=block_slices,
            mad_k=float(mad_k), input_sample_dtype=str(md.sample_dtype),
            quantization_mode=mode, mod16_output=m16,
        )

    legacy = _purify("legacy_int16_clip")
    mod16_low8 = _purify(MOD16_WRAP_QUANTIZATION_MODE, "low8")
    int32_low8 = _purify(INT32_LOW8_QUANTIZATION_MODE, "low8")
    mod16_u16le = _purify(MOD16_WRAP_QUANTIZATION_MODE, "u16le")

    kept = int(legacy["stats"]["kept_samples"])
    if kept != int(mod16_low8["stats"]["kept_samples"]) or kept != int(int32_low8["stats"]["kept_samples"]):
        raise RuntimeError("kept sample counts differ across quantization modes")
    if len(mod16_low8["raw_bytes"]) != kept or len(int32_low8["raw_bytes"]) != kept:
        raise RuntimeError("low8 mode output length != kept_samples")
    if len(mod16_u16le["raw_bytes"]) != 2 * kept:
        raise RuntimeError("u16le mode output length != 2 * kept_samples")
    if mod16_low8["stats"]["quantization"]["clipped_count"] != 0:
        raise RuntimeError("mod16_wrap reported non-zero clipping")
    if int32_low8["stats"]["quantization"]["clipped_count"] != 0:
        raise RuntimeError("int32_diff_low8 reported non-zero clipping")

    legacy_clip_low8, old_sat, q16_count = _legacy_int16_low8(legacy)

    residuals, removed_check = _purify_residual_values(
        blocks, pols=md.pols, channels=md.channels,
        phase_bins=md.phase_bins, mad_k=float(mad_k),
    )
    if residuals.size != kept:
        raise RuntimeError(f"residual helper count {residuals.size} != kept {kept}")
    if removed_check != int(legacy["stats"]["outliers_removed"]):
        raise RuntimeError(
            f"residual helper outliers {removed_check} != legacy {legacy['stats']['outliers_removed']}")
    max_frac_error = float(np.max(np.abs(residuals - np.rint(residuals)))) if residuals.size else 0.0
    if max_frac_error > 1e-9:
        raise RuntimeError(f"residuals are not integer-valued (max error {max_frac_error})")
    r_clipped = np.clip(np.rint(residuals), -32768, 32767).astype("<i2").tobytes()
    if r_clipped != legacy["raw_bytes"]:
        raise RuntimeError("residual helper does not reproduce legacy purify_payload bytes")

    r_int = np.rint(residuals).astype(np.int64)
    unclipped_low8 = (r_int & 0xFF).astype(np.uint8).tobytes()
    mod16_bytes = bytes(mod16_low8["raw_bytes"])
    int32_bytes = bytes(int32_low8["raw_bytes"])
    u16le_bytes = bytes(mod16_u16le["raw_bytes"])
    if mod16_bytes != int32_bytes:
        raise RuntimeError("mod16_wrap low8 and int32_diff_low8 low8 unexpectedly differ")
    if mod16_bytes != unclipped_low8:
        raise RuntimeError("new low8 stream differs from exact residual mod 256")
    if legacy_clip_low8 == unclipped_low8:
        raise RuntimeError("legacy clipped stream unexpectedly equals unclipped stream on this source")

    paths = {
        "mod16_low8": out_dir / "entropy_v2_mod16_low8.bin",
        "int32_low8": out_dir / "entropy_v2_int32_low8.bin",
        "mod16_u16le": out_dir / "entropy_v2_mod16_u16le.bin",
    }
    _write_bytes_checked(paths["mod16_low8"], mod16_bytes)
    _write_bytes_checked(paths["int32_low8"], int32_bytes)
    _write_bytes_checked(paths["mod16_u16le"], u16le_bytes)

    old_desc = byte_distribution(legacy_clip_low8)
    mod16_desc = byte_distribution(mod16_bytes)
    int32_desc = byte_distribution(int32_bytes)
    u16_desc = byte_distribution(u16le_bytes)
    u16_low_desc = byte_distribution(u16le_bytes[0::2])
    u16_high_desc = byte_distribution(u16le_bytes[1::2])

    common_source = {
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
    }

    purification = {
        "function": "lightyear_moment.core.purify.purify_payload",
        "order": "per-series DC removal -> first difference along phase_bin -> per-series MAD(k=4.0) spike removal -> quantization",
        "mad_k": float(mad_k),
        "sigma_factor": 1.4826,
        "difference_axis": "phase_bin (last axis within each (pol, channel) row per SUBINT)",
        "detrend_linear": False,
        "layout": "PSRFITS DATA payload reshaped as (pol, channel, phase_bin) per SUBINT",
        "raw_payload_samples": int(data.size),
        "kept_samples": kept,
        "outliers_removed": int(legacy["stats"]["outliers_removed"]),
        "difference_boundary_or_unused_samples": int(legacy["stats"]["difference_boundary_or_unused_samples"]),
        "residual_max_abs_fractional_error": max_frac_error,
        "residual_helper_matches_legacy_int16_bytes": True,
        "legacy_stats": legacy["stats"],
        "mod16_low8_stats": mod16_low8["stats"],
        "int32_low8_stats": int32_low8["stats"],
        "mod16_u16le_stats": mod16_u16le["stats"],
    }

    historical_baseline = {
        "definition": "legacy_int16_clip low-byte stream recomputed in memory; not written to disk and no v1 artifact overwritten",
        "legacy_low8_size_bytes": len(legacy_clip_low8),
        "legacy_low8_sha256": _sha256_bytes(legacy_clip_low8),
        "legacy_low8_symbol_count": len(legacy_clip_low8),
        "legacy_low8_matches_v1_expected_sha256_prefix": _sha256_bytes(legacy_clip_low8).startswith("89575bee3f16f050"),
        "legacy_unclipped_low8_sha256": _sha256_bytes(unclipped_low8),
        "legacy_unclipped_low8_matches_v1_expected_sha256_prefix": _sha256_bytes(unclipped_low8).startswith("c833660470382f5d"),
        "int16_kept_samples": q16_count,
        "int16_saturation_count": old_sat,
        "int16_saturation_fraction": old_sat / float(q16_count) if q16_count else 0.0,
        "legacy_quantization_stats": legacy["stats"]["quantization"],
        "byte_distribution": old_desc,
    }

    inputs = {
        "mod16_low8": {
            "path": str(paths["mod16_low8"]),
            "size_bytes": len(mod16_bytes),
            "sha256": _sha256_bytes(mod16_bytes),
            "symbol_count": len(mod16_bytes),
            "symbol_bits": BITS_PER_SYMBOL,
            "mode": "mod16_wrap",
            "mod16_output": "low8",
            "sha256_equals_int32_low8": mod16_bytes == int32_bytes,
            "sha256_equals_legacy_unclipped_sensitivity": mod16_bytes == unclipped_low8,
            "quantization": mod16_low8["stats"]["quantization"],
            "byte_distribution": mod16_desc,
        },
        "int32_low8": {
            "path": str(paths["int32_low8"]),
            "size_bytes": len(int32_bytes),
            "sha256": _sha256_bytes(int32_bytes),
            "symbol_count": len(int32_bytes),
            "symbol_bits": BITS_PER_SYMBOL,
            "mode": "int32_diff_low8",
            "sha256_equals_mod16_low8": int32_bytes == mod16_bytes,
            "quantization": int32_low8["stats"]["quantization"],
            "byte_distribution": int32_desc,
        },
        "mod16_u16le": {
            "path": str(paths["mod16_u16le"]),
            "size_bytes": len(u16le_bytes),
            "sha256": _sha256_bytes(u16le_bytes),
            "symbol_count": len(u16le_bytes),
            "symbol_bits": BITS_PER_SYMBOL,
            "mode": "mod16_wrap",
            "mod16_output": "u16le",
            "bytes_per_residual": 2,
            "note": "full little-endian uint16 wrapped residuals; low byte at even offsets, high byte at odd offsets",
            "quantization": mod16_u16le["stats"]["quantization"],
            "byte_distribution": u16_desc,
            "low_byte_distribution": u16_low_desc,
            "high_byte_distribution": u16_high_desc,
        },
    }

    return {
        "source": common_source,
        "purification": purification,
        "historical_baseline": historical_baseline,
        "inputs": inputs,
        "_paths": paths,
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
    timeout: float = 3600.0,
) -> tuple[list[str], dict[str, Any]]:
    """Run official ``ea_non_iid -i -vv -o JSON`` and return command + raw JSON."""
    nist_bin = Path(nist_bin)
    data_path = Path(data_path)
    json_path = Path(json_path)
    log_path = Path(log_path)
    if not nist_bin.exists():
        raise FileNotFoundError(f"NIST ea_non_iid binary not found: {nist_bin}")
    if protected_target(json_path) is not None or protected_target(log_path) is not None:
        raise ValueError("refusing to write protected NIST output path")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if data_path.stat().st_size < NIST_MIN_SAMPLES:
        raise ValueError(
            f"input {data_path} has {data_path.stat().st_size} bytes, below SP 800-90B minimum {NIST_MIN_SAMPLES}")

    cmd = [str(nist_bin), "-i", "-vv", "-o", str(json_path), str(data_path), str(int(bits_per_symbol))]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    log_text = proc.stdout
    if proc.stderr:
        log_text += "\n[stderr]\n" + proc.stderr
    log_path.write_text(log_text, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(
            f"NIST ea_non_iid failed (exit {proc.returncode}); see {log_path}\n"
            + log_text[-1500:]
        )
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if int(raw.get("errorLevel", 0)) != 0:
        raise RuntimeError(f"NIST ea_non_iid reported errorLevel={raw.get('errorLevel')}: {raw.get('errorMsg')}")
    return cmd, raw


def _tool_metadata(nist_bin: Path, nist_repo: Path, selftest_note: Optional[str] = None) -> dict[str, Any]:
    commit = None
    if (nist_repo / ".git").exists():
        try:
            commit = subprocess.check_output(
                ["git", "-C", str(nist_repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            commit = None
    return {
        "name": "usnistgov/SP800-90B_EntropyAssessment",
        "official_repo": "https://github.com/usnistgov/SP800-90B_EntropyAssessment",
        "repo_commit": commit,
        "binary": str(nist_bin),
        "binary_sha256": sha256_file(str(nist_bin)),
        "tool_version_from_json": "1.1.8",
        "selftest": selftest_note,
        "reference": "NIST SP 800-90B, Section 6.3 non-IID estimators",
    }


def run_assessment(
    input_path: str | Path,
    out_dir: str | Path,
    report_path: str | Path,
    *,
    nist_bin: str | Path,
    nist_repo: str | Path = DEFAULT_NIST_REPO,
    mad_k: float = DEFAULT_MAD_K,
    selftest_note: Optional[str] = None,
    timeout: float = 3600.0,
) -> dict[str, Any]:
    """Prepare inputs, run NIST on all three streams, and write the v2 report."""
    input_path = Path(input_path)
    out_dir = Path(out_dir)
    report_path = Path(report_path)
    nist_bin = Path(nist_bin)
    nist_repo = Path(nist_repo)
    if protected_target(report_path) is not None:
        raise ValueError(f"refusing to overwrite protected report: {report_path}")

    prepared = prepare_inputs(input_path, out_dir, mad_k=mad_k)
    paths = prepared.pop("_paths")
    inputs = prepared["inputs"]

    raw_dir = out_dir / "nist_raw"
    nist_runs: dict[str, Any] = {}
    tool = _tool_metadata(nist_bin, nist_repo, selftest_note)
    actual_version = "1.1.8"
    for key in ("mod16_low8", "int32_low8", "mod16_u16le"):
        label = key
        data_path = paths[key]
        json_path = raw_dir / f"{label}_full.json"
        log_path = raw_dir / f"{label}_full.log"
        cmd, raw = run_ea_non_iid(
            nist_bin, data_path, json_path=json_path, log_path=log_path, timeout=timeout)
        if isinstance(raw, dict) and raw.get("toolVersion"):
            actual_version = str(raw["toolVersion"])
        summary = parse_nist_non_iid(raw)
        nist_runs[key] = {
            "input_path": str(data_path),
            "input_size_bytes": data_path.stat().st_size,
            "input_sha256": sha256_file(str(data_path)),
            "command": cmd,
            "raw_json_path": str(json_path),
            "raw_json_sha256": sha256_file(str(json_path)),
            "log_path": str(log_path),
            "log_sha256": sha256_file(str(log_path)),
            "summary": summary,
            "raw_json": raw,
        }
    tool["tool_version_from_json"] = actual_version

    # Compression cross-checks: legacy clipped memory baseline + all new streams.
    # Reconstruct the v1 legacy low8 stream in memory only for comparison; it is
    # never written to disk by v2.
    src = PSRFITSSource(str(input_path))
    md = src.inspect()
    blocks = [src.read_block(i) for i in range(md.n_blocks)]
    data = np.concatenate([np.asarray(b).ravel() for b in blocks])
    block_slices = [
        {"block_index": i, "n_samples_taken": int(np.asarray(b).size)}
        for i, b in enumerate(blocks)
    ]
    legacy_p = purify_payload(
        data, adapter_name="psrfits", pols=md.pols, channels=md.channels,
        phase_bins=md.phase_bins, block_slices=block_slices,
        mad_k=float(mad_k), input_sample_dtype=str(md.sample_dtype),
        quantization_mode=DEFAULT_QUANTIZATION_MODE,
    )
    legacy_clip_low8, _, _ = _legacy_int16_low8(legacy_p)

    comp = {
        "legacy_int16_clip_low8": compression_stats(legacy_clip_low8),
        "mod16_low8": compression_stats(paths["mod16_low8"].read_bytes()),
        "int32_low8": compression_stats(paths["int32_low8"].read_bytes()),
        "mod16_u16le": compression_stats(paths["mod16_u16le"].read_bytes()),
    }

    old_dist = prepared["historical_baseline"]["byte_distribution"]
    new_dist = inputs["mod16_low8"]["byte_distribution"]
    byte_comparison = {
        "denominator": "one 8-bit symbol per kept residual (N = 4,713,650 for low8 streams)",
        "legacy_int16_clip_low8": {
            "symbol_count": old_dist["symbol_count"],
            "fraction_0x00": old_dist["fraction_0x00"],
            "fraction_0xFF": old_dist["fraction_0xFF"],
            "fraction_0x00_0xFF_combined": old_dist["fraction_0x00_0xFF_combined"],
        },
        "mod16_low8": {
            "symbol_count": new_dist["symbol_count"],
            "fraction_0x00": new_dist["fraction_0x00"],
            "fraction_0xFF": new_dist["fraction_0xFF"],
            "fraction_0x00_0xFF_combined": new_dist["fraction_0x00_0xFF_combined"],
        },
        "int32_low8": {
            "symbol_count": inputs["int32_low8"]["byte_distribution"]["symbol_count"],
            "fraction_0x00": inputs["int32_low8"]["byte_distribution"]["fraction_0x00"],
            "fraction_0xFF": inputs["int32_low8"]["byte_distribution"]["fraction_0xFF"],
            "fraction_0x00_0xFF_combined": inputs["int32_low8"]["byte_distribution"]["fraction_0x00_0xFF_combined"],
        },
        "boundary_excess_reduction_percentage_points": (
            old_dist["fraction_0x00_0xFF_combined"] - new_dist["fraction_0x00_0xFF_combined"]
        ) * 100.0,
        "int16_saturation_fraction_percentage": prepared["historical_baseline"]["int16_saturation_fraction"] * 100.0,
        "uniform_expected_boundary_fraction_combined": 2.0 / 256.0,
    }

    # Comparison table including v1 reference values.
    mod16_summary = nist_runs["mod16_low8"]["summary"]
    int32_summary = nist_runs["int32_low8"]["summary"]
    u16_summary = nist_runs["mod16_u16le"]["summary"]
    comparison_rows = [
        {
            "name": "legacy_int16_clip (v1 reference)",
            "mode": "legacy_int16_clip",
            "stream": "low 8 bits of clipped int16 residuals",
            "symbol_count": 4713650,
            "clipped_count": V1_REFERENCE["legacy_int16_clip"]["int16_saturation_count"],
            "clipping_fraction": V1_REFERENCE["legacy_int16_clip"]["int16_saturation_fraction"],
            "global_min_entropy_bits_per_symbol": V1_REFERENCE["legacy_int16_clip"]["global_min_entropy_bits_per_symbol"],
            "global_min_entropy_bits_per_byte": V1_REFERENCE["legacy_int16_clip"]["global_min_entropy_bits_per_byte"],
            "limiting_estimator": V1_REFERENCE["legacy_int16_clip"]["limiting_estimator"],
            "source": "historical v1 report (untouched)",
        },
        {
            "name": "legacy_unclipped_sensitivity (v1 reference)",
            "mode": "legacy_unclipped_mod256",
            "stream": "exact integer residual mod 256, no clipping",
            "symbol_count": 4713650,
            "clipped_count": 0,
            "clipping_fraction": 0.0,
            "global_min_entropy_bits_per_symbol": V1_REFERENCE["unclipped_sensitivity"]["global_min_entropy_bits_per_symbol"],
            "global_min_entropy_bits_per_byte": V1_REFERENCE["unclipped_sensitivity"]["global_min_entropy_bits_per_byte"],
            "limiting_estimator": V1_REFERENCE["unclipped_sensitivity"]["limiting_estimator"],
            "source": "historical v1 report (untouched)",
        },
        {
            "name": "v2_mod16_wrap_low8",
            "mode": "mod16_wrap",
            "stream": "uint16 modulo-65536 wrapped residual low byte (1 byte/residual)",
            "symbol_count": inputs["mod16_low8"]["symbol_count"],
            "clipped_count": inputs["mod16_low8"]["quantization"]["clipped_count"],
            "clipping_fraction": 0.0,
            "global_min_entropy_bits_per_symbol": mod16_summary["global_min_entropy_bits_per_symbol"],
            "global_min_entropy_bits_per_byte": mod16_summary["global_min_entropy_bits_per_byte"],
            "limiting_estimator": mod16_summary["limiting_estimator"],
            "source": "v2 official NIST run",
        },
        {
            "name": "v2_int32_diff_low8",
            "mode": "int32_diff_low8",
            "stream": "int32 rounded residual low byte (1 byte/residual)",
            "symbol_count": inputs["int32_low8"]["symbol_count"],
            "clipped_count": inputs["int32_low8"]["quantization"]["clipped_count"],
            "clipping_fraction": 0.0,
            "global_min_entropy_bits_per_symbol": int32_summary["global_min_entropy_bits_per_symbol"],
            "global_min_entropy_bits_per_byte": int32_summary["global_min_entropy_bits_per_byte"],
            "limiting_estimator": int32_summary["limiting_estimator"],
            "source": "v2 official NIST run",
        },
        {
            "name": "v2_mod16_wrap_u16le",
            "mode": "mod16_wrap",
            "stream": "full little-endian uint16 wrapped residual bytes (2 bytes/residual)",
            "symbol_count": inputs["mod16_u16le"]["symbol_count"],
            "clipped_count": inputs["mod16_u16le"]["quantization"]["clipped_count"],
            "clipping_fraction": 0.0,
            "global_min_entropy_bits_per_symbol": u16_summary["global_min_entropy_bits_per_symbol"],
            "global_min_entropy_bits_per_byte": u16_summary["global_min_entropy_bits_per_byte"],
            "limiting_estimator": u16_summary["limiting_estimator"],
            "source": "v2 official NIST run",
        },
    ]

    protected = protected_hashes()
    all_unchanged = bool(all(v["unchanged"] for v in protected.values()))

    report = {
        "schema": SCHEMA,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": prepared["source"],
        "purification": prepared["purification"],
        "historical_baseline": prepared["historical_baseline"],
        "v1_reference": V1_REFERENCE,
        "inputs": inputs,
        "nist_sp800_90b": {
            "tool": tool,
            "assessed_object": "folded PSRFITS observation-count first-difference residuals after MAD clipping, not unfolded baseband IQ or raw telescope voltages",
            "runs": nist_runs,
        },
        "comparison": {
            "rows": comparison_rows,
            "notes": [
                "For the same rounded integer residuals, mod16_wrap low8 and int32_diff_low8 are mathematically identical (residual mod 256), so their two files and NIST estimates are expected to be identical.",
                "mod16_wrap u16le is an additional distinct 2-byte-per-residual stream; SP 800-90B still assesses 8-bit symbols, not independent 16-bit words.",
                "v1 legacy_int16_clip and unclipped sensitivity numbers are quoted from the untouched historical v1 report; v2 reruns three streams locally.",
            ],
        },
        "byte_distribution": byte_comparison,
        "compression": comp,
        "historical_files": {
            "protected_artifacts": {
                "checked": protected,
                "all_unchanged": all_unchanged,
            },
            "prior_v1_artifacts": {
                "note": "v1 entropy_assessment/ and reports/entropy_assessment.json exist in the cloud working copy and were not modified by this local run; new v2 outputs use new paths only.",
            },
        },
        "honesty_boundaries": [
            "This is a statistical SP 800-90B Section 6.3 non-IID min-entropy estimate for a derived residual symbol stream under explicit preprocessing and quantization assumptions; it is not a physical entropy absolute lower bound, not a proof of unpredictability, and not evidence of cosmic independence.",
            "The assessed data are folded PSRFITS observation counts after per-series DC removal, first difference along phase_bin, and per-series MAD(k=4.0) spike clipping; they are not unfolded baseband IQ, raw telescope voltages, or timing residuals.",
            "The residual stream concatenates polarization products, frequency channels and SUBINTs (with MAD clipping removing samples), so it is a constructed nonstationary stream rather than one homogeneous physical noise source.",
            "Removing int16 saturation clipping eliminates a quantization bias in the derived byte stream; it does not increase physical entropy, and whitening/output uniformity is outside this assessment.",
            "mod16_wrap low8 and int32_diff_low8 are mathematically identical for integer-valued residuals; only mod16_wrap u16le adds a distinct full-word byte stream, whose two bytes are not independent symbols.",
            "Compression ratios are descriptive cross-checks only, not min-entropy bounds.",
            "No private salts, internal seeds or complete raw payload contents are included in this report; only hashes, counts, ranges, histograms and statistical summaries are reported.",
        ],
    }

    _write_json(report_path, report)

    # CSV summaries for easy inspection.
    csv_rows = []
    for ds in (("legacy_int16_clip_low8", old_dist),
               ("mod16_wrap_low8", new_dist),
               ("int32_diff_low8", inputs["int32_low8"]["byte_distribution"]),
               ("mod16_u16le_full_bytes", inputs["mod16_u16le"]["byte_distribution"])):
        name, d = ds
        csv_rows.append([
            name, d["symbol_count"], d["count_0x00"], d["fraction_0x00"],
            d["count_0xFF"], d["fraction_0xFF"], d["fraction_0x00_0xFF_combined"],
            d["uniform_expected_fraction_per_symbol"],
        ])
    _write_csv_checked(
        out_dir / "byte_distribution_comparison.csv",
        ["dataset", "symbol_count", "count_0x00", "fraction_0x00", "count_0xFF",
         "fraction_0xFF", "fraction_0x00_0xFF_combined", "uniform_expected_fraction_per_symbol"],
        csv_rows,
    )
    est_rows = []
    for run_key, summary in (("mod16_low8", mod16_summary), ("int32_low8", int32_summary),
                             ("mod16_u16le", u16_summary)):
        for e in summary["estimators"]:
            est_rows.append([
                run_key, e["estimator"], e["literal_symbol_min_entropy_bits_per_symbol"],
                e["bitstring_min_entropy_bits_per_bit"],
                e["bitstring_scaled_to_8bit_symbol_estimate"],
                e["min_per_symbol_candidate"],
            ])
    _write_csv_checked(
        out_dir / "estimator_summary.csv",
        ["run", "estimator", "literal_symbol_bits_per_symbol",
         "bitstring_bits_per_bit", "bitstring_scaled_to_8bit_symbol",
         "min_per_symbol_candidate"],
        est_rows,
    )

    # Terminal summary requested by the task.
    print(f"NIST tool: {tool['name']} version={tool['tool_version_from_json']} commit={tool['repo_commit']}")
    print(f"input: {input_path} kept_samples={prepared['purification']['kept_samples']} "
          f"outliers_removed={prepared['purification']['outliers_removed']}")
    print(f"legacy_int16_clip: clipped={prepared['historical_baseline']['int16_saturation_count']} "
          f"({prepared['historical_baseline']['int16_saturation_fraction']*100:.4f}%), "
          f"0x00={old_dist['fraction_0x00']*100:.4f}%, 0xFF={old_dist['fraction_0xFF']*100:.4f}%, "
          f"combined={old_dist['fraction_0x00_0xFF_combined']*100:.4f}%")
    print(f"mod16_wrap low8: clipped=0, 0x00={new_dist['fraction_0x00']*100:.4f}%, "
          f"0xFF={new_dist['fraction_0xFF']*100:.4f}%, combined={new_dist['fraction_0x00_0xFF_combined']*100:.4f}%")
    print(f"int32_diff_low8: clipped=0, identical_to_mod16_low8={inputs['mod16_low8']['sha256_equals_int32_low8']}")
    for key in ("mod16_low8", "int32_low8", "mod16_u16le"):
        s = nist_runs[key]["summary"]
        print(f"{key}: global_min={s['global_min_entropy_bits_per_byte']:.15f} bits/symbol "
              f"(= bits/byte), limiting={s['limiting_estimator']}, "
              f"H_original={s['h_original_bits_per_symbol']:.15f}, "
              f"H_bitstring={s['h_bitstring_bits_per_bit']:.15f} bits/bit")
    for key, c in comp.items():
        print(f"compression[{key}]: zlib ratio={c['zlib']['ratio']:.9f} ({c['zlib']['compressed_bytes']} B), "
              f"lzma ratio={c['lzma']['ratio']:.9f} ({c['lzma']['compressed_bytes']} B)")
    print(f"protected_artifacts.all_unchanged={all_unchanged}")
    print(f"report: {report_path}")
    print(
        "conclusion: non-clipping quantization eliminates the observed int16 saturation boundary pile-up "
        f"(0x00+0xFF {old_dist['fraction_0x00_0xFF_combined']*100:.4f}% -> {new_dist['fraction_0x00_0xFF_combined']*100:.4f}%), "
        f"and the conservative minimum entropy rises from {V1_REFERENCE['legacy_int16_clip']['global_min_entropy_bits_per_byte']:.6f} "
        f"to {mod16_summary['global_min_entropy_bits_per_byte']:.6f} bits/byte, matching the v1 unclipped sensitivity value "
        f"({V1_REFERENCE['unclipped_sensitivity']['global_min_entropy_bits_per_byte']:.6f}); extra mod16 u16le yields "
        f"{u16_summary['global_min_entropy_bits_per_byte']:.6f} bits/byte."
    )
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m lightyear_moment.entropy_assessment_v2",
        description="Lossless quantization + SP 800-90B non-IID reassessment for PSRFITS residuals",
    )
    p.add_argument("--input", default=str(LEGACY_RAW_RF), help="real PSRFITS source file")
    p.add_argument("--out-dir", default="entropy_assessment_v2", help="new output directory (never v1 paths)")
    p.add_argument("--report", default="reports/entropy_assessment_v2.json", help="new v2 report JSON")
    p.add_argument("--nist-bin", default=str(DEFAULT_NIST_BIN), help="compiled ea_non_iid binary path")
    p.add_argument("--nist-repo", default=str(DEFAULT_NIST_REPO), help="NIST repository path for commit metadata")
    p.add_argument("--mad-k", type=float, default=DEFAULT_MAD_K)
    p.add_argument("--timeout", type=float, default=3600.0, help="per-stream NIST timeout seconds")
    p.add_argument("--selftest-note", default=None, help="optional selftest evidence string")
    p.add_argument("--prepare-only", action="store_true", help="only generate inputs and print summary; skip NIST")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.prepare_only:
        prepared = prepare_inputs(args.input, args.out_dir, mad_k=args.mad_k)
        print(json.dumps(prepared, ensure_ascii=False, indent=2, default=_json_default))
        return 0
    run_assessment(
        args.input, args.out_dir, args.report,
        nist_bin=args.nist_bin, nist_repo=args.nist_repo,
        mad_k=args.mad_k, selftest_note=args.selftest_note, timeout=args.timeout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())