"""Unified persistent-state multi-source generator (fifth-stage integration).

Verified core pieces from ``lightyear_moment`` are reused unchanged:
  * cryptographic block formula ``sha256_counter_whiten_v2``:
      SHA256(domain_sep || raw_chunk_64B || salt || counter_be64)
  * unbiased rejection mapping ``generate_dice`` (b < 252 accepted, die=b%6+1).

What this module adds is state management and source adapters:
  * per-source persistent counter, pending raw/whitened bytes, processed
    observation identities and segment records;
  * exact identity-based deduplication (timestamps for 1-minute time series;
    file SHA-256 + SUBINT/event identity for static/event sources);
  * no gap filling, no interpolation, no repeated input to satisfy a request;
  * failures (insufficient new data, out-of-order input) leave the committed
    state untouched.

The legacy cloud phase3/phase4 domain-separation label is kept explicitly so
existing state counters remain continuous and phase4 outputs are reproducible.
The local pulsar pipeline's v1 domain label is also unchanged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..core.map_digits import (
    format_values, generate_decimal_digits, generate_dice, generate_range,
)
from .sources import (
    LEGACY_WHITEN_DOMAIN, PUBLIC_REPRO_SALT, SALT_DERIVATION,
    SOURCE_NAMES, SOURCE_SPECS, LoadedSource, Observation,
    iso_precise, iso_seconds, load_source, parse_utc, resolve_data_root,
)

STATE_VERSION = 4
CHUNK_BYTES = 64
DIGEST_BYTES = 32
VALUES_PER_BLOCK = CHUNK_BYTES // 8
MAX_COUNT = 100_000_000
DEFAULT_STATE_DIR_NAME = "multisource_state"
OUTPUT_FORMATS = ("decimal", "dice", "range")

# Legacy cloud phase3/phase4 timing/derivation notes.
CLOUD_STATE_VERSION = 3


class InsufficientSourceData(ValueError):
    """Raised when requested digits exceed whitened output from real inputs.

    ``details`` carries the exact batch quantities so callers can display why
    the request was rejected.  No repeated input and no state commit occurs.
    """

    def __init__(self, message: str, details: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.details = details or {}


class OutOfOrderIngestError(ValueError):
    """Raised when new observations are older than the committed segment end."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_state_dir() -> Path:
    env = os.environ.get("LIGHTYEAR_MULTISOURCE_STATE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return Path.home() / "LightyearMoment" / DEFAULT_STATE_DIR_NAME


def state_path(source: str, state_dir: Optional[str | os.PathLike[str]] = None) -> Path:
    if source not in SOURCE_SPECS:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCE_NAMES}")
    d = Path(state_dir).expanduser().resolve() if state_dir else default_state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{source}.json"


def hash_block_with_counter(block64: bytes, counter: int, *,
                            domain_sep: bytes = LEGACY_WHITEN_DOMAIN,
                            salt: bytes = PUBLIC_REPRO_SALT) -> bytes:
    """Exact v2 SHA-256 counter-mode block function with explicit counter.

    Equivalent to block ``counter`` of
    ``core.whiten.sha256_counter_whiten_v2(..., start_counter=0)`` when the
    same domain separation and salt are supplied.
    """
    if len(block64) != CHUNK_BYTES:
        raise ValueError(f"block must be exactly {CHUNK_BYTES} bytes")
    c = int(counter)
    if c < 0 or c >= 2**64:
        raise ValueError("counter out of uint64 range")
    h = hashlib.sha256()
    h.update(bytes(domain_sep))
    h.update(block64)
    h.update(bytes(salt))
    h.update(struct.pack(">Q", c))
    return h.digest()


def default_state(source: str) -> dict[str, Any]:
    if source not in SOURCE_SPECS:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCE_NAMES}")
    spec = SOURCE_SPECS[source]
    now = utc_now_iso()
    return {
        "state_version": STATE_VERSION,
        "source": source,
        "source_class": spec.source_class,
        "tier": spec.tier,
        "identity_policy": spec.notes,
        "input_encoding": _input_encoding(source),
        "algorithm": {
            "whitening": (
                "SHA256(domain_sep || raw_chunk_64B || salt || counter_be64); "
                "counter persisted per source and continuous across batches/segments"),
            "mapping": (
                "lightyear_moment.core.map_digits.generate_{dice,decimal_digits,range} "
                "(unchanged rejection sampling; format selected per request)"),
            "domain_sep_ascii": LEGACY_WHITEN_DOMAIN.decode("ascii"),
            "domain_sep_policy": (
                "legacy cloud phase3/phase4 v2 label retained for state continuity and "
                "phase4 output reproducibility; local pulsar pipeline v1 label unchanged"),
            "salt_derivation": SALT_DERIVATION,
            "public_repro_salt_hex": PUBLIC_REPRO_SALT.hex(),
            "salt_note": "fixed public reproducibility salt; not a secret and not physical entropy",
            "chunk_bytes": CHUNK_BYTES,
            "digest_bytes": DIGEST_BYTES,
            "values_per_block": VALUES_PER_BLOCK,
        },
        "next_counter": 0,
        "blocks_hashed_total": 0,
        "raw_values_ingested_total": 0,
        "physical_units_ingested_total": 0,
        "physical_bytes_presented_total": 0,
        "framing_bytes_presented_total": 0,
        "segments_started_total": 0,
        "current_segment_id": -1,
        "current_segment_last_identity": None,
        "current_segment_last_timestamp_utc": None,
        "segments": [],
        "discarded_segment_tail_bytes_total": 0,
        "pending_raw_b64": "",
        "processed_identities": [],
        "whitened_pending_b64": "",
        "total_digits_generated": 0,
        "created_utc": now,
        "updated_utc": now,
        "last_generation": None,
    }


def _input_encoding(source: str) -> str:
    spec = SOURCE_SPECS[source]
    if spec.source_class == "time_series":
        return "IEEE-754 binary64 little-endian (<f8), 8 bytes/value"
    if spec.source_class == "subintegration_stream":
        return "purified signed int16 little-endian (<i2), 2 bytes/residual"
    return "per-event frame: markers + uint64_be(hit_count) + raw ODF q,t (8B each)"


def _normalize_output_format(out_format: Optional[str], range_min: Any,
                             range_max: Any) -> tuple[str, Optional[int], Optional[int]]:
    """Validate output format and return normalized (format, low, high)."""
    fmt = str(out_format or "dice").strip().lower()
    if fmt not in OUTPUT_FORMATS:
        raise ValueError(f"out_format must be decimal|dice|range, got {out_format!r}")
    if fmt == "range":
        if isinstance(range_min, bool) or isinstance(range_max, bool):
            raise ValueError("range_min and range_max must be integers")
        for value in (range_min, range_max):
            if isinstance(value, float) and not value.is_integer():
                raise ValueError("range_min and range_max must be integers")
        try:
            low = int(range_min)
            high = int(range_max)
        except (TypeError, ValueError) as exc:
            raise ValueError("range format requires integer range_min and range_max") from exc
        if high < low:
            raise ValueError("range_max must be >= range_min")
        return fmt, low, high
    return fmt, None, None


def _output_format_label(fmt: str, low: Optional[int], high: Optional[int]) -> str:
    if fmt == "decimal":
        return "decimal"
    if fmt == "dice":
        return "dice"
    return f"range [{low}, {high}]"


def _range_draw_geometry(alphabet_size: int) -> tuple[int, int, int]:
    """Return (bytes_per_draw, draw_space, accept_limit) for an alphabet."""
    a = int(alphabet_size)
    if a <= 0:
        raise ValueError("range size must be positive (high >= low)")
    k = 1
    space = 256
    while space < a:
        k += 1
        space *= 256
    return k, space, space - (space % a)


def _accepted_output_count(whitened: bytes, fmt: str, low: Optional[int],
                           high: Optional[int]) -> int:
    """Exact count of output symbols currently obtainable by rejection sampling."""
    if fmt == "decimal":
        return sum(1 for b in whitened if b < 250)
    if fmt == "dice":
        return sum(1 for b in whitened if b < 252)
    k, _space, limit = _range_draw_geometry(int(high) - int(low) + 1)
    accepted = 0
    for pos in range(0, len(whitened) - k + 1, k):
        x = whitened[pos] if k == 1 else int.from_bytes(whitened[pos:pos + k], "big")
        if x < limit:
            accepted += 1
    return accepted


def _estimate_output_count(whitened_len: int, fmt: str, low: Optional[int],
                           high: Optional[int]) -> int:
    """Expected output-symbol count from a byte length (preview estimate only)."""
    if fmt == "decimal":
        return (whitened_len * 250) // 256
    if fmt == "dice":
        return (whitened_len * 252) // 256
    k, space, limit = _range_draw_geometry(int(high) - int(low) + 1)
    # Integer arithmetic avoids float overflow for very large allowed ranges.
    return (whitened_len * limit) // (space * k)


def _migrate_v3(source: str, raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("source") != source:
        raise ValueError(f"state source mismatch: file={raw.get('source')!r} requested={source!r}")
    algo = raw.get("algorithm") or {}
    domain = algo.get("domain_sep_ascii")
    if domain != LEGACY_WHITEN_DOMAIN.decode("ascii"):
        raise ValueError(f"unsupported legacy state domain separation label: {domain!r}")
    st = dict(raw)
    st["state_version"] = STATE_VERSION
    st["source_class"] = SOURCE_SPECS[source].source_class
    st["tier"] = SOURCE_SPECS[source].tier
    st["identity_policy"] = SOURCE_SPECS[source].notes
    st["input_encoding"] = _input_encoding(source)
    st["processed_identities"] = list(raw.get("processed_timestamps") or [])
    st.pop("processed_timestamps", None)
    st.setdefault("physical_units_ingested_total", int(raw.get("raw_values_ingested_total", 0)))
    st.setdefault("physical_bytes_presented_total",
                  int(raw.get("blocks_hashed_total", 0)) * CHUNK_BYTES)
    st.setdefault("framing_bytes_presented_total", 0)
    st.setdefault("current_segment_last_identity", raw.get("current_segment_last_timestamp_utc"))
    for seg in st.get("segments", []):
        seg.setdefault("segment_kind", "time_series_cadence_60s")
        seg.setdefault("start_identity", seg.get("start_timestamp_utc"))
        seg.setdefault("end_identity", seg.get("end_timestamp_utc"))
        seg.setdefault("observations_ingested", int(seg.get("values_ingested", 0)))
        seg.setdefault("input_units", int(seg.get("values_ingested", 0)))
        seg.setdefault("payload_bytes_ingested", int(seg.get("values_ingested", 0)) * 8)
        seg.setdefault("raw_bytes_hashed", int(seg.get("blocks_hashed", 0)) * CHUNK_BYTES)
    return st


def load_state(source: str, state_dir: Optional[str | os.PathLike[str]] = None) -> dict[str, Any]:
    p = state_path(source, state_dir)
    if not p.exists():
        return default_state(source)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if raw.get("source") != source:
        raise ValueError(f"incompatible state file {p}: source={raw.get('source')!r}")
    version = raw.get("state_version")
    if version == STATE_VERSION:
        return raw
    if version == CLOUD_STATE_VERSION:
        return _migrate_v3(source, raw)
    raise ValueError(f"incompatible state file {p}: state_version={version!r}")


def save_state(source: str, state: dict[str, Any],
               state_dir: Optional[str | os.PathLike[str]] = None) -> Path:
    p = state_path(source, state_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


def _timestamp_text(source: str, dt: datetime) -> str:
    if SOURCE_SPECS[source].source_class == "time_series":
        return iso_seconds(dt)
    return iso_precise(dt)


def _state_summary_from_obj(source: str, st: dict[str, Any], state_file: Path, exists: bool) -> dict[str, Any]:
    w = base64.b64decode(st.get("whitened_pending_b64") or "")
    raw_pending = base64.b64decode(st.get("pending_raw_b64") or "")
    max_dice = sum(1 for b in w if b < 252)
    return {
        "source": source,
        "state_version": st.get("state_version"),
        "state_exists": exists,
        "state_file": str(state_file),
        "next_counter": int(st.get("next_counter", 0)),
        "blocks_hashed_total": int(st.get("blocks_hashed_total", 0)),
        "ingested_observations_total": int(st.get("raw_values_ingested_total", 0)),
        "physical_units_ingested_total": int(st.get("physical_units_ingested_total", 0)),
        "segments_total": len(st.get("segments") or []),
        "processed_identities_total": len(st.get("processed_identities") or []),
        "pending_raw_bytes": len(raw_pending),
        "whitened_bytes_pending": len(w),
        "max_dice_digits_available_now": max_dice,
        "total_digits_generated": int(st.get("total_digits_generated", 0)),
        "updated_utc": st.get("updated_utc"),
        "last_generation": st.get("last_generation"),
    }


def state_summary(source: str,
                  state_dir: Optional[str | os.PathLike[str]] = None) -> dict[str, Any]:
    p = state_path(source, state_dir)
    exists = p.exists()
    st = load_state(source, state_dir)
    return _state_summary_from_obj(source, st, p, exists)


def _select_new_window(loaded: LoadedSource, processed: set[str],
                       start_dt: datetime, end_dt: datetime) -> tuple[list[Observation], int]:
    chosen: list[Observation] = []
    seen: set[str] = set()
    duplicates = 0
    for obs in loaded.observations:
        if obs.timestamp_utc < start_dt or obs.timestamp_utc > end_dt:
            continue
        if obs.identity in processed or obs.identity in seen:
            duplicates += 1
            continue
        seen.add(obs.identity)
        chosen.append(obs)
    chosen.sort(key=lambda o: (o.timestamp_utc, o.identity))
    return chosen, duplicates


def _project_blocks(loaded: LoadedSource, st: dict[str, Any],
                    new_obs: list[Observation], *,
                    out_format: str = "dice",
                    range_min: Optional[int] = None,
                    range_max: Optional[int] = None) -> dict[str, Any]:
    """Predict hash-block count for the selected batch without hashing or mutating."""
    fmt, low, high = _normalize_output_format(out_format, range_min, range_max)
    source = loaded.spec.name
    spec = loaded.spec
    standalone = spec.source_class != "time_series"
    pending_raw = base64.b64decode(st.get("pending_raw_b64") or "")
    last_ts = parse_utc(st["current_segment_last_timestamp_utc"]) if st.get("current_segment_last_timestamp_utc") else None
    blocks = 0
    discarded = 0
    for obs in new_obs:
        if standalone:
            if pending_raw:
                discarded += len(pending_raw)
                pending_raw = b""
            payload = obs.payload
            blocks += len(payload) // CHUNK_BYTES
            discarded += len(payload) % CHUNK_BYTES
            pending_raw = b""
            last_ts = obs.timestamp_utc
            continue
        continues = (
            last_ts is not None
            and spec.cadence_seconds is not None
            and (obs.timestamp_utc - last_ts).total_seconds() == spec.cadence_seconds
        )
        if not continues:
            discarded += len(pending_raw)
            pending_raw = b""
        pending_raw += obs.payload
        n = len(pending_raw) // CHUNK_BYTES
        blocks += n
        pending_raw = pending_raw[n * CHUNK_BYTES:]
        last_ts = obs.timestamp_utc
    current_w = base64.b64decode(st.get("whitened_pending_b64") or "")
    projected_w = len(current_w) + blocks * DIGEST_BYTES
    return {
        "projected_new_blocks": blocks,
        "projected_new_whitened_bytes": blocks * DIGEST_BYTES,
        "projected_discarded_tail_bytes": discarded,
        "pending_raw_bytes_after": len(pending_raw),
        "pending_whitened_bytes_now": len(current_w),
        "projected_whitened_bytes_after": projected_w,
        "out_format": fmt,
        "range_min": low,
        "range_max": high,
        "estimated_max_output_values_after": _estimate_output_count(
            projected_w, fmt, low, high),
        "estimated_max_dice_digits_after": int(projected_w * 252 / 256),
        "estimate_only": True,
        "estimate_note": (
            f"Output-count estimate assumes the expected acceptance rate for {fmt}; "
            "actual accepted count is determined only after hashing the real input."),
    }


def preview_source_window(source: str, start_time: str | datetime,
                          end_time: str | datetime, *,
                          state_dir: Optional[str | os.PathLike[str]] = None,
                          data_root: Optional[str | os.PathLike[str]] = None,
                          nmdb_mode: str = "original_plus_live",
                          icecube_max_events: Optional[int] = None,
                          out_format: str = "dice",
                          range_min: Optional[int] = None,
                          range_max: Optional[int] = None,
                          online: bool = False,
                          online_cache_dir: Optional[str | os.PathLike[str]] = None,
                          online_timeout: float = 20.0,
                          online_retries: int = 2,
                          fetched_at: Optional[str | datetime] = None) -> dict[str, Any]:
    """Read-only preview: how many genuinely new observations a window contains.

    With ``online=True`` an NMDB/GOES latest upstream snapshot is fetched and
    cached first (the read-only contract applies to generator state only).
    """
    start_dt, end_dt = parse_utc(start_time), parse_utc(end_time)
    if end_dt < start_dt:
        raise ValueError("end_time must be >= start_time")
    fmt, low, high = _normalize_output_format(out_format, range_min, range_max)
    loaded = load_source(source, data_root=data_root, nmdb_mode=nmdb_mode,
                         icecube_max_events=icecube_max_events,
                         online=online, online_cache_dir=online_cache_dir,
                         online_timeout=online_timeout, online_retries=online_retries,
                         fetched_at=fetched_at)
    st = load_state(source, state_dir)
    processed = set(st.get("processed_identities") or [])
    new_obs, duplicates = _select_new_window(loaded, processed, start_dt, end_dt)
    out = {
        "source": source,
        "start_time_utc": _timestamp_text(source, start_dt),
        "end_time_utc": _timestamp_text(source, end_dt),
        "new_observations": len(new_obs),
        "duplicates_skipped": duplicates,
        "new_physical_units": int(sum(o.units for o in new_obs)),
        "new_payload_bytes": int(sum(o.payload_bytes for o in new_obs)),
        "new_physical_bytes_presented": int(sum(o.physical_bytes for o in new_obs)),
        "new_framing_bytes_presented": int(sum(o.framing_bytes for o in new_obs)),
        "first_new_timestamp_utc": _timestamp_text(source, new_obs[0].timestamp_utc) if new_obs else None,
        "last_new_timestamp_utc": _timestamp_text(source, new_obs[-1].timestamp_utc) if new_obs else None,
        "first_new_identity": new_obs[0].identity if new_obs else None,
        "last_new_identity": new_obs[-1].identity if new_obs else None,
        "data_mode": loaded.meta.get("data_mode"),
        "data_role": SOURCE_SPECS[source].data_role,
        "online_supported": bool(SOURCE_SPECS[source].online_supported),
        "coverage_start_utc": loaded.meta.get("coverage_start_utc"),
        "coverage_end_utc": loaded.meta.get("coverage_end_utc"),
    }
    if loaded.meta.get("online_fetch"):
        out["online_fetch"] = dict(loaded.meta["online_fetch"])
    out.update(_project_blocks(loaded, st, new_obs, out_format=fmt,
                               range_min=low, range_max=high))
    if SOURCE_SPECS[source].source_class == "event_stream":
        out["scan_limit"] = loaded.meta.get("events_scan_limit")
        out["scan_limit_reached"] = loaded.meta.get("events_scan_limit_reached")
    return out


def _write_log(log_path: Path, entry: dict[str, Any]) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        # Logging failure must not corrupt or fake generator state.
        pass


def generate_from_source(source: str, start_time: str | datetime,
                         end_time: str | datetime, count: int = 1, *,
                         state_dir: Optional[str | os.PathLike[str]] = None,
                         data_root: Optional[str | os.PathLike[str]] = None,
                         nmdb_mode: str = "original_plus_live",
                         icecube_max_events: Optional[int] = None,
                         out_format: str = "dice",
                         range_min: Optional[int] = None,
                         range_max: Optional[int] = None,
                         online: bool = False,
                         online_cache_dir: Optional[str | os.PathLike[str]] = None,
                         online_timeout: float = 20.0,
                         online_retries: int = 2,
                         fetched_at: Optional[str | datetime] = None,
                         log_path: Optional[str | os.PathLike[str]] = None) -> dict[str, Any]:
    """Generate ``count`` output symbols from genuinely new observations only.

    ``out_format`` is one of ``decimal`` (0-9), ``dice`` (1-6, legacy default),
    or ``range`` (inclusive integer range ``[range_min, range_max]``).
    ``online=True`` fetches the latest NMDB/GOES public snapshot first and
    records the cached snapshot hash/provenance in ``source_meta``.  Local
    snapshots remain the default when ``online`` is false.
    ``count=0`` performs an ingest/queue update and returns immediately without
    producing output symbols.  If fewer symbols than requested are available
    from the newly generated whitened bytes (plus any unconsumed whitened bytes
    already in state), ``InsufficientSourceData`` is raised and state is not
    committed.
    """
    if source not in SOURCE_SPECS:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCE_NAMES}")
    if isinstance(count, bool) or not isinstance(count, (int, np.integer)):
        raise ValueError("count must be an integer")
    count = int(count)
    if count < 0 or count > MAX_COUNT:
        raise ValueError(f"count must be between 0 and {MAX_COUNT}")
    out_format, range_min, range_max = _normalize_output_format(
        out_format, range_min, range_max)
    start_dt, end_dt = parse_utc(start_time), parse_utc(end_time)
    if end_dt < start_dt:
        raise ValueError("end_time must be >= start_time")
    spec = SOURCE_SPECS[source]
    sp = state_path(source, state_dir)
    st = load_state(source, state_dir)
    state_existed_before = sp.exists()
    loaded = load_source(source, data_root=data_root, nmdb_mode=nmdb_mode,
                         icecube_max_events=icecube_max_events,
                         online=online, online_cache_dir=online_cache_dir,
                         online_timeout=online_timeout, online_retries=online_retries,
                         fetched_at=fetched_at)
    processed = set(st.get("processed_identities") or [])
    new_obs, duplicates = _select_new_window(loaded, processed, start_dt, end_dt)

    last_ts = parse_utc(st["current_segment_last_timestamp_utc"]) if st.get("current_segment_last_timestamp_utc") else None
    if new_obs and last_ts is not None and new_obs[0].timestamp_utc < last_ts:
        raise OutOfOrderIngestError(
            f"{source}: cannot ingest new observation at {_timestamp_text(source, new_obs[0].timestamp_utc)} "
            f"older than committed segment end {_timestamp_text(source, last_ts)}; ingest chronologically")

    next_counter = int(st["next_counter"])
    blocks_hashed = 0
    pending_raw = base64.b64decode(st.get("pending_raw_b64") or "")
    raw_buf = bytearray(pending_raw)
    raw_pos = 0
    whitened_pending = bytearray(base64.b64decode(st.get("whitened_pending_b64") or ""))
    segments = [dict(x) for x in (st.get("segments") or [])]
    seg_id = int(st.get("current_segment_id", -1))
    segments_started = int(st.get("segments_started_total", 0))
    discarded_total = int(st.get("discarded_segment_tail_bytes_total", 0))
    discarded_this_call = 0
    segments_started_this_call = 0
    counter_start = next_counter
    standalone = spec.source_class != "time_series"

    def close_or_open(obs: Observation) -> None:
        nonlocal pending_raw, raw_buf, raw_pos, seg_id
        nonlocal segments_started, segments_started_this_call
        nonlocal discarded_total, discarded_this_call
        remaining = len(raw_buf) - raw_pos
        if remaining:
            discarded_this_call += remaining
            discarded_total += remaining
            if segments:
                segments[-1]["discarded_tail_bytes"] = (
                    int(segments[-1].get("discarded_tail_bytes", 0)) + remaining)
        raw_buf = bytearray()
        raw_pos = 0
        pending_raw = b""
        seg_id += 1
        segments_started += 1
        segments_started_this_call += 1
        ts_text = _timestamp_text(source, obs.timestamp_utc)
        segments.append({
            "segment_id": seg_id,
            "segment_kind": ("single_subintegration" if spec.source_class == "subintegration_stream"
                             else "single_event" if spec.source_class == "event_stream"
                             else "time_series_cadence_60s"),
            "start_timestamp_utc": ts_text,
            "end_timestamp_utc": ts_text,
            "start_identity": obs.identity,
            "end_identity": obs.identity,
            "observations_ingested": 0,
            "input_units": 0,
            "input_unit_label": obs.unit_label,
            "payload_bytes_ingested": 0,
            "raw_bytes_hashed": 0,
            "blocks_hashed": 0,
            "counter_start": None,
            "counter_end_exclusive": next_counter,
            "discarded_tail_bytes": 0,
        })

    for obs in new_obs:
        if standalone:
            close_or_open(obs)
        else:
            continues = (
                last_ts is not None and spec.cadence_seconds is not None
                and (obs.timestamp_utc - last_ts).total_seconds() == spec.cadence_seconds
            )
            if not continues:
                close_or_open(obs)
        raw_buf.extend(obs.payload)
        while len(raw_buf) - raw_pos >= CHUNK_BYTES:
            block = bytes(raw_buf[raw_pos:raw_pos + CHUNK_BYTES])
            raw_pos += CHUNK_BYTES
            whitened_pending.extend(hash_block_with_counter(block, next_counter))
            if segments:
                seg = segments[-1]
                if seg.get("counter_start") is None:
                    seg["counter_start"] = next_counter
                seg["counter_end_exclusive"] = next_counter + 1
                seg["blocks_hashed"] = int(seg.get("blocks_hashed", 0)) + 1
                seg["raw_bytes_hashed"] = int(seg.get("raw_bytes_hashed", 0)) + CHUNK_BYTES
            next_counter += 1
            blocks_hashed += 1
        remaining = len(raw_buf) - raw_pos
        if standalone and remaining:
            # Never carry an incomplete event/SUBINT tail into another record.
            discarded_this_call += remaining
            discarded_total += remaining
            if segments:
                segments[-1]["discarded_tail_bytes"] = (
                    int(segments[-1].get("discarded_tail_bytes", 0)) + remaining)
            raw_buf = bytearray()
            raw_pos = 0
            pending_raw = b""
        else:
            # Compact once per observation (remainder is < 64 bytes).
            pending_raw = bytes(raw_buf[raw_pos:])
            raw_buf = bytearray(pending_raw)
            raw_pos = 0
        ts_text = _timestamp_text(source, obs.timestamp_utc)
        if segments:
            seg = segments[-1]
            seg["end_timestamp_utc"] = ts_text
            seg["end_identity"] = obs.identity
            seg["observations_ingested"] = int(seg.get("observations_ingested", 0)) + 1
            seg["input_units"] = int(seg.get("input_units", 0)) + int(obs.units)
            seg["payload_bytes_ingested"] = int(seg.get("payload_bytes_ingested", 0)) + int(obs.payload_bytes)
        last_ts = obs.timestamp_utc
        processed.add(obs.identity)

    whitened_pending = bytes(whitened_pending)
    batch_input = {
        "new_observations": len(new_obs),
        "duplicates_skipped_in_window": duplicates,
        "new_physical_units": int(sum(o.units for o in new_obs)),
        "input_unit_label": new_obs[0].unit_label if new_obs else None,
        "payload_bytes_ingested": int(sum(o.payload_bytes for o in new_obs)),
        "physical_bytes_presented": int(sum(o.physical_bytes for o in new_obs)),
        "framing_bytes_presented": int(sum(o.framing_bytes for o in new_obs)),
        "raw_bytes_hashed_this_call": int(blocks_hashed * CHUNK_BYTES),
        "hash_output_bytes_this_call": int(blocks_hashed * DIGEST_BYTES),
        "blocks_hashed_this_call": int(blocks_hashed),
        "first_new_timestamp_utc": _timestamp_text(source, new_obs[0].timestamp_utc) if new_obs else None,
        "last_new_timestamp_utc": _timestamp_text(source, new_obs[-1].timestamp_utc) if new_obs else None,
        "first_new_identity": new_obs[0].identity if new_obs else None,
        "last_new_identity": new_obs[-1].identity if new_obs else None,
    }

    outputs: list[int] = []
    text = ""
    output_sha = None
    mapping_info = None
    mapping_function = None
    whitened_consumed = 0
    whitened_left = whitened_pending
    available_now = _accepted_output_count(
        whitened_pending, out_format, range_min, range_max)
    if count > 0:
        if available_now < count:
            symbol_desc = _output_format_label(out_format, range_min, range_max)
            details = {
                "source": source,
                "out_format": out_format,
                "range_min": range_min,
                "range_max": range_max,
                "requested_digits": count,
                "digits_available_from_unprocessed_whitened_bytes": int(available_now),
                "output_values_available_from_unprocessed_whitened_bytes": int(available_now),
                "whitened_bytes_available": len(whitened_pending),
                "new_observations": len(new_obs),
                "new_physical_units": batch_input["new_physical_units"],
                "blocks_hashed_this_call": int(blocks_hashed),
                "hash_output_bytes_this_call": int(blocks_hashed * DIGEST_BYTES),
                "pending_raw_bytes_after": len(pending_raw),
                "state_committed": False,
                "no_repeat_input": True,
                "no_gap_fill": True,
                "message": (
                    "Only real unprocessed observations may enter the input stream. "
                    "Request fewer output symbols, widen the time range, or ingest later real observations."),
            }
            message = (
                f"{source}: insufficient whitened output for {count} {symbol_desc} symbols; only "
                f"{available_now} symbols are available from {len(whitened_pending)} whitened bytes "
                f"(new_observations={len(new_obs)}, blocks_hashed={blocks_hashed}, "
                f"pending_raw_bytes={len(pending_raw)}). Requested batch was not committed; no repeated input used.")
            _write_log(Path(log_path) if log_path else state_path(source, state_dir).parent / "generation_log.jsonl", {
                "event": "generate_rejected_insufficient", "utc": utc_now_iso(), "source": source,
                "requested_count": count, "status": "insufficient",
                "out_format": out_format, "range_min": range_min, "range_max": range_max,
                "state_committed": False, **batch_input,
                "digits_available_now": int(available_now),
                "whitened_bytes_available": len(whitened_pending),
            })
            raise InsufficientSourceData(message, details)
        try:
            if out_format == "dice":
                mapped = generate_dice(whitened_pending, None, take_from_index=1, take_count=count)
                mapping_function = "lightyear_moment.core.map_digits.generate_dice"
            elif out_format == "decimal":
                mapped = generate_decimal_digits(
                    whitened_pending, None, preserve_leading_zeros=True,
                    take_from_index=1, take_count=count)
                mapping_function = "lightyear_moment.core.map_digits.generate_decimal_digits"
            else:
                mapped = generate_range(
                    whitened_pending, None, int(range_min), int(range_max),
                    take_from_index=1, take_count=count)
                mapping_function = "lightyear_moment.core.map_digits.generate_range"
        except ValueError as exc:  # defensive; available_now check should catch first
            raise InsufficientSourceData(
                str(exc), {"state_committed": False, "out_format": out_format}) from exc
        outputs = [int(v) for v in mapped["values"]]
        text = format_values(outputs, fmt=out_format, layout="continuous")
        output_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        whitened_consumed = int(mapped["bytes_consumed"])
        whitened_left = whitened_pending[whitened_consumed:]
        mapping_info = {
            "out_format": out_format,
            "range_min": range_min,
            "range_max": range_max,
            "function": mapping_function,
            "mapping": mapped["mapping"],
            "accept_limit": mapped["accept_limit"],
            "bytes_consumed": whitened_consumed,
            "bytes_accepted": mapped["bytes_accepted"],
            "bytes_discarded": mapped["bytes_discarded"],
            "empirical_discard_rate": mapped["empirical_discard_rate"],
            "draws_accepted": mapped["draws_accepted"],
            "draws_rejected": mapped["draws_rejected"],
        }
        if "bytes_per_draw" in mapped:
            mapping_info["bytes_per_draw"] = mapped["bytes_per_draw"]
        if "preserve_leading_zeros" in mapped:
            mapping_info["preserve_leading_zeros"] = mapped["preserve_leading_zeros"]
        if "leading_zero_rejections" in mapped:
            mapping_info["leading_zero_rejections"] = mapped["leading_zero_rejections"]

    now = utc_now_iso()
    new_state = dict(st)
    new_state.update({
        "state_version": STATE_VERSION,
        "next_counter": next_counter,
        "blocks_hashed_total": int(st.get("blocks_hashed_total", 0)) + blocks_hashed,
        "raw_values_ingested_total": int(st.get("raw_values_ingested_total", 0)) + len(new_obs),
        "physical_units_ingested_total": int(st.get("physical_units_ingested_total", 0)) + batch_input["new_physical_units"],
        "physical_bytes_presented_total": int(st.get("physical_bytes_presented_total", 0)) + batch_input["physical_bytes_presented"],
        "framing_bytes_presented_total": int(st.get("framing_bytes_presented_total", 0)) + batch_input["framing_bytes_presented"],
        "segments_started_total": segments_started,
        "current_segment_id": seg_id,
        "current_segment_last_identity": new_obs[-1].identity if new_obs else st.get("current_segment_last_identity"),
        "current_segment_last_timestamp_utc": (
            _timestamp_text(source, last_ts) if last_ts is not None else st.get("current_segment_last_timestamp_utc")),
        "segments": segments,
        "discarded_segment_tail_bytes_total": discarded_total,
        "pending_raw_b64": base64.b64encode(pending_raw).decode("ascii"),
        "processed_identities": sorted(processed),
        "whitened_pending_b64": base64.b64encode(whitened_left).decode("ascii"),
        "total_digits_generated": int(st.get("total_digits_generated", 0)) + count,
        "updated_utc": now,
    })
    last_generation = None
    if count > 0:
        last_generation = {
            "utc": now,
            "start_time": _timestamp_text(source, start_dt),
            "end_time": _timestamp_text(source, end_dt),
            "count": count,
            "out_format": out_format,
            "range_min": range_min,
            "range_max": range_max,
            "counter_start": counter_start,
            "counter_end_exclusive": next_counter,
            "blocks_hashed_this_call": blocks_hashed,
            "new_observations": len(new_obs),
            "new_physical_units": batch_input["new_physical_units"],
            "first_new_timestamp_utc": batch_input["first_new_timestamp_utc"],
            "last_new_timestamp_utc": batch_input["last_new_timestamp_utc"],
            "whitened_bytes_available": len(whitened_pending),
            "whitened_bytes_consumed": whitened_consumed,
            "whitened_bytes_pending_after": len(whitened_left),
            "output_sha256": output_sha,
            "digits_preview": (
                "".join(map(str, outputs[:200])) if out_format != "range"
                else " ".join(map(str, outputs[:200]))),
        }
        new_state["last_generation"] = last_generation
    committed_path = save_state(source, new_state, state_dir)

    result_status = "generated" if count > 0 else "ingested_only"
    output_sha_final = None if count == 0 else output_sha
    result: dict[str, Any] = {
        "ok": True,
        "status": result_status,
        "source": source,
        "source_tier": spec.tier,
        "source_class": spec.source_class,
        "source_label": spec.label,
        "data_role": spec.data_role,
        "data_mode": loaded.meta.get("data_mode"),
        "start_time_utc": _timestamp_text(source, start_dt),
        "end_time_utc": _timestamp_text(source, end_dt),
        "out_format": out_format,
        "range_min": range_min,
        "range_max": range_max,
        "requested_digits": count,
        "digits_generated": count,
        "digits": outputs,
        "text": text,
        "output_sha256": output_sha_final,
        "counter_start": counter_start,
        "counter_end_exclusive": next_counter,
        "blocks_hashed_this_call": blocks_hashed,
        "hash_output_bytes_this_call": int(blocks_hashed * DIGEST_BYTES),
        "input_batch": batch_input,
        "raw_values_ingested_this_call": len(new_obs),
        "new_timestamps_count": len(new_obs),
        "duplicates_skipped_in_window": duplicates,
        "segments_started_this_call": segments_started_this_call,
        "discarded_segment_tail_bytes_this_call": discarded_this_call,
        "pending_raw_bytes_after": len(pending_raw),
        "whitened_bytes_available": len(whitened_pending),
        "whitened_bytes_consumed": whitened_consumed,
        "whitened_bytes_pending_after": len(whitened_left),
        "total_digits_generated_after": new_state["total_digits_generated"],
        "total_processed_identities_after": len(new_state["processed_identities"]),
        "segments_total_after": len(segments),
        "last_segment": segments[-1] if segments else None,
        "state_file": str(committed_path),
        "state_dir": str(committed_path.parent),
        "state_existed_before": bool(state_existed_before),
        "state_committed": True,
        "source_meta": loaded.meta,
        "source_quality": loaded.quality,
        "mapping": mapping_info,
        "input_encoding": _input_encoding(source),
        "algorithm": new_state["algorithm"],
        "salt_derivation": SALT_DERIVATION,
        "public_repro_salt_hex": PUBLIC_REPRO_SALT.hex(),
        "honesty": {
            "new_observations_only": True,
            "no_repeat_input": True,
            "no_gap_fill": True,
            "interpolation": False,
            "out_format": out_format,
            "core_whitening_unchanged": True,
            "core_mapping_unchanged": True,
            "domain_sep_legacy_v2": True,
            "public_salt_not_extra_entropy": True,
            "statistical_vs_physical_entropy_note": (
                "Observation counts/bytes are physical-input accounting; hash bytes and output "
                "digits are deterministic cryptographic outputs, not measurements of physical entropy. "
                "Statistical uniformity would not prove unpredictability."),
        },
    }
    log_entry = {
        "event": "generate" if count > 0 else "ingest_only",
        "status": result_status,
        "utc": now,
        "source": source,
        "state_file": str(committed_path),
        "start_time_utc": result["start_time_utc"],
        "end_time_utc": result["end_time_utc"],
        "out_format": out_format,
        "range_min": range_min,
        "range_max": range_max,
        "requested_digits": count,
        "digits_generated": count,
        "counter_start": counter_start,
        "counter_end_exclusive": next_counter,
        "blocks_hashed_this_call": blocks_hashed,
        "hash_output_bytes_this_call": result["hash_output_bytes_this_call"],
        "state_committed": True,
        **batch_input,
        "segments_started_this_call": segments_started_this_call,
        "discarded_segment_tail_bytes_this_call": discarded_this_call,
        "pending_raw_bytes_after": len(pending_raw),
        "whitened_bytes_available": len(whitened_pending),
        "whitened_bytes_consumed": whitened_consumed,
        "whitened_bytes_pending_after": len(whitened_left),
        "total_digits_generated_after": new_state["total_digits_generated"],
        "total_processed_identities_after": len(new_state["processed_identities"]),
        "segments_total_after": len(segments),
        "output_sha256": output_sha_final,
        "digits_preview": (
            ("".join(map(str, outputs[:80])) if out_format != "range"
             else " ".join(map(str, outputs[:80]))) if outputs else ""),
        "input_encoding": result["input_encoding"],
    }
    _write_log(Path(log_path) if log_path else committed_path.parent / "generation_log.jsonl", log_entry)
    return result


def ingest_source(source: str, start_time: str | datetime,
                  end_time: str | datetime, **kwargs: Any) -> dict[str, Any]:
    """Ingest new real observations into the persistent queue without output digits."""
    return generate_from_source(source, start_time, end_time, 0, **kwargs)


def reset_source_state(source: str,
                       state_dir: Optional[str | os.PathLike[str]] = None) -> None:
    """Delete one source state file (explicit administrative reset only)."""
    p = state_path(source, state_dir)
    if p.exists():
        p.unlink()


__all__ = [
    "STATE_VERSION", "CHUNK_BYTES", "DIGEST_BYTES", "MAX_COUNT", "OUTPUT_FORMATS",
    "InsufficientSourceData", "OutOfOrderIngestError",
    "default_state_dir", "state_path", "hash_block_with_counter",
    "default_state", "load_state", "save_state", "state_summary",
    "preview_source_window", "generate_from_source", "ingest_source",
    "reset_source_state", "utc_now_iso",
]