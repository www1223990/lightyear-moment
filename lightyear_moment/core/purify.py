"""Physical entropy purification.

Stage-1 helpers (``remove_dc``, ``detrend_linear``, ``first_difference``,
``mad_clip_rows``, ``mad_clip_flat``, ``purify``, ``to_raw_bytes``) are kept
backwards compatible.  Stage-2 adds ``purify_chunk`` / ``purify_payload`` which
operate on parsed raw observation payloads only (FITS/SUBINT headers are never
part of ``SourceChunk.data``) and apply per-(subint, pol, channel) DC removal,
first differencing along phase/time and per-series median/MAD RFI clipping.
"""
from __future__ import annotations

from typing import Any, Optional

import numpy as np


# ---------------------------------------------------------------------------
# Stage-1 compatible primitives
# ---------------------------------------------------------------------------
def remove_dc(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """Subtract mean along ``axis`` (per series)."""
    arr = np.asarray(x, dtype=np.float64)
    return arr - arr.mean(axis=axis, keepdims=True)


def detrend_linear(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """Remove a least-squares linear trend along ``axis`` for each series."""
    arr = np.asarray(x, dtype=np.float64)
    n = arr.shape[axis]
    if n < 2:
        return arr - arr.mean(axis=axis, keepdims=True)
    t = np.arange(n, dtype=np.float64)
    tc = t - t.mean()
    denom = float(np.dot(tc, tc))
    mov = np.moveaxis(arr, axis, -1)
    slope = np.tensordot(mov, tc, axes=([-1], [0])) / denom
    intercept = mov.mean(axis=-1)
    fit = intercept[..., None] + slope[..., None] * tc
    out = mov - fit
    return np.moveaxis(out, -1, axis)


def first_difference(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """First-order difference along ``axis``."""
    return np.diff(np.asarray(x, dtype=np.float64), axis=axis)


def mad_clip_flat(values: np.ndarray, k: float = 4.0) -> tuple[np.ndarray, dict]:
    """Global median +/- k * 1.4826 * MAD clipping on a flat array."""
    v = np.asarray(values, dtype=np.float64).ravel()
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med)))
    sigma = 1.4826 * mad
    keep = np.abs(v - med) <= k * sigma if sigma > 0 else np.ones(v.size, dtype=bool)
    clean = v[keep]
    stats = {
        "method": "global median/MAD",
        "median": med, "mad": mad, "sigma_mad": sigma, "k": float(k),
        "total": int(v.size), "kept": int(clean.size),
        "outliers_removed": int(v.size - clean.size),
        "outlier_fraction": float((v.size - clean.size) / v.size) if v.size else 0.0,
    }
    return clean, stats


def mad_clip_rows(matrix: np.ndarray, k: float = 4.0) -> tuple[np.ndarray, dict]:
    """Per-row median +/- k * 1.4826 * MAD clipping.

    ``matrix`` shape (n_series, n_samples); returns (clean_flat_values, stats).
    """
    m = np.asarray(matrix, dtype=np.float64)
    if m.ndim == 1:
        m = m[None, :]
    elif m.ndim > 2:
        m = m.reshape(-1, m.shape[-1])
    med = np.median(m, axis=1, keepdims=True)
    mad = np.median(np.abs(m - med), axis=1, keepdims=True)
    sigma = 1.4826 * mad
    with np.errstate(divide="ignore", invalid="ignore"):
        keep = np.where(sigma > 0, np.abs(m - med) <= k * sigma, True)
    clean = m[keep]
    total = int(m.size)
    stats = {
        "method": "per-series median/MAD",
        "k": float(k),
        "total": total,
        "kept": int(clean.size),
        "outliers_removed": int(total - clean.size),
        "outlier_fraction": float((total - clean.size) / total) if total else 0.0,
        "global_median": float(np.median(m)),
        "global_mad": float(np.median(np.abs(m - np.median(m)))),
        "series_count": int(m.shape[0]),
    }
    return clean, stats


def purify(x: np.ndarray, *, detrend: bool = True, difference: bool = True,
           mad_k: float = 4.0, per_series: bool = True) -> dict:
    """Full purification pipeline on an array whose last axis is the phase/time axis.

    Steps: DC removal -> optional linear detrend -> first difference -> MAD clip.
    Returns dict with ``values`` (clean flat float64 residuals) and ``stats``.
    """
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[None, :]
    stats: dict = {"input_shape": list(arr.shape), "input_samples": int(arr.size)}
    y = remove_dc(arr, axis=-1)
    stats["dc_removed"] = True
    if detrend and arr.shape[-1] >= 2:
        y = detrend_linear(y, axis=-1)
        stats["detrended_linear"] = True
    else:
        stats["detrended_linear"] = False
    if difference and y.shape[-1] >= 2:
        y = first_difference(y, axis=-1)
        stats["differenced"] = True
    else:
        stats["differenced"] = False
    stats["after_prep_samples"] = int(y.size)
    if per_series and y.ndim >= 2:
        values, clip_stats = mad_clip_rows(y, k=mad_k)
    else:
        values, clip_stats = mad_clip_flat(y, k=mad_k)
    stats["mad_clip"] = clip_stats
    stats["final_samples"] = int(values.size)
    return {"values": values, "stats": stats}


def to_raw_bytes(values: np.ndarray, dtype: str = "<i2", scale: float = 1.0) -> bytes:
    """Quantise residuals to signed little-endian int16 and return raw bytes."""
    dt = np.dtype(dtype)
    v = np.asarray(values, dtype=np.float64).ravel()
    if scale != 1.0:
        v = v * float(scale)
    info = np.iinfo(dt)
    q = np.clip(np.rint(v), info.min, info.max).astype(dt)
    return q.tobytes()


def quantize_residuals(values: np.ndarray, dtype: str = "<i2",
                       scale: Optional[float] = None) -> tuple[bytes, dict]:
    """Quantise residual values and report saturation/quantisation statistics."""
    dt = np.dtype(dtype)
    info = np.iinfo(dt)
    v = np.asarray(values, dtype=np.float64).ravel()
    if v.size == 0:
        return b"", {"dtype": str(dt), "scale": 1.0, "values": 0, "saturated": 0}
    s = 1.0 if scale is None else float(scale)
    scaled = v * s
    rounded = np.rint(scaled)
    saturated = int(np.count_nonzero((rounded < info.min) | (rounded > info.max)))
    q = np.clip(rounded, info.min, info.max).astype(dt)
    endian_char = "<" if dt.byteorder in ("=", "<") else ">"
    return q.tobytes(), {
        "dtype": f"{endian_char}{dt.kind}{dt.itemsize}",
        "byte_order": "little-endian",
        "itemsize_bytes": int(dt.itemsize),
        "scale": s,
        "values": int(v.size),
        "saturated": saturated,
    }


# ---------------------------------------------------------------------------
# Stage-2 payload purification
# ---------------------------------------------------------------------------
def _series_mad_clip(matrix: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray, int]:
    """Per-row MAD clip returning (clean_flat float64, per-row removed counts, total)."""
    m = np.asarray(matrix, dtype=np.float64)
    if m.ndim == 1:
        m = m[None, :]
    if m.size == 0:
        return np.empty(0, dtype=np.float64), np.zeros(m.shape[0], dtype=np.int64), 0
    med = np.median(m, axis=1, keepdims=True)
    mad = np.median(np.abs(m - med), axis=1, keepdims=True)
    sigma = 1.4826 * mad
    with np.errstate(divide="ignore", invalid="ignore"):
        keep = np.where(sigma > 0, np.abs(m - med) <= k * sigma, True)
    removed_per_row = (~keep).sum(axis=1).astype(np.int64)
    return m[keep], removed_per_row, int(m.size)


def _split_psrfits_segment(segment: np.ndarray, phase_bins: int) -> tuple[list[np.ndarray], int]:
    """Reshape one SUBINT payload portion into (n_series, <=phase_bins) rows."""
    n = int(segment.size)
    if n == 0:
        return [], 0
    if phase_bins <= 0:
        return [segment.reshape(1, -1)], 0
    n_full = n // phase_bins
    rem = n % phase_bins
    rows: list[np.ndarray] = []
    if n_full:
        rows.append(segment[: n_full * phase_bins].reshape(n_full, phase_bins))
    dropped = 0
    if rem >= 2:
        rows.append(segment[n_full * phase_bins:].reshape(1, rem))
    elif rem == 1:
        dropped = 1  # single sample has no difference partner
    return rows, dropped


def _segment_matrices(segment: np.ndarray, adapter: str, md: Any) -> tuple[list[np.ndarray], dict]:
    """Return a list of 2-D (n_series, n_points) matrices for one block segment."""
    info: dict[str, Any] = {"segment_samples": int(segment.size)}
    if segment.size == 0:
        return [], info
    if adapter == "psrfits":
        phase_bins = int(getattr(md, "phase_bins", 0) or 0)
        rows, dropped = _split_psrfits_segment(segment, phase_bins)
        info.update({
            "layout": "(subint, pol, channel, phase_bin)",
            "series_definition": "each (pol, channel) row within a SUBINT; difference along phase_bin",
            "phase_bins": phase_bins,
            "series_rows": int(sum(r.shape[0] for r in rows)),
            "partial_series_rows": int(sum(1 for r in rows if r.shape[1] < phase_bins)) if phase_bins else 0,
            "dropped_single_sample_tail": int(dropped),
        })
        return rows, info
    if adapter == "fil":
        nchans = int(getattr(md, "channels", 1) or 1)
        nifs = int(getattr(md, "pols", 1) or 1)
        frame = max(1, nchans * nifs)
        n_frames = int(segment.size) // frame
        info.update({
            "layout": "SIGPROC filterbank scalar stream, file order [time, if, channel]",
            "series_definition": "each (if, channel) series over time",
            "frame_scalars": frame,
            "time_frames": n_frames,
            "dropped_incomplete_frame_scalars": int(segment.size - n_frames * frame),
        })
        if n_frames < 2:
            return [], info
        mat = segment[: n_frames * frame].reshape(n_frames, frame).T
        info["series_rows"] = int(mat.shape[0]) if not isinstance(mat, list) else int(sum(m.shape[0] for m in mat))
        return [mat], info
    if adapter == "sigmf":
        components = int(getattr(md, "pols", 1) or 1)
        info["layout"] = "SigMF frames (complex I/Q interleaved as two pol rows when components=2)"
        info["components_per_sample"] = components
        if components == 2 and segment.size % 2 == 0:
            mat = segment.reshape(-1, 2).T
            info["series_rows"] = 2
            return [mat], info
        mat = segment.reshape(1, -1)
        info["series_rows"] = 1
        return [mat], info
    if adapter == "ctpa":
        phase_bins = int(getattr(md, "phase_bins", 0) or 0)
        if phase_bins > 0 and segment.size >= phase_bins:
            n_full = int(segment.size // phase_bins)
            rows = segment[: n_full * phase_bins].reshape(n_full, phase_bins)
            dropped = int(segment.size - n_full * phase_bins)
        else:
            rows = segment.reshape(1, -1)
            dropped = 0
        info.update({
            "layout": "(profile_array, phase_bin) for CTPA DR1 integrated polarization profiles",
            "series_definition": (
                "each Stokes/angle profile array (I/L/V/psi/psi_err) as a phase-bin series; "
                "first difference along phase_bin; processed integrated profile, not raw time series"),
            "phase_bins": phase_bins,
            "series_rows": int(rows.shape[0]),
            "dropped_trailing_samples": dropped,
        })
        return [rows], info
    # Generic fallback: treat as one long time series.
    info.update({"layout": "flat payload treated as one time series", "series_rows": 1})
    return [segment.reshape(1, -1)], info


def purify_payload(data: np.ndarray, *, adapter_name: str = "psrfits",
                   pols: int = 1, channels: int = 1, phase_bins: int = 0,
                   block_slices: Optional[list[dict]] = None,
                   mad_k: float = 4.0, input_sample_dtype: Optional[str] = None) -> dict:
    """Purify raw payload values that have already been separated from headers.

    ``block_slices`` optionally splits ``data`` at block/SUBINT boundaries.  Each
    segment is arranged into per-series rows (see ``_segment_matrices``), DC is
    removed per row, first differences are taken along the phase/time axis, and
    per-row median/MAD clipping rejects RFI spikes.  Kept values are written as
    little-endian int16 bytes.

    Returns ``{"raw_bytes": bytes, "usable_entropy_bytes": int, "stats": dict}``.
    """
    arr = np.asarray(data)
    if arr.ndim != 1:
        arr = arr.ravel()
    if arr.size == 0:
        raise ValueError("cannot purify empty payload")

    class _MiniMeta:
        pass

    md = _MiniMeta()
    md.pols = int(pols)
    md.channels = int(channels)
    md.phase_bins = int(phase_bins)

    if block_slices:
        lengths = [int(s.get("n_samples_taken", 0)) for s in block_slices]
        if sum(lengths) != arr.size:
            lengths = [arr.size]
            segments_meta = [{"block_index": 0}]
        else:
            segments_meta = list(block_slices)
    else:
        lengths = [arr.size]
        segments_meta = [{"block_index": 0}]

    # Infer whether source samples are integer or floating point.
    kind = None
    dt_str = input_sample_dtype
    if dt_str is None:
        dt_str = str(arr.dtype)
    try:
        kind = np.dtype(dt_str).kind
    except Exception:
        kind = "i" if adapter_name in ("psrfits", "fil") else "f"
    if np.issubdtype(arr.dtype, np.floating) or np.issubdtype(arr.dtype, np.complexfloating):
        kind = "f" if not np.issubdtype(arr.dtype, np.complexfloating) else "c"
    is_integer_source = kind in ("i", "u")

    clean_parts: list[np.ndarray] = []
    per_block: list[dict] = []
    worst_series: list[dict] = []
    total_raw = int(arr.size)
    total_after_prep = 0
    total_outliers = 0
    total_diff_dropped = 0
    total_series = 0
    series_with_outliers = 0
    shape_notes: list[dict] = []

    cursor = 0
    for si, (seglen, smeta) in enumerate(zip(lengths, segments_meta)):
        seg = arr[cursor:cursor + seglen]
        cursor += seglen
        b_index = int(smeta.get("block_index", si))
        mats, layout_info = _segment_matrices(seg, adapter_name, md)
        layout_info["block_index"] = b_index
        shape_notes.append(layout_info)

        block_raw = int(seg.size)
        block_after_prep = 0
        block_kept = 0
        block_outliers = 0
        block_series = 0
        block_series_outliers = 0
        series_counter_base = 0

        for mat in mats:
            if mat.shape[1] < 2:
                continue
            y = remove_dc(mat, axis=-1)
            y = first_difference(y, axis=-1)
            clean, removed_per_row, n_before = _series_mad_clip(y, mad_k)
            n_after = int(clean.size)
            n_removed = int(removed_per_row.sum())
            clean_parts.append(clean)
            block_after_prep += int(n_before)
            total_after_prep += int(n_before)
            block_kept += n_after
            block_outliers += n_removed
            total_outliers += n_removed
            n_series = int(mat.shape[0])
            total_series += n_series
            block_series += n_series
            n_affected = int(np.count_nonzero(removed_per_row))
            series_with_outliers += n_affected
            block_series_outliers += n_affected
            for r in np.nonzero(removed_per_row)[0]:
                rem = int(removed_per_row[r])
                frac = rem / float(mat.shape[1])
                entry = {
                    "block_index": b_index,
                    "series_index_in_block": int(series_counter_base + int(r)),
                    "series_length": int(mat.shape[1]),
                    "outliers_removed": rem,
                    "outlier_fraction": round(frac, 6),
                }
                if adapter_name == "psrfits" and int(md.channels) > 0:
                    entry["pol_index"] = int(entry["series_index_in_block"] // int(md.channels))
                    entry["channel_index"] = int(entry["series_index_in_block"] % int(md.channels))
                worst_series.append(entry)
            series_counter_base += n_series

        # Difference-boundary samples = raw segment samples that did not enter differencing.
        diff_dropped = max(0, block_raw - int(sum(m.shape[0] * (m.shape[1] - 1) for m in mats if m.shape[1] >= 2)))
        per_block.append({
            "block_index": b_index,
            "raw_samples": block_raw,
            "after_dc_difference_samples": block_after_prep,
            "kept_samples": block_kept,
            "outliers_removed": block_outliers,
            "outlier_fraction": round(block_outliers / float(block_after_prep), 8) if block_after_prep else 0.0,
            "series_count": block_series,
            "series_with_outliers": block_series_outliers,
            "difference_boundary_or_unused_samples": int(diff_dropped),
            "layout": layout_info,
        })
        total_diff_dropped += int(diff_dropped)

    if not clean_parts:
        raise ValueError(
            "purification produced no differenced samples (payload too short for the selected series layout)")

    values = np.concatenate(clean_parts)
    total_kept = int(values.size)

    # Integer payloads: differences are (up to float rounding) exact integers.
    # Floating-point payloads (SigMF float/complex, .fil 32-bit float): scale robustly
    # before int16 quantisation so small physical fluctuations are not rounded to zero.
    quant_mode = "direct_round_to_int16"
    scale = 1.0
    if not is_integer_source:
        med = float(np.median(values))
        mad = float(np.median(np.abs(values - med)))
        sigma = 1.4826 * mad
        if sigma > 0:
            scale = 2048.0 / sigma
            quant_mode = "robust_mad_scaled_float_to_int16"
        else:
            quant_mode = "float_direct_round_to_int16"
    raw_bytes, quant_info = quantize_residuals(values, dtype="<i2", scale=scale)

    worst_series.sort(key=lambda d: (-d["outlier_fraction"], -d["outliers_removed"]))
    adapter_notes = {
        "psrfits": "PSRFITS SUBINT DATA payload only (headers skipped by source adapter); int16 big-endian file order reshaped per (pol, channel) rows over phase_bin.",
        "fil": "SIGPROC filterbank payload after HEADER_END; scalar stream reordered to per-channel series over time.",
        "sigmf": "SigMF data payload only; complex components treated as separate series over time.",
        "ctpa": (
            "CTPA DR1 processed integrated polarization profile arrays (I/L/V/psi/psi_err; 2048 phase bins each); "
            "float64 values robustly MAD-scaled before int16 quantisation; NOT raw PSRFITS time series."),
    }
    stats = {
        "method": "per-series mean removal -> first difference along phase/time -> per-series median +/- k*1.4826*MAD clipping -> little-endian int16 bytes",
        "mad_k": float(mad_k),
        "sigma_factor": 1.4826,
        "adapter": adapter_name,
        "raw_payload_samples": total_raw,
        "after_dc_difference_samples": total_after_prep,
        "kept_samples": total_kept,
        "outliers_removed": int(total_outliers),
        "outlier_fraction": round(total_outliers / float(total_after_prep), 8) if total_after_prep else 0.0,
        "difference_boundary_or_unused_samples": int(total_diff_dropped),
        "removed_total_vs_raw": int(total_raw - total_kept),
        "retention_fraction": round(total_kept / float(total_raw), 8) if total_raw else 0.0,
        "output_bytes": len(raw_bytes),
        "usable_entropy_bytes": len(raw_bytes),
        "output_dtype": "<i2 (little-endian int16)",
        "quantization": dict(quant_info, mode=quant_mode),
        "dimensions": {
            "pols": int(md.pols), "channels": int(md.channels), "phase_bins": int(md.phase_bins),
            "blocks": len(lengths),
        },
        "series_count": int(total_series),
        "series_with_outliers": int(series_with_outliers),
        "max_series_outlier_fraction": max((w["outlier_fraction"] for w in worst_series), default=0.0),
        "worst_series_top10": worst_series[:10],
        "per_block": per_block,
        "shape_notes": shape_notes,
        "source_byte_order_note": adapter_notes.get(adapter_name, "parsed payload samples"),
        "header_bytes_included": False,
    }
    return {"raw_bytes": raw_bytes, "usable_entropy_bytes": len(raw_bytes), "stats": stats}


def purify_chunk(chunk, metadata=None, *, adapter_name: Optional[str] = None,
                 mad_k: float = 4.0) -> dict:
    """Purify a ``SourceChunk`` (raw samples already separated from headers)."""
    md = metadata
    if md is None:
        md = getattr(chunk, "metadata", None)
    adapter = adapter_name
    if adapter is None and md is not None:
        adapter = getattr(md, "adapter", None)
    if adapter is None:
        raise ValueError("purify_chunk requires adapter_name or metadata.adapter")
    pols = int(getattr(md, "pols", 1) or 1) if md is not None else 1
    channels = int(getattr(md, "channels", 1) or 1) if md is not None else 1
    phase_bins = int(getattr(md, "phase_bins", 0) or 0) if md is not None else 0
    sample_dtype = getattr(md, "sample_dtype", None) if md is not None else None
    return purify_payload(
        chunk.data, adapter_name=adapter, pols=pols, channels=channels,
        phase_bins=phase_bins, block_slices=chunk.block_slices,
        mad_k=mad_k, input_sample_dtype=sample_dtype,
    )
