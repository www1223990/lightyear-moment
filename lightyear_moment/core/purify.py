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

from ..config import (
    DEFAULT_QUANTIZATION_MODE,
    MOD16_OUTPUT_MODES,
    QUANTIZATION_MODES,
)

LEGACY_QUANTIZATION_MODE = "legacy_int16_clip"
INT32_LOW8_QUANTIZATION_MODE = "int32_diff_low8"
MOD16_WRAP_QUANTIZATION_MODE = "mod16_wrap"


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


def quantize_entropy_residuals(values: np.ndarray, *,
                               quantization_mode: str = DEFAULT_QUANTIZATION_MODE,
                               scale: float = 1.0,
                               mod16_output: str = "low8") -> tuple[bytes, dict]:
    """Quantise purified residuals under an explicitly selected quantisation mode.

    ``legacy_int16_clip`` (default) is byte-identical to the historical
    ``quantize_residuals(..., dtype="<i2")`` path: residuals are rounded and
    clipped to signed int16, producing two little-endian bytes per residual.
    The opt-in non-clipping modes deliberately do **not** clip:

    - ``int32_diff_low8``: round to an exact integer within int32 range,
      store little-endian int32 and emit its low byte (1 byte/residual).
    - ``mod16_wrap``: round to an exact integer and map modulo 65536 to a
      uint16 (two's-complement wrap), then emit either the low byte
      (``mod16_output="low8"``, 1 byte/residual) or the complete little-endian
      uint16 bytes (``mod16_output="u16le"``, 2 bytes/residual).

    New modes record the residual range, zero clipping count, byte order,
    bit selection and (for wrap) the number of values that actually wrapped.
    """
    if quantization_mode not in QUANTIZATION_MODES:
        raise ValueError(
            f"unknown quantization_mode {quantization_mode!r}; "
            f"expected one of {QUANTIZATION_MODES}")
    if mod16_output not in MOD16_OUTPUT_MODES:
        raise ValueError(
            f"unknown mod16_output {mod16_output!r}; expected one of {MOD16_OUTPUT_MODES}")
    if quantization_mode != MOD16_WRAP_QUANTIZATION_MODE and mod16_output != "low8":
        raise ValueError("mod16_output is only applicable when quantization_mode='mod16_wrap'")

    v = np.asarray(values, dtype=np.float64).ravel()
    s = float(scale)

    if quantization_mode == LEGACY_QUANTIZATION_MODE:
        raw_bytes, info = quantize_residuals(v, dtype="<i2", scale=s)
        info.update({
            "quantization_mode": quantization_mode,
            "storage_dtype": "<i2",
            "clipped_count": int(info.get("saturated", 0)),
            "bytes_per_residual": 2,
            "bit_selection": (
                "all 16 bits of each little-endian int16 residual; values outside "
                "[-32768, 32767] are clipped (historical legacy mode)"),
        })
        if v.size:
            scaled = v * s
            rounded = np.rint(scaled)
            info.update({
                "residual_min": float(np.min(v)),
                "residual_max": float(np.max(v)),
                "scaled_min": float(np.min(scaled)),
                "scaled_max": float(np.max(scaled)),
                "rounded_min": int(np.min(rounded)),
                "rounded_max": int(np.max(rounded)),
                "max_abs_rounding_error": float(np.max(np.abs(scaled - rounded))),
            })
        return raw_bytes, info

    if v.size == 0:
        return b"", {
            "dtype": "<i4" if quantization_mode == INT32_LOW8_QUANTIZATION_MODE else "<u2",
            "storage_dtype": "<i4" if quantization_mode == INT32_LOW8_QUANTIZATION_MODE else "<u2",
            "output_dtype": (
                "uint8 stream (low 8 bits per int32 residual; 1 byte/residual)"
                if quantization_mode == INT32_LOW8_QUANTIZATION_MODE
                else (
                    "uint8 stream (low 8 bits per wrapped uint16 residual; 1 byte/residual)"
                    if mod16_output == "low8"
                    else "little-endian uint16 wrapped residual bytes (2 bytes/residual)")),
            "byte_order": "little-endian",
            "itemsize_bytes": 4 if quantization_mode == INT32_LOW8_QUANTIZATION_MODE else 2,
            "scale": s,
            "values": 0,
            "saturated": 0,
            "clipped_count": 0,
            "quantization_mode": quantization_mode,
            "bytes_per_residual": (
                1 if quantization_mode == INT32_LOW8_QUANTIZATION_MODE or mod16_output == "low8" else 2),
            "mod16_output": mod16_output if quantization_mode == MOD16_WRAP_QUANTIZATION_MODE else None,
            "bit_selection": (
                "low 8 bits (LSB byte, bits 0-7) of little-endian int32 rounded residual"
                if quantization_mode == INT32_LOW8_QUANTIZATION_MODE
                else (
                    "low 8 bits of uint16 modulo-65536 wrapped residual (LSB byte)"
                    if mod16_output == "low8"
                    else "full 16-bit little-endian uint16 modulo-65536 wrapped residual (low byte then high byte)")),
        }

    scaled = v * s
    if not np.all(np.isfinite(scaled)):
        raise ValueError("cannot quantise non-finite residuals")
    rounded = np.rint(scaled)
    i64_min = int(np.iinfo(np.int64).min)
    i64_max = int(np.iinfo(np.int64).max)
    if float(np.min(rounded)) < float(i64_min) or float(np.max(rounded)) > float(i64_max):
        raise ValueError("rounded residual exceeds int64 range")
    r64 = rounded.astype(np.int64)
    rounded_min = int(r64.min())
    rounded_max = int(r64.max())
    common = {
        "byte_order": "little-endian",
        "scale": s,
        "values": int(v.size),
        "saturated": 0,
        "clipped_count": 0,
        "quantization_mode": quantization_mode,
        "residual_min": float(np.min(v)),
        "residual_max": float(np.max(v)),
        "scaled_min": float(np.min(scaled)),
        "scaled_max": float(np.max(scaled)),
        "rounded_min": rounded_min,
        "rounded_max": rounded_max,
        "max_abs_rounding_error": float(np.max(np.abs(scaled - rounded))),
    }

    if quantization_mode == INT32_LOW8_QUANTIZATION_MODE:
        i32_min = int(np.iinfo(np.int32).min)
        i32_max = int(np.iinfo(np.int32).max)
        if rounded_min < i32_min or rounded_max > i32_max:
            raise ValueError(
                "int32_diff_low8 requires residuals within int32 range; "
                f"rounded range is [{rounded_min}, {rounded_max}]")
        # Round-trip through little-endian int32 storage, then select the LSB byte.
        q_i32 = r64.astype("<i4").astype(np.int64)
        if not np.array_equal(q_i32, r64):
            raise RuntimeError("int32 storage round-trip mismatch")
        low = (q_i32 & 0xFF).astype(np.uint8)
        raw_bytes = low.tobytes()
        stats = dict(common, **{
            "dtype": "<i4",
            "storage_dtype": "<i4",
            "output_dtype": "uint8 stream (low 8 bits per int32 residual; 1 byte/residual)",
            "itemsize_bytes": 4,
            "bytes_per_residual": 1,
            "bit_selection": "low 8 bits (LSB byte, bits 0-7) of little-endian int32 rounded residual; two's-complement modulo 256",
            "int32_min": i32_min,
            "int32_max": i32_max,
            "int32_out_of_range_count": 0,
        })
        return raw_bytes, stats

    # mod16_wrap: uint16 two's-complement wrap, never clipped.
    wrapped = np.mod(r64, 65536).astype(np.uint16)
    low = (wrapped & 0xFF).astype(np.uint8)
    high = (wrapped >> 8).astype(np.uint8)
    wrapped_count = int(np.count_nonzero((r64 < 0) | (r64 > 65535)))
    if mod16_output == "low8":
        raw_bytes = low.tobytes()
        output_dtype = "uint8 stream (low 8 bits per wrapped uint16 residual; 1 byte/residual)"
        bit_selection = "low 8 bits of uint16 modulo-65536 wrapped residual (LSB byte); equivalent to exact integer residual mod 256"
        bytes_per_residual = 1
        output_symbol_dtype = "uint8"
    else:
        out = np.empty(int(wrapped.size) * 2, dtype=np.uint8)
        out[0::2] = low
        out[1::2] = high
        raw_bytes = out.tobytes()
        output_dtype = "little-endian uint16 wrapped residual bytes (2 bytes/residual)"
        bit_selection = "full 16-bit little-endian uint16 modulo-65536 wrapped residual (low byte then high byte)"
        bytes_per_residual = 2
        output_symbol_dtype = "<u2"
    stats = dict(common, **{
        "dtype": "<u2",
        "storage_dtype": "<u2",
        "output_dtype": output_dtype,
        "output_symbol_dtype": output_symbol_dtype,
        "itemsize_bytes": 2,
        "bytes_per_residual": bytes_per_residual,
        "mod16_output": mod16_output,
        "bit_selection": bit_selection,
        "wrap_modulus": 65536,
        "wrapped_min": int(wrapped.min()),
        "wrapped_max": int(wrapped.max()),
        "wrapped_count": wrapped_count,
    })
    return raw_bytes, stats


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
                   mad_k: float = 4.0, input_sample_dtype: Optional[str] = None,
                   quantization_mode: str = DEFAULT_QUANTIZATION_MODE,
                   mod16_output: str = "low8") -> dict:
    """Purify raw payload values that have already been separated from headers.

    ``block_slices`` optionally splits ``data`` at block/SUBINT boundaries.  Each
    segment is arranged into per-series rows (see ``_segment_matrices``), DC is
    removed per row, first differences are taken along the phase/time axis, and
    per-row median/MAD clipping rejects RFI spikes.  Kept values are quantised
    by ``quantization_mode`` (default ``legacy_int16_clip``: little-endian int16
    with historical saturation clipping).  Opt-in non-clipping modes are
    ``int32_diff_low8`` and ``mod16_wrap`` (with ``mod16_output`` ``low8`` or
    ``u16le``).

    Returns ``{"raw_bytes": bytes, "usable_entropy_bytes": int, "stats": dict}``.
    """
    if quantization_mode not in QUANTIZATION_MODES:
        raise ValueError(
            f"unknown quantization_mode {quantization_mode!r}; "
            f"expected one of {QUANTIZATION_MODES}")
    if mod16_output not in MOD16_OUTPUT_MODES:
        raise ValueError(
            f"unknown mod16_output {mod16_output!r}; expected one of {MOD16_OUTPUT_MODES}")
    if quantization_mode != MOD16_WRAP_QUANTIZATION_MODE and mod16_output != "low8":
        raise ValueError("mod16_output is only applicable when quantization_mode='mod16_wrap'")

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
    # before quantisation so small physical fluctuations are not rounded to zero.
    if quantization_mode == LEGACY_QUANTIZATION_MODE:
        quant_mode = "direct_round_to_int16"
    elif quantization_mode == INT32_LOW8_QUANTIZATION_MODE:
        quant_mode = "direct_int32_diff_low8"
    else:
        quant_mode = "direct_mod16_wrap_low8" if mod16_output == "low8" else "direct_mod16_wrap_u16le"
    scale = 1.0
    if not is_integer_source:
        med = float(np.median(values))
        mad = float(np.median(np.abs(values - med)))
        sigma = 1.4826 * mad
        if sigma > 0:
            scale = 2048.0 / sigma
            if quantization_mode == LEGACY_QUANTIZATION_MODE:
                quant_mode = "robust_mad_scaled_float_to_int16"
            else:
                quant_mode = f"robust_mad_scaled_float_to_{quantization_mode}"
                if quantization_mode == MOD16_WRAP_QUANTIZATION_MODE:
                    quant_mode += f"_{mod16_output}"
        else:
            if quantization_mode == LEGACY_QUANTIZATION_MODE:
                quant_mode = "float_direct_round_to_int16"
            else:
                quant_mode = f"float_direct_round_to_{quantization_mode}"
                if quantization_mode == MOD16_WRAP_QUANTIZATION_MODE:
                    quant_mode += f"_{mod16_output}"
    raw_bytes, quant_info = quantize_entropy_residuals(
        values, quantization_mode=quantization_mode, scale=scale,
        mod16_output=mod16_output if quantization_mode == MOD16_WRAP_QUANTIZATION_MODE else "low8",
    )
    if quantization_mode == LEGACY_QUANTIZATION_MODE:
        method_text = (
            "per-series mean removal -> first difference along phase/time -> "
            "per-series median +/- k*1.4826*MAD clipping -> little-endian int16 bytes")
        output_dtype_text = "<i2 (little-endian int16)"
    else:
        method_text = (
            "per-series mean removal -> first difference along phase/time -> "
            "per-series median +/- k*1.4826*MAD clipping -> "
            f"{quant_info['output_dtype']} [{quantization_mode}]")
        output_dtype_text = quant_info["output_dtype"]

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
        "method": method_text,
        "quantization_mode": quantization_mode,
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
        "output_dtype": output_dtype_text,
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
                 mad_k: float = 4.0,
                 quantization_mode: str = DEFAULT_QUANTIZATION_MODE,
                 mod16_output: str = "low8") -> dict:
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
        quantization_mode=quantization_mode, mod16_output=mod16_output,
    )
