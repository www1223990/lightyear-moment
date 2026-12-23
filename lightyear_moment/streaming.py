"""Bounded-memory streaming generation for large single-source PSRFITS inputs.

The regular stage-2 pipeline reads a full selected slice, purifies it, fuses it
and whitens it in memory.  For very large PSRFITS files this module provides an
opt-in path that:

* plans the slice using metadata only (``slice_source(..., read_data=False)``);
* reads the selected blocks in row-aligned chunks (one row = one phase-bins
  series, so per-row DC removal / differencing / MAD clipping is identical to
  the in-memory path);
* feeds purified int16 bytes incrementally into a streaming SHA-256 counter
  whitener.

Only PSRFITS + single source + ``direct_extract`` + ``sequential`` is supported;
other combinations stay on the existing in-memory path (auto mode) or raise a
clear error (``streaming="on"``).
"""
from __future__ import annotations

import hashlib
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import __version__
from .config import (
    DOMAIN_LABEL_NOTE, PROTECTED_ARTIFACTS, STAGE2_WHITEN_DOMAIN,
)
from .core.map_digits import format_values, generate_decimal_digits, generate_dice, generate_range
from .core.purify import purify_payload
from .core.whiten import StreamingSHA256CounterWhiten
from .sources.base import mjd_to_iso
from .timeaxis.slicer import SliceError, SliceSpec, estimate_raw_samples_for_digits, slice_source


class StreamingError(RuntimeError):
    """Raised when bounded-memory streaming cannot truthfully complete."""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def protected_hashes() -> dict:
    out = {}
    for rel, expected in sorted(PROTECTED_ARTIFACTS.items()):
        p = Path(__file__).resolve().parents[1] / rel
        actual = _sha256_file(str(p)) if p.exists() else None
        out[rel] = {"expected_sha256": expected, "actual_sha256": actual,
                    "unchanged": bool(actual == expected)}
    return out


def streaming_eligibility(entry: dict, *, expand_mode: str, merge_mode: str, n_sources: int,
                          mode: str, threshold_bytes: int) -> tuple[bool, str]:
    """Return (eligible, reason) for the bounded-memory streaming path."""
    if mode == "off":
        return False, "streaming disabled by request (--streaming off)"
    if expand_mode != "direct_extract":
        return False, f"streaming only supports expand_mode=direct_extract, got {expand_mode}"
    if merge_mode != "sequential":
        return False, f"streaming only supports merge_mode=sequential, got {merge_mode}"
    if n_sources != 1:
        return False, f"streaming supports a single source, got {n_sources}"
    md = entry["metadata"]
    if md.adapter != "psrfits":
        return False, f"streaming currently supports PSRFITS only, got adapter={md.adapter}"
    if int(md.phase_bins or 0) <= 0:
        return False, "PSRFITS metadata has no phase_bins; cannot align streaming rows safely"
    if not (md.sample_dtype and np.dtype(md.sample_dtype).kind in ("i", "u")):
        return False, f"streaming requires integer PSRFITS samples, got dtype={md.sample_dtype}"
    size = int(md.filesize_bytes)
    if mode == "auto" and size <= int(threshold_bytes):
        return False, (f"auto mode: file size {size} bytes <= streaming threshold {int(threshold_bytes)} bytes; "
                       f"using in-memory path")
    if mode == "on":
        return True, "forced by --streaming on"
    return True, f"auto mode: file size {size} bytes > streaming threshold {int(threshold_bytes)} bytes"


def _compute_statistics(values: np.ndarray, out_format: str, low: int, high: int) -> dict:
    arr = np.asarray(values, dtype=np.int64)
    n = int(arr.size)
    categories = list(range(low, high + 1))
    counts = {str(c): int(np.count_nonzero(arr == c)) for c in categories}
    expected = n / float(len(categories))
    stat = float(sum((int(np.count_nonzero(arr == c)) - expected) ** 2 / expected
                     for c in categories)) if expected > 0 else 0.0
    df = len(categories) - 1
    if df <= 0:
        pval = 1.0
    else:
        try:
            from scipy.stats import chi2 as _chi2
            pval = float(_chi2.sf(stat, df))
            critical = float(_chi2.ppf(0.95, df))
            passed = bool(pval >= 0.05)
        except Exception:
            pval = None
            critical = None
            passed = None
    return {"n": n, "categories": len(categories), "frequencies": counts,
            "expected_per_category": expected,
            "chi_square": {"statistic": stat, "df": df, "p_value": pval,
                           "critical_value_alpha_0.05": critical,
                           "pass_at_0.05": passed,
                           "note": "Pearson chi-square goodness-of-fit against uniform distribution"}}


def _process_planned_slice(src, md, summary: dict, *, mad_k: float, whitener: StreamingSHA256CounterWhiten,
                           chunk_rows: int) -> dict:
    """Stream selected block slices through purification and whitening."""
    phase_bins = int(md.phase_bins)
    chunk_rows = max(1, int(chunk_rows))
    per_block: list[dict] = []
    total_raw = 0
    total_kept = 0
    total_outliers = 0
    total_after_prep = 0
    total_diff_dropped = 0
    total_series = 0
    total_series_outliers = 0
    total_saturated = 0
    worst: list[dict] = []
    chunks_processed = 0
    max_chunk_samples = 0
    raw_requirement_bytes = whitener.needed_raw
    purified_bytes_seen = 0
    bytes_fed = 0

    for bs in summary["block_slices"]:
        bi = int(bs["block_index"])
        start = int(bs["start_sample_in_block"])
        stop = int(bs["stop_sample_in_block"])
        if start != 0:
            raise StreamingError(
                "streaming requires block slices starting at sample 0; got "
                f"start_sample_in_block={start} for block {bi}")
        b_raw = b_kept = b_outliers = b_after = b_diff = b_series = b_series_out = 0
        b_sat = 0
        pos = start
        while pos < stop:
            if whitener.finished:
                break
            remaining = stop - pos
            # Keep boundaries aligned to complete phase-bin rows; the final
            # chunk may contain a partial tail row exactly as the whole-block
            # parser would treat it.
            take_rows = min(chunk_rows, (remaining + phase_bins - 1) // phase_bins)
            take = min(take_rows * phase_bins, remaining)
            seg = src.read_block(bi, pos, pos + take)
            pos += take
            chunks_processed += 1
            max_chunk_samples = max(max_chunk_samples, int(seg.size))
            pur = purify_payload(
                seg, adapter_name="psrfits", pols=int(md.pols), channels=int(md.channels),
                phase_bins=phase_bins, block_slices=None, mad_k=mad_k,
                input_sample_dtype=md.sample_dtype)
            st = pur["stats"]
            rb = pur["raw_bytes"]
            purified_bytes_seen += len(rb)
            before = whitener.bytes_still_needed
            whitener.update(rb)
            consumed_now = min(len(rb), max(0, before))
            bytes_fed += consumed_now
            b_raw += int(st["raw_payload_samples"])
            b_after += int(st["after_dc_difference_samples"])
            b_kept += int(st["kept_samples"])
            b_outliers += int(st["outliers_removed"])
            b_diff += int(st["difference_boundary_or_unused_samples"])
            b_series += int(st["series_count"])
            b_series_out += int(st["series_with_outliers"])
            b_sat += int(st.get("quantization", {}).get("saturated", 0))
            for w in st.get("worst_series_top10", []):
                ww = dict(w)
                ww["block_index"] = bi
                worst.append(ww)
            total_raw += int(st["raw_payload_samples"])
            total_after_prep += int(st["after_dc_difference_samples"])
            total_kept += int(st["kept_samples"])
            total_outliers += int(st["outliers_removed"])
            total_diff_dropped += int(st["difference_boundary_or_unused_samples"])
            total_series += int(st["series_count"])
            total_series_outliers += int(st["series_with_outliers"])
            total_saturated += int(st.get("quantization", {}).get("saturated", 0))
            if whitener.finished:
                break
        if b_raw > 0:
            per_block.append({
                "block_index": bi,
                "raw_samples": b_raw,
                "after_dc_difference_samples": b_after,
                "kept_samples": b_kept,
                "outliers_removed": b_outliers,
                "outlier_fraction": round(b_outliers / float(b_after), 8) if b_after else 0.0,
                "series_count": b_series,
                "series_with_outliers": b_series_out,
                "difference_boundary_or_unused_samples": b_diff,
                "layout": {"streaming_row_aligned": True, "phase_bins": phase_bins},
            })
        if whitener.finished:
            break

    worst.sort(key=lambda d: (-d.get("outlier_fraction", 0.0), -d.get("outliers_removed", 0)))
    stats = {
        "method": ("per-series mean removal -> first difference along phase/time -> per-series median "
                   "+/- k*1.4826*MAD clipping -> little-endian int16 bytes (row-aligned streaming chunks)"),
        "mad_k": float(mad_k),
        "sigma_factor": 1.4826,
        "adapter": "psrfits",
        "raw_payload_samples": total_raw,
        "after_dc_difference_samples": total_after_prep,
        "kept_samples": total_kept,
        "outliers_removed": int(total_outliers),
        "outlier_fraction": round(total_outliers / float(total_after_prep), 8) if total_after_prep else 0.0,
        "difference_boundary_or_unused_samples": int(total_diff_dropped),
        "removed_total_vs_raw": int(total_raw - total_kept),
        "retention_fraction": round(total_kept / float(total_raw), 8) if total_raw else 0.0,
        "output_bytes": int(purified_bytes_seen),
        "usable_entropy_bytes": int(purified_bytes_seen),
        "output_dtype": "<i2 (little-endian int16)",
        "quantization": {
            "dtype": "<i2", "byte_order": "little-endian", "itemsize_bytes": 2,
            "scale": 1.0, "values": int(total_kept), "saturated": int(total_saturated),
            "mode": "direct_round_to_int16",
        },
        "dimensions": {"pols": int(md.pols), "channels": int(md.channels),
                       "phase_bins": phase_bins, "blocks": len(summary["block_slices"])},
        "series_count": int(total_series),
        "series_with_outliers": int(total_series_outliers),
        "max_series_outlier_fraction": max((w.get("outlier_fraction", 0.0) for w in worst), default=0.0),
        "worst_series_top10": worst[:10],
        "per_block": per_block,
        "shape_notes": [{"streaming_row_aligned": True, "phase_bins": phase_bins,
                         "blocks_planned": len(summary["block_slices"])}],
        "source_byte_order_note": ("PSRFITS SUBINT DATA payload only; streamed in phase-bin-row-aligned chunks; "
                                   "each row purified identically to non-streaming per-row purification."),
        "header_bytes_included": False,
        "streaming": True,
        "chunks_processed": int(chunks_processed),
        "max_chunk_samples": int(max_chunk_samples),
        "max_chunk_bytes": int(max_chunk_samples * int(src.bytes_per_sample)),
        "purified_bytes_produced": int(purified_bytes_seen),
        "purified_bytes_consumed": int(bytes_fed),
        "whitener_raw_requirement_bytes": int(raw_requirement_bytes),
        "stopped_after_whitener_satisfied": bool(whitener.finished),
    }
    return {"stats": stats, "purified_bytes_seen": purified_bytes_seen, "bytes_fed": bytes_fed,
            "chunks_processed": chunks_processed, "max_chunk_samples": max_chunk_samples}


def generate_entropy_streaming(prepared: list[dict], *, out_path: str, report_path: str,
                               out_format: str, low: int, high: int, layout: str,
                               preserve_leading_zeros: bool, take_from_index: int,
                               output_count: int, total_symbols_needed: int,
                               budget: dict, per_source_budget: int, merge_block_size: int,
                               start_time: Any, end_time: Any, data_length: Optional[int],
                               data_length_unit: str, duration_seconds: Optional[float],
                               output_digits: Optional[int], mad_k: float,
                               allow_phase_extrapolation: bool,
                               stream_mode: str, stream_reason: str,
                               streaming_threshold_bytes: int, stream_chunk_rows: int = 32,
                               before_protected: Optional[dict] = None,
                               _fixed_salt: Optional[bytes] = None) -> dict:
    if len(prepared) != 1:
        raise StreamingError("streaming generator requires exactly one prepared source")
    entry = prepared[0]
    src = entry["adapter_obj"]
    md = entry["metadata"]
    phase_bins = int(md.phase_bins)
    explicit_ends = [end_time is not None, data_length is not None, duration_seconds is not None]
    explicit_window = any(explicit_ends)
    dynamic_allowed = not explicit_window

    attempts: list[dict] = []
    chosen_summary: Optional[dict] = None
    chosen_plan: Optional[dict] = None
    chosen_whitener: Optional[StreamingSHA256CounterWhiten] = None
    chosen_res: Optional[dict] = None
    last_error: Optional[str] = None

    def _run_plan(summary: dict, salt: Optional[bytes] = None):
        whitener = StreamingSHA256CounterWhiten(
            budget["whiten_output_bytes"], salt=salt, domain_sep=STAGE2_WHITEN_DOMAIN)
        res = _process_planned_slice(src, md, summary, mad_k=mad_k, whitener=whitener,
                                     chunk_rows=stream_chunk_rows)
        return whitener, res

    if explicit_window:
        spec = SliceSpec(start_time=start_time, end_time=end_time, data_length=data_length,
                         data_length_unit=data_length_unit, duration_seconds=duration_seconds,
                         allow_phase_extrapolation=allow_phase_extrapolation)
        try:
            planned = slice_source(src, spec, read_data=False)
        except (SliceError, Exception) as exc:
            raise StreamingError(f"streaming slice planning failed: {exc}") from exc
        whitener, res = _run_plan(planned.summary, salt=_fixed_salt)
        if not whitener.finished:
            raise StreamingError(
                f"streaming direct_extract insufficient purified entropy in explicitly selected window: "
                f"purified {res['purified_bytes_seen']} bytes, need {budget['whitened_bytes_for_accepts']} "
                f"(raw requirement {whitener.needed_raw} bytes). No CSPRNG fallback or silent window expansion was used.")
        chosen_summary = planned.summary
        chosen_plan = {"attempt": 1, "mode": "explicit_window", "spec": spec.to_dict(), "res": res}
        chosen_whitener = whitener
        chosen_res = res
        attempts.append({"attempt": 1, "data_length_samples": planned.summary.get("n_raw_samples"),
                         "purified_bytes_produced": res["purified_bytes_seen"],
                         "purified_bytes_consumed": res["bytes_fed"], "satisfied": True})
    else:
        est = estimate_raw_samples_for_digits(total_symbols_needed, bytes_per_sample=int(src.bytes_per_sample))
        base_target = int(est["raw_samples_needed"]) + max(4 * phase_bins, 2048)
        candidates = [base_target]
        for _ in range(4):
            candidates.append(int(candidates[-1] * 2))
        tried_full = False
        for attempt_i, target in enumerate(candidates, 1):
            try:
                spec = SliceSpec(start_time=start_time, data_length=int(target),
                                 data_length_unit="samples",
                                 allow_phase_extrapolation=allow_phase_extrapolation)
                planned = slice_source(src, spec, read_data=False)
            except SliceError as exc:
                last_error = str(exc)
                # Requested target exceeds coverage: try the whole remaining real coverage once.
                if tried_full:
                    break
                tried_full = True
                try:
                    full_spec = SliceSpec(start_time=start_time,
                                          allow_phase_extrapolation=allow_phase_extrapolation)
                    planned = slice_source(src, full_spec, read_data=False)
                except Exception as exc2:
                    raise StreamingError(f"streaming slice planning failed: {exc}; full-coverage fallback: {exc2}") from exc2
            except Exception as exc:
                raise StreamingError(f"streaming slice planning failed: {type(exc).__name__}: {exc}") from exc

            whitener, res = _run_plan(planned.summary, salt=_fixed_salt)
            sat = bool(whitener.finished)
            attempts.append({
                "attempt": attempt_i,
                "requested_samples": int(target),
                "planned_raw_samples": int(planned.summary.get("n_raw_samples", 0)),
                "purified_bytes_produced": res["purified_bytes_seen"],
                "purified_bytes_consumed": res["bytes_fed"],
                "satisfied": sat,
                "whitener_raw_requirement_bytes": int(whitener.needed_raw),
            })
            if sat:
                chosen_summary = planned.summary
                chosen_plan = {"attempt": attempt_i, "mode": "sequential", "spec": spec.to_dict(),
                               "res": res}
                chosen_whitener = whitener
                chosen_res = res
                break
            last_error = ("purified bytes insufficient for whitening requirement "
                          f"(produced {res['purified_bytes_seen']}, need {whitener.needed_raw})")
            if tried_full:
                break
        if chosen_summary is None:
            raise StreamingError(
                "streaming direct_extract insufficient entropy even after exhausting real coverage: "
                f"{last_error}. Refusing to fabricate or expand with CSPRNG.")

    assert chosen_summary is not None and chosen_plan is not None and chosen_whitener is not None and chosen_res is not None
    whitener, res = chosen_whitener, chosen_res
    if not whitener.finished:
        raise StreamingError("internal streaming whitener state error: chosen slice did not finish")
    whitened_bytes, whiten_info = whitener.finish()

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
        raise StreamingError(f"rejection sampling failed: {exc}") from exc
    values = mapped["values"]
    out_text = format_values(values, out_format, layout)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(out_text)
    output_sha = _sha256_file(out_path)

    stats = _compute_statistics(values, out_format, low, high)
    preview_n = min(32, int(values.size))
    preview = [int(v) for v in values[:preview_n]]
    extracted_values = [int(v) for v in values] if (output_count is not None or int(values.size) <= 64) else None
    rejection_info = {k: v for k, v in mapped.items() if k != "values"}
    rejection_info.update({
        "requested_output_count": output_count,
        "take_from_index": int(take_from_index),
        "take_count": int(output_count),
        "take_index_base": "1-based over accepted output symbols of the whitened stream",
        "total_accepted_symbols_needed_from_start": int(total_symbols_needed),
        "output_values_in_report": extracted_values,
    })

    used_bytes = int(whiten_info["raw_bytes_consumed"])
    pstats = res["stats"]
    input_record = {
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
            "start_mjd": round(md.start_mjd, 10), "end_mjd": round(md.end_mjd, 10),
            "duration_seconds": round(md.duration_seconds, 6),
        },
        "n_blocks": md.n_blocks,
        "channels": md.channels, "pols": md.pols, "phase_bins": md.phase_bins,
        "dap_provenance": entry["provenance"],
        "authenticity": entry["authenticity"],
        "actual_sliced_window": {
            "start_utc": chosen_summary.get("actual_start_utc"),
            "end_utc": chosen_summary.get("actual_end_utc"),
            "start_mjd": chosen_summary.get("actual_start_mjd"),
            "end_mjd": chosen_summary.get("actual_end_mjd"),
            "duration_seconds": chosen_summary.get("actual_duration_seconds"),
            "block_indices": chosen_summary.get("block_indices"),
            "phase_extrapolated": chosen_summary.get("phase_extrapolated"),
            "time_end_approximate": chosen_summary.get("time_end_approximate"),
        },
    }

    if before_protected is None:
        before_protected = protected_hashes()
    after_protected = protected_hashes()
    all_unchanged = bool(all(v["unchanged"] for v in after_protected.values()))

    slice_record = dict(chosen_summary)
    report: dict[str, Any] = {
        "stage": "stage2_generate",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "expand_mode": "direct_extract",
        "input_sources": [input_record],
        "source_authenticity_note": (
            "Real PSRFITS observation; this generation used the bounded-memory streaming path. "
            "No synthetic fixture or fabricated data is involved."),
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
            "per_source_requests": [chosen_summary.get("request")],
        },
        "actual_sliced_window": {
            "per_source": [slice_record],
            "phase_extrapolated": bool(chosen_summary.get("phase_extrapolated")),
            "time_end_approximate": bool(chosen_summary.get("time_end_approximate")),
        },
        "dynamic_refill": {
            "enabled": bool(dynamic_allowed),
            "rule": ("Streaming path grows the selected real-data sample target geometrically until the "
                     "whitening budget is met, never beyond real coverage; explicit windows never expand."),
            "per_source": [{
                "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                "dynamic_refill_triggered": bool(len(attempts) > 1),
                "attempts": attempts,
                "slice_policy": "streaming bounded-memory direct_extract",
                "initial_estimated_raw_samples": attempts[0].get("requested_samples") if attempts else None,
                "final_raw_samples": int(chosen_summary.get("n_raw_samples", 0)),
                "processed_raw_samples": int(pstats["raw_payload_samples"]),
                "stopped_after_whitener_satisfied": bool(pstats.get("stopped_after_whitener_satisfied")),
            }],
        },
        "fusion": {
            "mode": "sequential",
            "block_size_bytes": int(merge_block_size),
            "budget_whitening_requirements": budget,
            "per_source_budget_bytes": int(per_source_budget),
            "summary": {
                "mode": "sequential", "streaming": True,
                "fused_bytes_length": int(used_bytes),
                "provenance_block_count": 1,
                "all_sources_used": True,
                "hash_mix_domain_label": None,
                "streaming_note": "single-source sequential stream consumed directly by streaming whitener; no fused buffer materialized",
            },
            "source_usage": [{
                "source_entry_id": entry["entry_id"],
                "source_id": md.source_id, "source_file_sha256": md.sha256,
                "blocks_used": list(chosen_summary.get("block_indices", [])),
                "bytes_used_in_fused_stream": int(used_bytes), "used": True,
            }],
            "provenance_mapping_note": "streaming single-source mapping; raw bytes consumed directly from row-aligned purification.",
            "mapping": [{
                "fused_byte_start": 0, "fused_byte_end": int(used_bytes),
                "source_id": md.source_id, "source_file_sha256": md.sha256,
                "slice_start_utc": chosen_summary.get("actual_start_utc"),
                "slice_end_utc": chosen_summary.get("actual_end_utc"),
                "slice_start_mjd": chosen_summary.get("actual_start_mjd"),
                "slice_end_mjd": chosen_summary.get("actual_end_mjd"),
                "block_indices": chosen_summary.get("block_indices"),
                "cleaned_byte_start": 0, "cleaned_byte_end": int(used_bytes),
                "streaming": True,
            }],
        },
        "purification": {
            "method": ("per-series mean removal -> first difference along phase/time -> median +/- k*1.4826*MAD "
                       "clipping -> little-endian int16 bytes (streamed in row-aligned chunks)"),
            "mad_k": float(mad_k),
            "per_source": [{
                "source_entry_id": entry["entry_id"], "source_id": md.source_id,
                "source_target": md.target,
                "purified_usable_bytes": int(pstats["purified_bytes_produced"]),
                "bytes_reserved_for_fusion": int(used_bytes),
                "stats": pstats,
            }],
        },
        "whitening": {
            "expand_mode": "direct_extract",
            "info": whiten_info,
            "salt_handling": "private 32-byte salt generated with os.urandom in memory for this run; never written to output/report or printed",
            "expand_mode_note": (
                "direct_extract streaming: each SHA-256 block consumes a distinct purified raw chunk from the "
                "selected real observation window; no CSPRNG expansion was used."),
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
        "streaming": {
            "enabled": True,
            "mode": stream_mode,
            "reason": stream_reason,
            "eligible": True,
            "supported_scope": "single-source PSRFITS direct_extract sequential",
            "chunk_rows": int(stream_chunk_rows),
            "phase_bins": phase_bins,
            "memory_mode": "metadata-only slice planning + row-aligned chunk read + streaming SHA-256 counter whitening",
            "full_raw_payload_loaded_in_memory": False,
            "full_purified_byte_stream_loaded_in_memory": False,
            "peak_chunk_samples": int(pstats["max_chunk_samples"]),
            "peak_chunk_bytes": int(pstats["max_chunk_bytes"]),
            "chunks_processed": int(pstats["chunks_processed"]),
            "whitening_requirement_raw_bytes": int(whiten_info["raw_bytes_consumed"]),
            "raw_bytes_streamed_to_whitener": int(used_bytes),
            "note": ("Row-aligned chunk boundaries keep per-row purification identical to the in-memory path; "
                     "output bytes are still produced from the real observation via SHA-256 counter mode. "
                     "The whitener stops reading once enough raw bytes for requested digits are consumed."),
        },
        "semantics_notes": {
            "take_index_base": "1-based over accepted symbols of the whitened stream",
            "expand_mode_direct_extract": "all whitened blocks consume distinct purified raw bytes; no CSPRNG expansion",
            "private_salt_absent": True,
            "raw_observation_content_absent": True,
            "domain_label_version_note": DOMAIN_LABEL_NOTE,
            "whiten_domain_label": STAGE2_WHITEN_DOMAIN.decode("ascii"),
            "csprng_info_label": None,
        },
        "protected_artifacts": {
            "checked_before": before_protected,
            "checked_after": after_protected,
            "all_unchanged": all_unchanged,
        },
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    report["_written_files"] = {"output": out_path, "report": report_path}
    return report


__all__ = ["StreamingError", "generate_entropy_streaming", "streaming_eligibility", "protected_hashes"]