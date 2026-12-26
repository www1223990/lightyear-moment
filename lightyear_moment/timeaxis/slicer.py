"""Time-range and data-length slicing logic for any SourceAdapter."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from ..sources.base import (
    SourceAdapter, SourceChunk, SourceError,
    SECONDS_PER_DAY, iso_to_mjd, mjd_to_iso,
)

_TIME_EPS_DAYS = 2e-8  # ~1.7 ms (covers ISO millisecond truncation/rounding, e.g. FAST 1.9 s archives)


class SliceError(ValueError):
    """Raised for invalid or out-of-coverage slice requests."""


def parse_time_to_mjd(value: Any) -> float:
    """Parse an ISO8601 UTC string, 'MJD <number>' string or numeric MJD."""
    if isinstance(value, (int, float, np.number)):
        return float(value)
    s = str(value).strip()
    if s.lower().startswith("mjd"):
        try:
            return float(s[3:].strip())
        except ValueError as exc:
            raise SliceError(f"invalid MJD time value: {value!r}") from exc
    try:
        return iso_to_mjd(s)
    except Exception as exc:
        raise SliceError(f"invalid ISO8601 UTC time value: {value!r} ({exc})") from exc


def estimate_raw_samples_for_digits(
    n_digits: int,
    bytes_per_sample: int = 2,
    chunk_bytes: int = 64,
    digest_bytes: int = 32,
    acceptance: float = 252.0 / 256.0,
    margin_blocks: int = 64,
) -> dict:
    """Reverse-estimate raw samples needed to output ``n_digits`` digits.

    Whitening consumes ``chunk_bytes`` raw bytes per ``digest_bytes`` output
    bytes (SHA-256 counter mode).  Rejection sampling for d6/d10 accepts
    252/256 of bytes.  Extra ``margin_blocks`` digest blocks are added.
    """
    if n_digits <= 0:
        raise SliceError("output_digits must be positive")
    whitened_accept_need = int(np.ceil(n_digits / acceptance))
    whitened_with_margin = whitened_accept_need + margin_blocks * digest_bytes
    n_hash_blocks = int(np.ceil(whitened_with_margin / digest_bytes))
    raw_bytes_needed = n_hash_blocks * chunk_bytes
    raw_samples_needed = int(np.ceil(raw_bytes_needed / bytes_per_sample))
    return {
        "output_digits": int(n_digits),
        "acceptance_rate": round(acceptance, 6),
        "whitened_bytes_for_accepts": whitened_accept_need,
        "whitened_bytes_with_margin": whitened_with_margin,
        "hash_blocks": n_hash_blocks,
        "raw_bytes_needed": raw_bytes_needed,
        "bytes_per_sample": bytes_per_sample,
        "raw_samples_needed": raw_samples_needed,
        "formula": "raw_samples = ceil(ceil((ceil(digits/acceptance)+margin_blocks*digest_bytes)/digest_bytes)*chunk_bytes/bytes_per_sample)",
    }


@dataclass
class SliceSpec:
    start_time: Any = None                 # ISO8601 UTC string / numeric or "MJD ..." / None
    end_time: Any = None                   # mutually exclusive with data_length/duration_seconds/output_digits
    data_length: Optional[int] = None      # length in data_length_unit
    data_length_unit: str = "samples"      # samples | bytes | subints | blocks
    duration_seconds: Optional[float] = None
    output_digits: Optional[int] = None
    allow_phase_extrapolation: bool = False

    def __post_init__(self):
        ends = [self.end_time is not None, self.data_length is not None,
                self.duration_seconds is not None, self.output_digits is not None]
        if sum(ends) > 1:
            raise SliceError(
                "end conditions are mutually exclusive: use only one of "
                "end_time / data_length / duration_seconds / output_digits")
        if self.data_length_unit not in ("samples", "bytes", "subints", "blocks"):
            raise SliceError("data_length_unit must be one of samples|bytes|subints|blocks")
        if self.data_length is not None and self.data_length <= 0:
            raise SliceError("data_length must be positive")
        if self.duration_seconds is not None and self.duration_seconds <= 0:
            raise SliceError("duration_seconds must be positive")
        if self.output_digits is not None and self.output_digits <= 0:
            raise SliceError("output_digits must be positive")

    def to_dict(self) -> dict:
        return {
            "start_time": str(self.start_time) if self.start_time is not None else None,
            "end_time": str(self.end_time) if self.end_time is not None else None,
            "data_length": self.data_length,
            "data_length_unit": self.data_length_unit,
            "duration_seconds": self.duration_seconds,
            "output_digits": self.output_digits,
            "allow_phase_extrapolation": self.allow_phase_extrapolation,
        }


@dataclass
class SliceResult:
    chunk: SourceChunk
    summary: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = dict(self.summary)
        d["chunk"] = self.chunk.summary()
        return d


def _round_mjd(mjd: float) -> float:
    return round(float(mjd), 10)


def _build_summary(adapter: SourceAdapter, spec: SliceSpec, chunk: SourceChunk, *,
                   requested_start_mjd, requested_end_mjd,
                   selection: str, time_end_approximate: bool,
                   extrapolation_note: Optional[str], extra: Optional[dict] = None) -> dict:
    md = adapter.metadata
    idx = chunk.block_indices
    s = {
        "source_id": md.source_id,
        "request": spec.to_dict(),
        "requested_start_utc": mjd_to_iso(requested_start_mjd) if requested_start_mjd is not None else None,
        "requested_start_mjd": _round_mjd(requested_start_mjd) if requested_start_mjd is not None else None,
        "requested_end_utc": mjd_to_iso(requested_end_mjd) if requested_end_mjd is not None else None,
        "requested_end_mjd": _round_mjd(requested_end_mjd) if requested_end_mjd is not None else None,
        "actual_start_utc": chunk.start_utc,
        "actual_start_mjd": _round_mjd(chunk.start_mjd),
        "actual_end_utc": chunk.end_utc,
        "actual_end_mjd": _round_mjd(chunk.end_mjd),
        "actual_duration_seconds": round((chunk.end_mjd - chunk.start_mjd) * SECONDS_PER_DAY, 6),
        "subint_index_range": {
            "first": int(min(idx)) if idx else None,
            "last": int(max(idx)) if idx else None,
            "count": len(idx),
        },
        "block_indices": list(idx),
        "block_slices": chunk.block_slices,
        "n_blocks_selected": len(idx),
        "n_raw_samples": chunk.n_raw_samples,
        "n_raw_bytes": chunk.n_raw_bytes,
        "sample_dtype": chunk.sample_dtype,
        "phase_extrapolated": chunk.phase_extrapolated,
        "time_selection": selection,
        "time_end_approximate": bool(time_end_approximate),
        "extrapolation_note": extrapolation_note,
        "available_coverage": {
            "start_utc": md.start_utc, "end_utc": md.end_utc,
            "start_mjd": _round_mjd(md.start_mjd), "end_mjd": _round_mjd(md.end_mjd),
            "duration_seconds": round(md.duration_seconds, 6),
        },
    }
    if extra:
        s.update(extra)
    return s


def _first_block_at_or_after(adapter: SourceAdapter, t_mjd: float) -> int:
    blocks = adapter.metadata.blocks
    for i, b in enumerate(blocks):
        if b.end_mjd is not None and b.end_mjd > t_mjd + _TIME_EPS_DAYS:
            return i
    return len(blocks)


def slice_source(adapter: SourceAdapter, spec: Optional[SliceSpec] = None, *,
                 read_data: bool = True) -> SliceResult:
    """Slice raw samples from ``adapter`` according to ``spec``.

    Returns a SliceResult whose ``chunk`` carries the flat raw sample array and
    whose ``summary`` records actual (not requested) UTC/MJD coverage.

    With ``read_data=False`` the selection/coverage planning is identical but
    the payload array is not loaded; callers can stream the selected
    ``summary["block_slices"]`` directly and avoid holding the full file in
    memory.  The summary still reports the planned raw sample/byte counts.
    """
    if spec is None:
        spec = SliceSpec()
    md = adapter.metadata
    blocks = md.blocks
    if not blocks:
        raise SourceError("source has no data blocks")

    has_time = all(b.start_mjd is not None and b.end_mjd is not None for b in blocks)
    cover_start, cover_end = md.start_mjd, md.end_mjd
    time_requested = any(x is not None for x in (spec.start_time, spec.end_time, spec.duration_seconds))
    if time_requested and not has_time:
        raise SliceError(
            "source metadata has no wall-clock UTC/MJD coverage (e.g. SigMF capture without datetime); "
            "time-based slicing is unavailable")

    phase_extrapolated = False
    extrap_note = None

    # ---------------- resolve requested start ----------------
    if spec.start_time is not None:
        req_start = parse_time_to_mjd(spec.start_time)
    else:
        req_start = cover_start if has_time else None

    if has_time and req_start is not None:
        if req_start < cover_start - _TIME_EPS_DAYS or req_start > cover_end + _TIME_EPS_DAYS:
            if not spec.allow_phase_extrapolation:
                raise SliceError(
                    f"requested start_time {mjd_to_iso(req_start)} (MJD {req_start:.8f}) is outside "
                    f"real observation coverage [{md.start_utc} (MJD {cover_start:.8f}) .. "
                    f"{md.end_utc} (MJD {cover_end:.8f})]. No data exist for that time; refusing to fabricate.")
            phase_extrapolated = True
            extrap_note = (
                "requested start_time is outside real coverage; clipped to available real observation "
                "and marked phase_extrapolated=True (data are NOT from the requested timestamp).")
            req_start = cover_start if req_start < cover_start else cover_start

    # ---------------- resolve requested end ----------------
    req_end = None
    mode = "full"
    partial_target_samples = None
    extra_info: dict = {}

    if spec.end_time is not None:
        if not has_time:
            raise SliceError("end_time requires wall-clock coverage")
        req_end = parse_time_to_mjd(spec.end_time)
        if req_end <= req_start:
            raise SliceError("end_time must be later than start_time")
        mode = "time_window"
    elif spec.duration_seconds is not None:
        if not has_time:
            raise SliceError("duration_seconds requires wall-clock coverage")
        req_end = req_start + float(spec.duration_seconds) / SECONDS_PER_DAY
        mode = "duration"
    elif spec.data_length is not None:
        mode = "data_length_" + spec.data_length_unit
    elif spec.output_digits is not None:
        mode = "output_digits"
        est = estimate_raw_samples_for_digits(spec.output_digits, bytes_per_sample=adapter.bytes_per_sample)
        extra_info["output_digits_estimate"] = est
        partial_target_samples = est["raw_samples_needed"]
    else:
        if has_time:
            req_end = cover_end
            mode = "full_coverage"
        else:
            mode = "full_coverage_all_blocks"

    # ---------------- time-window modes: coverage checks ----------------
    if req_end is not None and has_time:
        contained = (req_start >= cover_start - _TIME_EPS_DAYS) and (req_end <= cover_end + _TIME_EPS_DAYS)
        if not contained:
            if not spec.allow_phase_extrapolation:
                raise SliceError(
                    f"requested window [{mjd_to_iso(req_start)} .. {mjd_to_iso(req_end)}] is outside or extends "
                    f"beyond real observation coverage [{md.start_utc} .. {md.end_utc}] "
                    f"(MJD {cover_start:.8f} .. {cover_end:.8f}). Refusing to fabricate data; "
                    f"set allow_phase_extrapolation=True to clip to real coverage and mark phase_extrapolated.")
            phase_extrapolated = True
            span = req_end - req_start
            win_start = max(req_start, cover_start)
            win_end = min(req_end, cover_end)
            if win_end <= win_start + _TIME_EPS_DAYS:
                # no overlap at all: take the earliest real window of the same length
                win_start = cover_start
                win_end = min(cover_start + span, cover_end)
            extrap_note = (
                "requested time window is outside or only partly inside real coverage; clipped to the "
                "available real observation window and marked phase_extrapolated=True "
                "(data are NOT from the requested timestamp).")
            req_start, req_end = win_start, win_end
            extra_info["clipped_requested_window"] = True

    # ---------------- select blocks & slices ----------------
    block_slices: list[dict] = []
    time_end_approximate = False
    selection = ""

    if req_end is not None and has_time:
        # time window or full coverage -> whole blocks overlapping [start, end)
        sel = [i for i, b in enumerate(blocks)
               if b.end_mjd > req_start + _TIME_EPS_DAYS and b.start_mjd < req_end - _TIME_EPS_DAYS]
        if not sel:
            raise SliceError(
                f"no data blocks intersect requested window [{mjd_to_iso(req_start)} .. {mjd_to_iso(req_end)}]")
        for i in sel:
            b = blocks[i]
            block_slices.append({
                "block_index": i, "start_sample_in_block": 0, "stop_sample_in_block": b.n_samples,
                "n_samples_taken": b.n_samples, "truncated": False,
                "block_start_utc": b.start_utc, "block_end_utc": b.end_utc,
            })
        selection = f"{mode}: whole blocks overlapping the requested time window (subint/block granularity)"
        actual_start_mjd = blocks[sel[0]].start_mjd
        actual_end_mjd = blocks[sel[-1]].end_mjd
    else:
        # sequential modes: data_length / output_digits / full all blocks
        if has_time:
            start_idx = _first_block_at_or_after(adapter, req_start)
            if start_idx >= len(blocks):
                if not spec.allow_phase_extrapolation:
                    raise SliceError(
                        f"start_time {mjd_to_iso(req_start)} is at/after the end of real coverage ({md.end_utc})")
                phase_extrapolated = True
                extrap_note = ("start_time is at/after end of real coverage; clipped to earliest real block "
                               "and marked phase_extrapolated=True (data are NOT from requested time).")
                start_idx = 0
                req_start = blocks[0].start_mjd
        else:
            start_idx = 0

        if mode in ("data_length_subints", "data_length_blocks"):
            n_take = int(spec.data_length)
            if start_idx + n_take > len(blocks):
                raise SliceError(
                    f"requested {n_take} blocks starting at block {start_idx} exceeds available "
                    f"{len(blocks) - start_idx} blocks (total {len(blocks)})")
            sel = list(range(start_idx, start_idx + n_take))
            for i in sel:
                b = blocks[i]
                block_slices.append({
                    "block_index": i, "start_sample_in_block": 0, "stop_sample_in_block": b.n_samples,
                    "n_samples_taken": b.n_samples, "truncated": False,
                    "block_start_utc": b.start_utc, "block_end_utc": b.end_utc,
                })
            selection = f"{mode}: {n_take} consecutive whole blocks from start_time"
            actual_start_mjd = blocks[sel[0]].start_mjd if has_time else 0.0
            actual_end_mjd = blocks[sel[-1]].end_mjd if has_time else 0.0
        else:
            # determine how many raw samples needed
            if mode == "data_length_samples":
                need = int(spec.data_length)
            elif mode == "data_length_bytes":
                need = int(np.ceil(int(spec.data_length) / adapter.bytes_per_sample))
            elif mode == "output_digits":
                need = int(partial_target_samples)
            else:  # full_coverage_all_blocks or full sequential
                need = None

            remaining = need
            sel = []
            for i in range(start_idx, len(blocks)):
                b = blocks[i]
                if remaining is None:
                    take = b.n_samples
                else:
                    if remaining <= 0:
                        break
                    take = min(remaining, b.n_samples)
                truncated = take < b.n_samples
                block_slices.append({
                    "block_index": i, "start_sample_in_block": 0, "stop_sample_in_block": int(take),
                    "n_samples_taken": int(take), "truncated": bool(truncated),
                    "block_total_samples": b.n_samples,
                    "block_start_utc": b.start_utc, "block_end_utc": b.end_utc,
                })
                sel.append(i)
                if remaining is not None:
                    remaining -= take
                    if remaining <= 0:
                        break
            if need is not None and remaining and remaining > 0:
                available = sum(blocks[i].n_samples for i in range(start_idx, len(blocks)))
                raise SliceError(
                    f"insufficient raw data: requested {need} samples "
                    f"({spec.data_length_unit if spec.data_length is not None else 'output_digits'}), "
                    f"only {available} raw samples available from chosen start")
            if not sel:
                raise SliceError("no samples selected")
            selection = f"{mode}: sequential from first block at/after start_time" + \
                        (" (last block truncated by raw sample count)" if block_slices[-1]["truncated"] else "")
            actual_start_mjd = blocks[sel[0]].start_mjd if has_time else 0.0
            if has_time:
                last_b = blocks[sel[-1]]
                last_sl = block_slices[-1]
                if last_sl["truncated"]:
                    frac = last_sl["n_samples_taken"] / float(last_b.n_samples) if last_b.n_samples else 0.0
                    actual_end_mjd = last_b.start_mjd + frac * (last_b.end_mjd - last_b.start_mjd)
                    time_end_approximate = True
                else:
                    actual_end_mjd = last_b.end_mjd
            else:
                actual_end_mjd = 0.0

    # ---------------- read data ----------------
    planned_samples = int(sum(int(sl["n_samples_taken"]) for sl in block_slices))
    if read_data:
        parts = [adapter.read_block(sl["block_index"], sl["start_sample_in_block"], sl["stop_sample_in_block"])
                 for sl in block_slices]
        data = np.concatenate(parts) if len(parts) > 1 else parts[0].copy()
    else:
        # Lightweight placeholder array with the correct, endian-normalised dtype.
        try:
            dt = np.dtype(md.sample_dtype).newbyteorder("=")
        except Exception:
            dt = np.dtype("<i2")
        data = np.empty(0, dtype=dt)

    if has_time:
        start_utc = mjd_to_iso(actual_start_mjd)
        end_utc = mjd_to_iso(actual_end_mjd)
        start_mjd_out, end_mjd_out = actual_start_mjd, actual_end_mjd
    else:
        start_utc = end_utc = "unknown"
        start_mjd_out = end_mjd_out = 0.0

    chunk = SourceChunk(
        source_id=md.source_id,
        chunk_id=0,
        start_mjd=start_mjd_out, end_mjd=end_mjd_out,
        start_utc=start_utc, end_utc=end_utc,
        block_indices=sel,
        block_slices=block_slices,
        data=data,
        sample_dtype=str(data.dtype),
        byte_order=md.byte_order,
        phase_extrapolated=phase_extrapolated,
        metadata={
            "requested_mode": mode,
            "time_selection": selection,
            "partial_last_block": bool(block_slices[-1]["truncated"]),
            "time_end_approximate": bool(time_end_approximate),
            "raw_note": "flat samples in file order; for PSRFITS fold-mode a block is one SUBINT (NPOL*NCHAN*NBIN samples)",
        },
    )

    summary = _build_summary(
        adapter, spec, chunk,
        requested_start_mjd=req_start, requested_end_mjd=req_end,
        selection=selection, time_end_approximate=time_end_approximate,
        extrapolation_note=extrap_note, extra=extra_info,
    )
    if not read_data:
        # Keep summary counts truthful even though chunk.data is not loaded.
        summary["n_raw_samples"] = planned_samples
        summary["n_raw_bytes"] = planned_samples * int(adapter.bytes_per_sample)
        summary["payload_loaded"] = False
    else:
        summary["payload_loaded"] = True
    # mode-specific extra fields
    if spec.output_digits is not None:
        summary["requested_digits"] = spec.output_digits
        summary["estimated_raw_samples"] = extra_info.get("output_digits_estimate", {}).get("raw_samples_needed")
    if spec.data_length is not None:
        summary["requested_data_length"] = spec.data_length
        summary["requested_data_length_unit"] = spec.data_length_unit

    return SliceResult(chunk=chunk, summary=summary)