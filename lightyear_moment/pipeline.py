"""Stage-2 generation pipeline: real raw source -> purification -> multi-source
fusion -> cryptographic whitening -> unbiased mapping -> output + JSON report.

Security notes
--------------
* Private salt is generated with ``os.urandom(32)`` inside the whitening call
  and kept only in memory.  It is never returned to callers, written to output
  files/reports, or printed.
* Reports contain statistics, hashes, windows and provenance mappings only -- no
  raw observation samples, no purified bytes, no salt, no internal seed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import __version__
from .config import (
    DEFAULT_CSPRNG_SEED_MAX_SAMPLES, DEFAULT_CSPRNG_SEED_MIN_SAMPLES,
    DEFAULT_MERGE_BLOCK_BYTES, DEFAULT_WHITEN_MARGIN_BYTES, DOMAIN_LABEL_NOTE,
    OUTPUTS_DIR, PROJECT_ROOT, PROTECTED_ARTIFACTS, REPORTS_DIR,
    STAGE2_CSPRNG_INFO, STAGE2_WHITEN_DOMAIN, ensure_output_writable,
)
from .core.map_digits import (
    _range_geometry, format_values, generate_decimal_digits, generate_dice, generate_range,
)
from .core.purify import purify_chunk
from .core.whiten import csprng_expand_whiten, sha256_counter_whiten_v2
from .sources import open_source
from .sources.base import SourceError, mjd_to_iso, sha256_file
from .sources.merge import FusionError, SourceEntropy, merge_entropy
from .streaming import StreamingError, generate_entropy_streaming, streaming_eligibility
from .timeaxis.slicer import SliceError, SliceSpec, slice_source

try:  # scipy is available in the target environment; keep a clear fallback.
    from scipy.stats import chi2 as _scipy_chi2
except Exception:  # pragma: no cover
    _scipy_chi2 = None


class GenerateError(RuntimeError):
    """Raised when truthful generation cannot be completed as requested."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def protected_hashes() -> dict:
    out = {}
    for rel, expected in PROTECTED_ARTIFACTS.items():
        p = PROJECT_ROOT / rel
        actual = sha256_file(str(p)) if p.exists() else None
        out[rel] = {
            "expected_sha256": expected,
            "actual_sha256": actual,
            "unchanged": bool(actual == expected),
        }
    return out


def _resolve_source_paths(sources: Optional[list[str]], source_dir: Optional[str]) -> list[str]:
    raw: list[str] = []
    if sources:
        raw.extend(os.fspath(s) for s in sources)
    if source_dir:
        d = Path(source_dir)
        if not d.is_dir():
            raise GenerateError(f"--source-dir is not a directory: {source_dir}")
        for p in sorted(d.iterdir(), key=lambda x: x.name):
            if not p.is_file():
                continue
            name = p.name.lower()
            if name.endswith((".rf", ".fits", ".fit", ".fil", ".sigmf-data")):
                raw.append(str(p))
            elif name.endswith(".sigmf-meta"):
                # only include a .sigmf-meta if its matching .sigmf-data is absent
                if not p.with_name(p.name[:-len(".sigmf-meta")] + ".sigmf-data").exists():
                    raw.append(str(p))
    seen = set()
    out = []
    for p in raw:
        ap = os.path.abspath(p)
        if ap not in seen:
            seen.add(ap)
            out.append(ap)
    if not out:
        raise GenerateError(
            "no raw observation sources specified (use --sources ... or --source-dir DIR); "
            "refusing to fabricate data")
    return out


def _rounded(v: Optional[float]) -> Optional[float]:
    return round(float(v), 8) if v is not None else None


def _authenticity(path: str, md, provenance: Optional[dict]) -> dict:
    target = str(getattr(md, "target", ""))
    if provenance:
        return {
            "classification": "real_public_observation_with_archive_provenance",
            "archive": provenance.get("archive"),
            "collection": provenance.get("collection"),
            "dataObjectId": provenance.get("dataObjectId"),
            "landing_url": provenance.get("landing_url"),
        }
    norm = os.path.abspath(path).replace("\\", "/")
    if ("TEST_FIXTURE" in target.upper()) or ("/tmp/" in norm) or ("/temp/" in norm):
        return {
            "classification": "synthetic_parser_fixture_NOT_real_observation",
            "note": "Header/payload fixture used only to exercise a parser code path; not real telescope data.",
        }
    if "/data_raw/" in norm or "/data/downloads/" in norm:
        return {
            "classification": "real_observation_file_in_project_raw_storage",
            "note": "Raw observation file stored under project raw data directory; file SHA-256 recorded.",
        }
    return {
        "classification": "parsed_raw_observation_file_origin_not_independently_archived",
        "note": "Adapter verified raw format header; no external archive provenance sidecar was present.",
    }


def _slice_summary_for_report(s: dict) -> dict:
    keep_keys = [
        "source_id", "request", "requested_start_utc", "requested_start_mjd",
        "requested_end_utc", "requested_end_mjd", "actual_start_utc", "actual_start_mjd",
        "actual_end_utc", "actual_end_mjd", "actual_duration_seconds",
        "subint_index_range", "block_indices", "block_slices", "n_blocks_selected",
        "n_raw_samples", "n_raw_bytes", "sample_dtype", "phase_extrapolated",
        "time_selection", "time_end_approximate", "extrapolation_note",
    ]
    return {k: s.get(k) for k in keep_keys if k in s}


def _required_whitened_bytes(total_symbols: int, low: int, high: int,
                             margin_bytes: int = DEFAULT_WHITEN_MARGIN_BYTES) -> dict:
    a, k_draw, limit = _range_geometry(low, high)
    unit = 256 ** k_draw
    acceptance = limit / float(unit)
    expected_bytes = (total_symbols * k_draw) / acceptance
    whiten_target = int(math.ceil(expected_bytes)) + int(margin_bytes)
    n_blocks = int(math.ceil(whiten_target / 32))
    whiten_output_bytes = n_blocks * 32
    merged_raw_needed = n_blocks * 64
    return {
        "alphabet_size": a,
        "bytes_per_draw": k_draw,
        "accept_limit": limit,
        "acceptance_rate_theory": acceptance,
        "expected_bytes_for_symbols": int(math.ceil(expected_bytes)),
        "whiten_margin_bytes": int(margin_bytes),
        "whiten_output_bytes_target": whiten_target,
        "whiten_blocks": n_blocks,
        "whiten_output_bytes": whiten_output_bytes,
        "merged_raw_bytes_needed": merged_raw_needed,
    }


def _round_up(x: int, m: int) -> int:
    return ((int(x) + m - 1) // m) * m


def _per_source_budget(mode: str, merged_raw_needed: int, n_sources: int,
                       block_size: int) -> int:
    if mode in ("sequential", "interleave"):
        return _round_up(int(math.ceil(merged_raw_needed / float(n_sources))), block_size)
    if mode == "hash_mix":
        n_mix_blocks = int(math.ceil(merged_raw_needed / 32.0))
        return n_mix_blocks * block_size
    raise GenerateError(f"unknown merge mode: {mode}")


def _max_symbols_bound_from_fused_bytes(fused_capacity_bytes: int, low: int, high: int) -> int:
    """Theoretical upper bound of accepted symbols from a fused-byte capacity."""
    a, k_draw, limit = _range_geometry(low, high)
    acceptance = limit / float(256 ** k_draw)
    whiten_bytes = (int(fused_capacity_bytes) // 64) * 32
    return int(math.floor(whiten_bytes * acceptance / k_draw))


def _fused_capacity_bound(lengths: list[int], mode: str, block_size: int) -> int:
    if not lengths:
        return 0
    if mode in ("sequential", "interleave"):
        return sum(int(x) for x in lengths)
    blocks = min(int(x) // int(block_size) for x in lengths)
    return blocks * 32


def _load_provenance(path: str) -> Optional[dict]:
    prov_path = path + ".provenance.json"
    if os.path.exists(prov_path):
        try:
            with open(prov_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _prepare_sources(paths: list[str]) -> list[dict]:
    prepared = []
    for i, path in enumerate(paths, 1):
        try:
            src = open_source(path)
            md = src.inspect()
        except Exception as exc:
            raise GenerateError(f"failed to parse raw source {path}: {type(exc).__name__}: {exc}") from exc
        prov = _load_provenance(path)
        prepared.append({
            "entry_id": f"S{i}",
            "path": os.path.abspath(path),
            "adapter_obj": src,
            "metadata": md,
            "provenance": prov,
            "authenticity": _authenticity(path, md, prov),
        })
    return prepared


def _slice_and_purify(src, md, spec: SliceSpec, mad_k: float) -> tuple[dict, dict]:
    res = slice_source(src, spec)
    pur = purify_chunk(res.chunk, md, adapter_name=md.adapter, mad_k=mad_k)
    return res.summary, pur


def _make_source_entropy(entry: dict, slice_summary: dict, pur: dict, raw_bytes: bytes) -> SourceEntropy:
    md = entry["metadata"]
    return SourceEntropy(
        entry_id=entry["entry_id"],
        path=entry["path"],
        source_id=md.source_id,
        source_file_sha256=md.sha256,
        target=md.target,
        telescope=md.telescope,
        slice_start_utc=slice_summary["actual_start_utc"],
        slice_end_utc=slice_summary["actual_end_utc"],
        slice_start_mjd=slice_summary["actual_start_mjd"],
        slice_end_mjd=slice_summary["actual_end_mjd"],
        block_indices=list(slice_summary["block_indices"]),
        phase_extrapolated=bool(slice_summary.get("phase_extrapolated", False)),
        time_end_approximate=bool(slice_summary.get("time_end_approximate", False)),
        raw_bytes=raw_bytes,
        purify_stats=pur["stats"],
    )


def _compute_statistics(values: np.ndarray, out_format: str, low: int, high: int) -> dict:
    arr = np.asarray(values, dtype=np.int64)
    n = int(arr.size)
    categories = list(range(low, high + 1))
    counts = {str(c): int(np.count_nonzero(arr == c)) for c in categories}
    expected = n / float(len(categories))
    stat = float(sum((int(np.count_nonzero(arr == c)) - expected) ** 2 / expected
                     for c in categories)) if expected > 0 else 0.0
    df = len(categories) - 1
    sparse = [c for c in categories if expected < 5]
    if df <= 0:
        stat, pval, critical = 0.0, 1.0, None
        note = "single-category output; no chi-square goodness-of-fit test"
    else:
        pval = float(_scipy_chi2.sf(stat, df)) if _scipy_chi2 is not None else None
        critical = float(_scipy_chi2.ppf(0.95, df)) if _scipy_chi2 is not None else None
        note = "Pearson chi-square goodness-of-fit against uniform distribution"
        if sparse:
            note += ("; WARNING: some expected cell counts < 5 -- chi-square approximation is only indicative; "
                     "consider merging sparse categories or increasing sample size")
    return {
        "n": n,
        "categories": len(categories),
        "frequencies": counts,
        "min_frequency": int(min(counts.values())) if counts else 0,
        "max_frequency": int(max(counts.values())) if counts else 0,
        "expected_per_category": expected,
        "chi_square": {
            "statistic": stat,
            "df": df,
            "p_value": pval,
            "critical_value_alpha_0.05": critical,
            "pass_at_0.05": (bool(pval is not None and pval >= 0.05) if pval is not None else None),
            "min_expected": expected,
            "sparse_cells_lt5": len(sparse),
            "note": note,
        },
    }


def _format_output_paths(out_path: Optional[str], report_path: Optional[str], *,
                         out_format: str, output_count: int) -> tuple[str, str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if out_path is None:
        out_path = str(OUTPUTS_DIR /
                       f"stage2_{out_format}_{output_count}_{stamp}.txt")
    if report_path is None:
        report_path = str(REPORTS_DIR /
                          f"stage2_{out_format}_{output_count}_{stamp}.json")
    return os.path.abspath(out_path), os.path.abspath(report_path)


# ---------------------------------------------------------------------------
# main generation entry point
# ---------------------------------------------------------------------------
def generate_entropy(
    paths: list[str],
    *,
    out_path: Optional[str] = None,
    report_path: Optional[str] = None,
    merge_mode: str = "sequential",
    merge_block_size: int = DEFAULT_MERGE_BLOCK_BYTES,
    start_time: Any = None,
    end_time: Any = None,
    data_length: Optional[int] = None,
    data_length_unit: str = "samples",
    duration_seconds: Optional[float] = None,
    output_digits: Optional[int] = None,
    out_format: str = "decimal",
    range_min: Optional[int] = None,
    range_max: Optional[int] = None,
    preserve_leading_zeros: bool = True,
    expand_mode: str = "direct_extract",
    take_from_index: int = 1,
    take_count: Optional[int] = None,
    layout: Optional[str] = None,
    mad_k: float = 4.0,
    allow_phase_extrapolation: bool = False,
    allow_protected_overwrite: bool = False,
    streaming: str = "auto",
    streaming_threshold_bytes: int = 64 * 1024 * 1024,
    stream_chunk_rows: int = 32,
) -> dict:
    """Run the full stage-2 pipeline and write output + JSON report.

    Exactly one output-size style must be selected: ``output_digits`` or
    ``take_count`` (with ``take_from_index`` 1-based).  End-control options
    ``end_time`` / ``data_length`` / ``duration_seconds`` / ``output_digits``
    are mutually exclusive; with ``take_count`` an explicit window (end_time,
    data_length or duration_seconds) may also be supplied.
    """
    before_protected = protected_hashes()
    if merge_mode not in ("sequential", "interleave", "hash_mix"):
        raise GenerateError("merge_mode must be sequential|interleave|hash_mix")
    if expand_mode not in ("direct_extract", "csprng_expand"):
        raise GenerateError("expand_mode must be direct_extract|csprng_expand")
    if out_format not in ("decimal", "dice", "range"):
        raise GenerateError("format must be decimal|dice|range")
    if streaming not in ("auto", "on", "off"):
        raise GenerateError("streaming must be auto|on|off")
    if int(stream_chunk_rows) <= 0:
        raise GenerateError("--stream-chunk-rows must be positive")
    if int(streaming_threshold_bytes) < 0:
        raise GenerateError("--streaming-threshold-bytes must be >= 0")
    if take_from_index < 1:
        raise GenerateError("--take-from-index is 1-based and must be >= 1")
    if take_count is not None and output_digits is not None:
        raise GenerateError("use --output-digits or --take-count, not both")
    if take_count is not None and take_count <= 0:
        raise GenerateError("--take-count must be positive")
    if take_count is None and output_digits is None:
        raise GenerateError("a target size is required: --output-digits N or --take-count M")
    output_count = int(take_count if take_count is not None else output_digits)
    total_symbols_needed = int(take_from_index - 1 + output_count)

    if out_format == "decimal":
        low, high = 0, 9
    elif out_format == "dice":
        low, high = 1, 6
    else:
        if range_min is None or range_max is None:
            raise GenerateError("range format requires --range-min and --range-max")
        low, high = int(range_min), int(range_max)
        if high < low:
            raise GenerateError("--range-min must be <= --range-max")
    if layout is None:
        layout = "space" if out_format == "range" and not (0 <= low <= high <= 9) else "continuous"
    if layout not in ("continuous", "space", "lines"):
        raise GenerateError("layout must be continuous|space|lines")

    explicit_ends = [end_time is not None, data_length is not None, duration_seconds is not None]
    if sum(explicit_ends) > 1:
        raise GenerateError("end controls are mutually exclusive: end_time / data_length / duration_seconds / output_digits")
    if output_digits is not None and sum(explicit_ends) > 0:
        raise GenerateError("--output-digits is an end control and is mutually exclusive with end_time/data_length/duration_seconds")
    explicit_window = any(explicit_ends)
    dynamic_allowed = (not explicit_window) and (expand_mode == "direct_extract")

    budget = _required_whitened_bytes(total_symbols_needed, low, high)
    n_sources = len(paths)
    if merge_mode in ("sequential", "interleave"):
        per_source_budget = _per_source_budget(merge_mode, budget["merged_raw_bytes_needed"], n_sources, merge_block_size)
        seed_budget_samples = 0
    else:
        per_source_budget = _per_source_budget(merge_mode, budget["merged_raw_bytes_needed"], n_sources, merge_block_size)
        seed_budget_samples = 0

    if expand_mode == "csprng_expand" and not explicit_window:
        seed_budget_samples = min(
            max(DEFAULT_CSPRNG_SEED_MIN_SAMPLES, total_symbols_needed),
            DEFAULT_CSPRNG_SEED_MAX_SAMPLES,
        )

    out_path, report_path = _format_output_paths(out_path, report_path,
                                                  out_format=out_format, output_count=output_count)
    try:
        ensure_output_writable(out_path, force=allow_protected_overwrite, label="output file")
        ensure_output_writable(report_path, force=allow_protected_overwrite, label="report file")
    except ValueError as exc:
        raise GenerateError(str(exc)) from exc
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    os.makedirs(os.path.dirname(report_path), exist_ok=True)

    prepared = _prepare_sources(paths)
    stream_reason = ""
    stream_eligible = False
    if len(prepared) == 1:
        stream_eligible, stream_reason = streaming_eligibility(
            prepared[0], expand_mode=expand_mode, merge_mode=merge_mode,
            n_sources=len(prepared), mode=streaming, threshold_bytes=int(streaming_threshold_bytes))
    else:
        stream_eligible = False
        stream_reason = f"streaming supports a single source, got {len(prepared)}"
    if streaming == "on" and not stream_eligible:
        raise GenerateError(f"--streaming on is not supported for this request: {stream_reason}")
    if stream_eligible:
        # Bounded-memory path for large single-source PSRFITS direct_extract.
        try:
            return generate_entropy_streaming(
                prepared, out_path=out_path, report_path=report_path,
                out_format=out_format, low=low, high=high, layout=layout,
                preserve_leading_zeros=preserve_leading_zeros,
                take_from_index=take_from_index, output_count=output_count,
                total_symbols_needed=total_symbols_needed, budget=budget,
                per_source_budget=per_source_budget, merge_block_size=merge_block_size,
                start_time=start_time, end_time=end_time, data_length=data_length,
                data_length_unit=data_length_unit, duration_seconds=duration_seconds,
                output_digits=output_digits, mad_k=mad_k,
                allow_phase_extrapolation=allow_phase_extrapolation,
                stream_mode=streaming, stream_reason=stream_reason,
                streaming_threshold_bytes=int(streaming_threshold_bytes),
                stream_chunk_rows=int(stream_chunk_rows),
                before_protected=before_protected)
        except StreamingError as exc:
            raise GenerateError(f"streaming generation failed: {exc}") from exc
    sliced_records: list[dict] = []
    source_entropies: list[SourceEntropy] = []
    purification_reports: list[dict] = []
    refill_reports: list[dict] = []

    for entry in prepared:
        src = entry["adapter_obj"]
        md = entry["metadata"]
        bytes_per_sample = max(1, int(src.bytes_per_sample))

        if expand_mode == "csprng_expand":
            # Seed-material slice: explicit window if given, otherwise a bounded prefix
            # sufficient to seed cryptographic expansion (not one raw byte per output byte).
            if explicit_window:
                spec = SliceSpec(start_time=start_time, end_time=end_time,
                                 data_length=data_length, data_length_unit=data_length_unit,
                                 duration_seconds=duration_seconds,
                                 allow_phase_extrapolation=allow_phase_extrapolation)
                try:
                    ssum, pur = _slice_and_purify(src, md, spec, mad_k)
                except (SliceError, SourceError, ValueError) as exc:
                    raise GenerateError(f"source {entry['entry_id']} ({md.target}) slicing/purification failed: {exc}") from exc
                refill_reports.append({
                    "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                    "dynamic_refill_triggered": False, "attempts": [],
                    "slice_policy": "explicit window for csprng_expand physical seed",
                    "initial_estimated_raw_samples": None, "final_raw_samples": int(ssum["n_raw_samples"]),
                })
            else:
                spec = SliceSpec(start_time=start_time, data_length=seed_budget_samples,
                                 data_length_unit="samples",
                                 allow_phase_extrapolation=allow_phase_extrapolation)
                try:
                    ssum, pur = _slice_and_purify(src, md, spec, mad_k)
                except SliceError as exc:
                    # Possibly start_time near end leaving fewer samples than seed budget: take all remaining.
                    try:
                        spec = SliceSpec(start_time=start_time,
                                         allow_phase_extrapolation=allow_phase_extrapolation)
                        ssum, pur = _slice_and_purify(src, md, spec, mad_k)
                    except Exception as exc2:
                        raise GenerateError(f"source {entry['entry_id']} ({md.target}) seed slice failed: {exc}; fallback: {exc2}") from exc2
                refill_reports.append({
                    "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                    "dynamic_refill_triggered": False, "attempts": [],
                    "slice_policy": ("bounded physical-seed slice from start_time for csprng_expand "
                                     "(seed_samples = min(max(4096, target_symbols), 262144))"),
                    "initial_estimated_raw_samples": int(seed_budget_samples),
                    "final_raw_samples": int(ssum["n_raw_samples"]),
                })
            if pur["usable_entropy_bytes"] <= 0:
                raise GenerateError(f"source {entry['entry_id']} ({md.target}) yielded zero purified entropy bytes")
            se = _make_source_entropy(entry, ssum, pur, pur["raw_bytes"])
            source_entropies.append(se)
            sliced_records.append(_slice_summary_for_report(ssum))
            purification_reports.append({
                "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                "source_target": md.target, "purified_usable_bytes": int(pur["usable_entropy_bytes"]),
                "bytes_reserved_for_fusion": int(pur["usable_entropy_bytes"]),
                "stats": pur["stats"],
            })
            continue

        # ---------------- direct_extract ----------------
        initial_samples_target = max(1, int(math.ceil(per_source_budget / float(bytes_per_sample))))

        if explicit_window:
            spec = SliceSpec(start_time=start_time, end_time=end_time,
                             data_length=data_length, data_length_unit=data_length_unit,
                             duration_seconds=duration_seconds,
                             allow_phase_extrapolation=allow_phase_extrapolation)
            try:
                ssum, pur = _slice_and_purify(src, md, spec, mad_k)
            except (SliceError, SourceError, ValueError) as exc:
                raise GenerateError(f"source {entry['entry_id']} ({md.target}) slicing/purification failed: {exc}") from exc
            attempts = [{
                "attempt": 1,
                "sliced_raw_samples": int(ssum["n_raw_samples"]),
                "actual_start_utc": ssum["actual_start_utc"],
                "actual_end_utc": ssum["actual_end_utc"],
                "block_indices": list(ssum["block_indices"]),
                "purified_bytes_available": int(pur["usable_entropy_bytes"]),
                "source_budget_bytes": int(per_source_budget),
                "satisfied": bool(pur["usable_entropy_bytes"] >= per_source_budget),
            }]
            if pur["usable_entropy_bytes"] < per_source_budget:
                max_sym = _max_symbols_bound_from_fused_bytes(
                    _fused_capacity_bound([pur["usable_entropy_bytes"]], merge_mode, merge_block_size), low, high)
                raise GenerateError(
                    f"direct_extract insufficient entropy in explicitly selected window for source "
                    f"{entry['entry_id']} ({md.target}): purified {pur['usable_entropy_bytes']} bytes, "
                    f"need {per_source_budget} bytes for this source's fusion budget. "
                    f"The maximum output symbols supported by this window is ~{max_sym} "
                    f"(theoretical upper bound). No CSPRNG fallback was used.")
            refill_reports.append({
                "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                "dynamic_refill_triggered": False, "attempts": attempts,
                "slice_policy": "explicit window; no dynamic expansion allowed",
                "initial_estimated_raw_samples": initial_samples_target,
                "final_raw_samples": int(ssum["n_raw_samples"]),
            })
        else:
            attempts = []
            current_target = initial_samples_target
            ssum = pur = None
            success = False
            hit_coverage_end = False
            for attempt_i in range(1, 10):
                try:
                    spec = SliceSpec(start_time=start_time, data_length=int(current_target),
                                     data_length_unit="samples",
                                     allow_phase_extrapolation=allow_phase_extrapolation)
                    s_res, p_res = _slice_and_purify(src, md, spec, mad_k)
                except SliceError as exc:
                    # Target exceeds remaining coverage: try the whole real observation from start_time.
                    hit_coverage_end = True
                    try:
                        full_spec = SliceSpec(start_time=start_time,
                                              allow_phase_extrapolation=allow_phase_extrapolation)
                        s_res, p_res = _slice_and_purify(src, md, full_spec, mad_k)
                    except Exception as exc2:
                        raise GenerateError(
                            f"cannot slice source {entry['entry_id']} ({md.target}): {exc}; full-coverage fallback failed: {exc2}") from exc2
                    attempts.append({
                        "attempt": attempt_i,
                        "sliced_raw_samples": int(s_res["n_raw_samples"]),
                        "actual_start_utc": s_res["actual_start_utc"],
                        "actual_end_utc": s_res["actual_end_utc"],
                        "block_indices": list(s_res["block_indices"]),
                        "purified_bytes_available": int(p_res["usable_entropy_bytes"]),
                        "source_budget_bytes": int(per_source_budget),
                        "satisfied": bool(p_res["usable_entropy_bytes"] >= per_source_budget),
                        "note": f"requested {int(current_target)} raw samples exceeds coverage; used all remaining real data",
                    })
                    ssum, pur = s_res, p_res
                    success = pur["usable_entropy_bytes"] >= per_source_budget
                    break
                cleaned = int(p_res["usable_entropy_bytes"])
                attempts.append({
                    "attempt": attempt_i,
                    "requested_raw_samples": int(current_target),
                    "sliced_raw_samples": int(s_res["n_raw_samples"]),
                    "actual_start_utc": s_res["actual_start_utc"],
                    "actual_end_utc": s_res["actual_end_utc"],
                    "block_indices": list(s_res["block_indices"]),
                    "purified_bytes_available": cleaned,
                    "source_budget_bytes": int(per_source_budget),
                    "satisfied": bool(cleaned >= per_source_budget),
                })
                ssum, pur = s_res, p_res
                if cleaned >= per_source_budget:
                    success = True
                    break
                if not dynamic_allowed:
                    break
                # Geometric growth compensating observed purification/RFI losses plus 8% slack.
                next_target = int(math.ceil(current_target * (per_source_budget / float(max(cleaned, 1))) * 1.08)) + 1024
                if next_target <= current_target:
                    next_target = current_target + max(1024, current_target // 10)
                current_target = next_target
            if not success:
                if ssum is None:
                    raise GenerateError(f"source {entry['entry_id']} ({md.target}) could not be sliced")
                cap = _fused_capacity_bound([pur["usable_entropy_bytes"]], merge_mode, merge_block_size)
                max_sym = _max_symbols_bound_from_fused_bytes(cap, low, high)
                raise GenerateError(
                    f"direct_extract insufficient entropy for source {entry['entry_id']} ({md.target}) "
                    f"even after exhausting real coverage: purified {pur['usable_entropy_bytes']} bytes, "
                    f"need {per_source_budget} bytes for this source's fusion budget "
                    f"(reached_coverage_end={hit_coverage_end}). Maximum output symbols supported by this "
                    f"source/mode is ~{max_sym} (theoretical upper bound). Refusing to fabricate or expand with CSPRNG.")
            refill_reports.append({
                "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                "dynamic_refill_triggered": bool(len(attempts) > 1),
                "attempts": attempts,
                "slice_policy": "output-size request: slice expanded within real coverage until per-source budget met",
                "initial_estimated_raw_samples": int(initial_samples_target),
                "final_raw_samples": int(ssum["n_raw_samples"]),
                "reached_coverage_end": bool(hit_coverage_end),
            })

        raw_for_fusion = pur["raw_bytes"][:per_source_budget]
        if len(raw_for_fusion) != per_source_budget:
            raise GenerateError(f"internal error: source {entry['entry_id']} purified length mismatch")
        se = _make_source_entropy(entry, ssum, pur, raw_for_fusion)
        source_entropies.append(se)
        sliced_records.append(_slice_summary_for_report(ssum))
        purification_reports.append({
            "source_entry_id": entry["entry_id"], "source_id": md.source_id,
            "source_target": md.target,
            "purified_usable_bytes": int(pur["usable_entropy_bytes"]),
            "bytes_reserved_for_fusion": int(per_source_budget),
            "remaining_unused_purified_bytes": int(pur["usable_entropy_bytes"] - per_source_budget),
            "stats": pur["stats"],
        })

    # ---------------- fusion ----------------
    if expand_mode == "direct_extract":
        min_merged = budget["merged_raw_bytes_needed"]
    else:
        lengths = [se.n_bytes for se in source_entropies]
        min_merged = _fused_capacity_bound(lengths, merge_mode, merge_block_size)
        if min_merged <= 0:
            raise GenerateError("selected physical seed window did not produce any mergeable bytes")
    try:
        merged = merge_entropy(source_entropies, mode=merge_mode,
                               min_merged_bytes=min_merged, block_size=merge_block_size)
    except FusionError as exc:
        raise GenerateError(f"multi-source fusion failed: {exc}") from exc

    # ---------------- whitening ----------------
    if expand_mode == "direct_extract":
        try:
            whitened_bytes, whiten_info = sha256_counter_whiten_v2(
                merged.fused_bytes, budget["whiten_output_bytes"], salt=None,
                domain_sep=STAGE2_WHITEN_DOMAIN)
        except ValueError as exc:
            raise GenerateError(f"whitening failed: {exc}") from exc
        expand_note = ("direct_extract: each SHA-256 block consumes a distinct purified raw chunk from the "
                       "selected real observation window; no CSPRNG expansion was used.")
    else:
        whitened_bytes, whiten_info = csprng_expand_whiten(
            merged.fused_bytes, budget["whiten_output_bytes"], salt=None,
            domain_sep=STAGE2_CSPRNG_INFO)
        expand_note = ("csprng_expand: physical entropy from the selected real observation window seeds "
                       "HKDF-SHA256/HMAC counter-mode expansion. Output bytes are NOT one-for-one from raw "
                       "samples; do not claim every digit comes directly from a distinct raw sample.")

    # ---------------- unbiased mapping ----------------
    try:
        if out_format == "decimal":
            mapped = generate_decimal_digits(
                whitened_bytes, None, preserve_leading_zeros=preserve_leading_zeros,
                take_from_index=take_from_index, take_count=output_count)
        elif out_format == "dice":
            mapped = generate_dice(whitened_bytes, None,
                                   take_from_index=take_from_index, take_count=output_count)
        else:
            mapped = generate_range(whitened_bytes, None, low, high,
                                    take_from_index=take_from_index, take_count=output_count)
    except ValueError as exc:
        raise GenerateError(f"rejection sampling failed: {exc}") from exc

    values = mapped["values"]
    out_text = format_values(values, out_format, layout)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(out_text)
    output_sha = sha256_file(out_path)

    stats = _compute_statistics(values, out_format, low, high)
    preview_n = min(32, int(values.size))
    preview = [int(v) for v in values[:preview_n]]
    extracted_values = [int(v) for v in values] if (take_count is not None or int(values.size) <= 64) else None

    rejection_info = {k: v for k, v in mapped.items() if k != "values"}
    rejection_info.update({
        "requested_output_count": output_count,
        "take_from_index": int(take_from_index),
        "take_count": int(take_count) if take_count is not None else None,
        "take_index_base": "1-based over accepted output symbols of the whitened stream",
        "total_accepted_symbols_needed_from_start": int(total_symbols_needed),
        "output_values_in_report": extracted_values,
    })

    input_sources_report = []
    for entry in prepared:
        md = entry["metadata"]
        input_sources_report.append({
            "source_entry_id": entry["entry_id"],
            "path": entry["path"],
            "sha256": md.sha256,
            "filesize_bytes": md.filesize_bytes,
            "adapter": md.adapter,
            "format": md.format,
            "format_version": md.format_version,
            "telescope": md.telescope,
            "target": md.target,
            "project": md.project,
            "backend": md.backend,
            "obs_mode": md.obs_mode,
            "coverage": {
                "start_utc": md.start_utc, "end_utc": md.end_utc,
                "start_mjd": _rounded(md.start_mjd), "end_mjd": _rounded(md.end_mjd),
                "duration_seconds": round(md.duration_seconds, 6),
            },
            "n_blocks": md.n_blocks,
            "channels": md.channels, "pols": md.pols, "phase_bins": md.phase_bins,
            "dap_provenance": entry["provenance"],
            "authenticity": entry["authenticity"],
        })

    # attach slice actual windows to input_sources for convenience
    for rec, sw in zip(input_sources_report, sliced_records):
        rec["actual_sliced_window"] = {
            "start_utc": sw.get("actual_start_utc"), "end_utc": sw.get("actual_end_utc"),
            "start_mjd": sw.get("actual_start_mjd"), "end_mjd": sw.get("actual_end_mjd"),
            "duration_seconds": sw.get("actual_duration_seconds"),
            "block_indices": sw.get("block_indices"),
            "phase_extrapolated": sw.get("phase_extrapolated"),
            "time_end_approximate": sw.get("time_end_approximate"),
        }

    after_protected = protected_hashes()
    all_unchanged = bool(all(v["unchanged"] for v in after_protected.values()))

    report = {
        "stage": "stage2_generate",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "expand_mode": expand_mode,
        "input_sources": input_sources_report,
        "source_authenticity_note": (
            "Real PSRFITS observations under data_raw/ and data/downloads/ carry archive provenance/SHA-256. "
            "The .fil and SigMF parser code paths were verified only with synthetic parser fixtures in the "
            "test-suite; no real .fil/SigMF pulsar observation file was downloaded, and fixtures are labelled "
            "as synthetic_parser_fixture_NOT_real_observation if ever passed to this pipeline."),
        "requested_window": {
            "start_time": str(start_time) if start_time is not None else None,
            "end_control": (
                {"type": "end_time", "value": str(end_time)} if end_time is not None else
                {"type": "data_length", "value": int(data_length), "unit": data_length_unit} if data_length is not None else
                {"type": "duration_seconds", "value": float(duration_seconds)} if duration_seconds is not None else
                {"type": "output_symbols", "value": int(output_count), "take_from_index": int(take_from_index),
                 "total_symbols_from_stream_start": int(total_symbols_needed)}
            ),
            "explicit_time_window": bool(explicit_window),
            "allow_phase_extrapolation": bool(allow_phase_extrapolation),
            "applies_per_source_note": "start_time and end controls are applied independently to each source's own time coverage (unless start_time is omitted, then each source starts at its earliest block).",
            "per_source_requests": [sw.get("request") for sw in sliced_records],
        },
        "actual_sliced_window": {
            "per_source": sliced_records,
            "phase_extrapolated": bool(any(bool(s.get("phase_extrapolated")) for s in sliced_records)),
            "time_end_approximate": bool(any(bool(s.get("time_end_approximate")) for s in sliced_records)),
        },
        "dynamic_refill": {
            "enabled": bool(dynamic_allowed),
            "rule": ("For direct_extract output-size requests, per-source slices grow geometrically inside real "
                     "coverage until each source's fusion byte budget is met; explicit time/length windows are "
                     "never expanded silently; sources are never substituted for one another."),
            "per_source": refill_reports,
        },
        "fusion": {
            "mode": merge_mode,
            "block_size_bytes": int(merge_block_size),
            "budget_whitening_requirements": budget,
            "per_source_budget_bytes": int(per_source_budget) if expand_mode == "direct_extract" else None,
            "summary": merged.summary,
            "source_usage": merged.source_usage,
            "provenance_mapping_note": (
                "mapping lists every fused block with source_id, source file SHA-256, sliced UTC window/block indices, "
                "source cleaned byte range and fused byte offsets. For hash_mix each block lists all contributors."),
            "mapping": merged.mapping,
        },
        "purification": {
            "method": "per-series mean removal -> first difference along phase/time -> median +/- k*1.4826*MAD clipping -> little-endian int16 bytes",
            "mad_k": float(mad_k),
            "per_source": purification_reports,
        },
        "whitening": {
            "expand_mode": expand_mode,
            "info": whiten_info,
            "salt_handling": "private 32-byte salt generated with os.urandom in memory for this run; never written to output/report or printed",
            "expand_mode_note": expand_note,
        },
        "rejection_sampling": rejection_info,
        "output": {
            "path": out_path,
            "format": out_format,
            "layout": layout,
            "range_min": low if out_format == "range" else None,
            "range_max": high if out_format == "range" else None,
            "preserve_leading_zeros": bool(preserve_leading_zeros) if out_format == "decimal" else None,
            "count": int(values.size),
            "sha256": output_sha,
            "preview_first_32": preview,
            "extracted_values": extracted_values,
            "statistics": stats,
        },
        "semantics_notes": {
            "take_index_base": "1-based over accepted symbols of the whitened stream",
            "expand_mode_direct_extract": "all whitened blocks consume distinct purified raw bytes; no CSPRNG expansion",
            "expand_mode_csprng_expand": "physical entropy seeds a CSPRNG-style HKDF/HMAC expansion; not one raw byte per output byte",
            "private_salt_absent": True,
            "raw_observation_content_absent": True,
            "domain_label_version_note": DOMAIN_LABEL_NOTE,
            "whiten_domain_label": STAGE2_WHITEN_DOMAIN.decode("ascii"),
            "csprng_info_label": STAGE2_CSPRNG_INFO.decode("ascii"),
        },
        "protected_artifacts": {
            "checked_before": before_protected,
            "checked_after": after_protected,
            "all_unchanged": all_unchanged,
        },
        "streaming": {
            "enabled": False,
            "mode": streaming,
            "eligible": bool(stream_eligible),
            "reason": stream_reason,
            "full_raw_payload_loaded_in_memory": True,
            "note": "in-memory stage-2 path; use --streaming auto/on for large single-source PSRFITS direct_extract",
        },
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    report["_written_files"] = {"output": out_path, "report": report_path}
    return report


__all__ = ["GenerateError", "generate_entropy", "protected_hashes"]
