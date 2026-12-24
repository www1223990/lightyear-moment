#!/usr/bin/env python3
"""Phase 3 unified, stateful, multi-source dice generator.

Core principles
---------------
* The cryptographic whitening formula and rejection mapping are unchanged from
  ``pulsar_entropy``:
      block_i = SHA256(domain_sep || raw_chunk_64B || salt || counter_be64)
      die = (b % 6) + 1 for b < 252, b >= 252 rejected (``generate_dice``).
* The only algorithm-level fix is counter *state management*: the global block
  counter lives in a per-source state file and continues monotonically across
  data segments, batches and process restarts instead of restarting at 0.
* Raw input encoding is unchanged: IEEE-754 binary64, little-endian (8 B/value).
  Only numeric observation values are encoded; timestamps, station/satellite
  names, file names, flags and segment ids are never fed to SHA-256.
* Segments are never merged: a gap of != 60 s closes the current segment; any
  incomplete trailing bytes (<64 B) are discarded rather than mixed with the
  next segment. Values inside one segment may be carried across batch calls as
  pending raw bytes, so batching does not change the hashed blocks.
* ``generate_from_source(source, start_time, end_time, count)`` is the required
  unified interface. Per-source raw data, state, processed timestamps and
  outputs are independent.
"""
from __future__ import annotations
import base64, csv, hashlib, json, os, struct, sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

PHASE4 = Path(__file__).resolve().parents[2]
CHAT_ROOT = PHASE4.parent
if str(CHAT_ROOT) not in sys.path:
    sys.path.insert(0, str(CHAT_ROOT))

from pulsar_entropy.config import STAGE2_WHITEN_DOMAIN  # noqa: E402
from pulsar_entropy.core.map_digits import format_values, generate_dice  # noqa: E402

SALT_DERIVATION = "SHA-256('icecube-random-experiment:v1:reproducible-salt')"
PUBLIC_REPRO_SALT = hashlib.sha256(b"icecube-random-experiment:v1:reproducible-salt").digest()
CHUNK_BYTES = 64
DIGEST_BYTES = 32
VALUES_PER_BLOCK = CHUNK_BYTES // 8  # 8 float64 values per 64-byte block
ENCODING = "IEEE-754 binary64 little-endian (dtype '<f8'), 8 bytes/value"
SOURCES = ["NMDB_OULU", "NMDB_NAIN", "NMDB_APTY", "GOES18_XRSB", "GOES19_XRSB"]
NMDB_STATIONS = {"NMDB_OULU": "OULU", "NMDB_NAIN": "NAIN", "NMDB_APTY": "APTY"}
GOES_FILES = {"GOES18_XRSB": (18, "swpc_goes18_primary_xrays_7day.json"),
              "GOES19_XRSB": (19, "swpc_goes19_secondary_xrays_7day.json")}


class InsufficientSourceData(ValueError):
    """Raised when the requested time range has too little unprocessed data."""


class OutOfOrderIngestError(ValueError):
    """Raised when a caller tries to ingest timestamps older than already ingested ones."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str | datetime) -> datetime:
    if isinstance(s, datetime):
        dt = s if s.tzinfo else s.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_state_dir() -> Path:
    p = Path(os.environ.get("PHASE4_STATE_DIR", str(PHASE4 / "common" / "state")))
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_generation_log_path() -> Path:
    p = Path(os.environ.get("PHASE4_GENERATION_LOG", str(PHASE4 / "common" / "logs" / "generation_log.jsonl")))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _hash_block_v2(block64: bytes, counter: int) -> bytes:
    """Exact block function of sha256_counter_whiten_v2, with explicit counter."""
    if len(block64) != CHUNK_BYTES:
        raise ValueError("block must be exactly 64 bytes")
    h = hashlib.sha256()
    h.update(STAGE2_WHITEN_DOMAIN)
    h.update(block64)
    h.update(PUBLIC_REPRO_SALT)
    h.update(struct.pack(">Q", int(counter)))
    return h.digest()


def sha256_counter_whiten_v2_with_start_counter(raw_bytes: bytes, n_output_bytes: int,
                                                start_counter: int = 0,
                                                salt: bytes | None = None,
                                                domain_sep: bytes | None = None) -> tuple[bytes, dict]:
    """Same v2 block formula, starting the 64-bit counter at ``start_counter``.

    Exposed for verification against the unchanged pulsar_entropy function; the
    production state engine hashes one 64-byte raw block at a time with the
    same formula.
    """
    salt_b = PUBLIC_REPRO_SALT if salt is None else bytes(salt)
    domain = STAGE2_WHITEN_DOMAIN if domain_sep is None else bytes(domain_sep)
    if n_output_bytes <= 0 or len(raw_bytes) < ((n_output_bytes + 31) // 32) * 64:
        raise ValueError("invalid output size or insufficient raw bytes")
    if int(start_counter) < 0 or int(start_counter) + (n_output_bytes + 31) // 32 > 2**64:
        raise ValueError("counter out of range")
    out = bytearray()
    n_blocks = (n_output_bytes + 31) // 32
    for i in range(n_blocks):
        h = hashlib.sha256()
        h.update(domain)
        h.update(raw_bytes[i * 64:(i + 1) * 64])
        h.update(salt_b)
        h.update(struct.pack(">Q", int(start_counter) + i))
        out.extend(h.digest())
    return bytes(out[:n_output_bytes]), {"hash_blocks": n_blocks, "counter_start": int(start_counter),
                                          "counter_end_exclusive": int(start_counter) + n_blocks}


def encode_float64_le(value: float) -> bytes:
    """Canonical raw byte encoding, identical to phase2 ('<f8')."""
    x = float(value)
    if not np.isfinite(x):
        raise ValueError(f"non-finite raw value not allowed: {value!r}")
    return struct.pack("<d", x)


_NMDB_CACHE: dict[str, list[tuple[datetime, float]]] = {}
_GOES_CACHE: dict[str, list[tuple[datetime, float]]] = {}


def load_source_records(source: str) -> tuple[list[tuple[datetime, float]], dict[str, Any]]:
    """Load valid numeric records (UTC timestamp, value) for a source, sorted."""
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCES}")
    if source in NMDB_STATIONS:
        sta = NMDB_STATIONS[source]
        mode = os.environ.get("PHASE4_NMDB_DATA_MODE", "7d_original_plus_live_new")
        by_ts: dict[datetime, float] = {}
        live_rows = 0; hist_rows = 0
        hist_path = PHASE4 / "NMDB" / "historical" / f"{sta}_7d_original.csv"
        live_path = PHASE4 / "NMDB" / "live" / "new" / f"{sta}.csv"
        if mode != "live_new_only":
            with hist_path.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    t = parse_utc(r["timestamp_utc"].replace(" ", "T") + ("" if r["timestamp_utc"].endswith("Z") else "Z"))
                    by_ts.setdefault(t, float(r["countrate_counts_per_s"])); hist_rows += 1
        if live_path.exists():
            with live_path.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if not r.get("timestamp_utc"):
                        continue
                    t = parse_utc(r["timestamp_utc"])
                    v = float(r["countrate_counts_per_s"])
                    if t not in by_ts:
                        by_ts[t] = v; live_rows += 1
        rows = sorted(by_ts.items(), key=lambda x: x[0])
        meta = {"station": sta, "data_mode": mode,
                "table": "NMDB live/new only" if mode == "live_new_only" else "Original 7d + live/new (baseline excluded from live)",
                "hist_rows_loaded": hist_rows, "live_new_rows_loaded": live_rows,
                "raw_files": ([f"NMDB/historical/{sta}_7d_original.csv"] if mode != "live_new_only" else []) + [f"NMDB/live/new/{sta}.csv"],
                "product_class": "NMDB NEST Original uncorrected 1-minute countrate + NMDB realtime.txt new observations after baseline; Original may still undergo real-time QC per NMDB help",
                "encoding": ENCODING}
        return rows, meta
    sat, fname = GOES_FILES[source]
    if source not in _GOES_CACHE:
        path = PHASE4 / "GOES" / "raw" / fname
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = []
        seen_ts = set()
        for r in raw:
            if r.get("energy") != "0.1-0.8nm" or int(r.get("satellite", sat)) != sat:
                continue
            v = float(r["flux"])
            # Invalid/missing guard: SWPC GOES-R zero flux rows are mostly electron-contaminated
            # (electron_contaminaton=true) or dropout sentinels. Never feed them or interpolate.
            if r.get("electron_contaminaton") is True:
                continue
            if not np.isfinite(v) or v <= 0:
                continue
            dt = parse_utc(r["time_tag"])
            if dt in seen_ts:
                continue
            seen_ts.add(dt)
            rows.append((dt, v))
        rows.sort(key=lambda x: x[0])
        _GOES_CACHE[source] = rows
    meta = {"satellite": sat, "channel": "XRS-B 0.1-0.8nm", "raw_file": f"GOES/raw/{fname}",
            "product_class": "NOAA SWPC operational JSON 1-minute averages (NOT 1-second science-quality L2)",
            "encoding": ENCODING}
    return _GOES_CACHE[source], meta


def default_state(source: str) -> dict[str, Any]:
    return {
        "state_version": 3,
        "source": source,
        "input_encoding": ENCODING,
        "algorithm": {
            "whitening": "SHA256(domain_sep || raw_chunk_64B || salt || counter_be64); counter persisted per source and continuous across batches/segments",
            "mapping": "pulsar_entropy.core.map_digits.generate_dice (unchanged rejection sampling)",
            "domain_sep_ascii": STAGE2_WHITEN_DOMAIN.decode("ascii"),
            "salt_derivation": SALT_DERIVATION,
            "public_repro_salt_hex": PUBLIC_REPRO_SALT.hex(),
            "salt_note": "fixed public reproducibility salt; not a secret and not physical entropy",
            "chunk_bytes": CHUNK_BYTES, "digest_bytes": DIGEST_BYTES, "values_per_block": VALUES_PER_BLOCK,
        },
        "next_counter": 0,
        "blocks_hashed_total": 0,
        "raw_values_ingested_total": 0,
        "segments_started_total": 0,
        "current_segment_id": -1,
        "current_segment_last_timestamp_utc": None,
        "segments": [],
        "discarded_segment_tail_bytes_total": 0,
        "pending_raw_b64": "",
        "processed_timestamps": [],
        "whitened_pending_b64": "",
        "total_digits_generated": 0,
        "created_utc": utc_now_iso(),
        "updated_utc": utc_now_iso(),
        "last_generation": None,
    }


def state_path(source: str, state_dir: Path | None = None) -> Path:
    d = state_dir if state_dir is not None else get_state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{source}.json"


def load_state(source: str, state_dir: Path | None = None) -> dict[str, Any]:
    p = state_path(source, state_dir)
    if p.exists():
        st = json.loads(p.read_text(encoding="utf-8"))
        if st.get("state_version") != 3 or st.get("source") != source:
            raise ValueError(f"incompatible state file {p}")
        return st
    return default_state(source)


def save_state(source: str, state: dict[str, Any], state_dir: Path | None = None) -> Path:
    p = state_path(source, state_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


def _append_log(entry: dict[str, Any]) -> None:
    with get_generation_log_path().open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _process(source: str, start_time: str | datetime, end_time: str | datetime, count: int,
             state_dir: Path | None = None, event: str = "generate") -> dict[str, Any]:
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCES}")
    if not isinstance(count, (int, np.integer)) or int(count) < 0:
        raise ValueError("count must be a non-negative integer")
    count = int(count)
    start_dt, end_dt = parse_utc(start_time), parse_utc(end_time)
    if end_dt < start_dt:
        raise ValueError("end_time must be >= start_time")
    st = load_state(source, state_dir)
    processed = set(st["processed_timestamps"])
    records, source_meta = load_source_records(source)
    new_rows = [(dt, v) for dt, v in records if start_dt <= dt <= end_dt and iso_z(dt) not in processed]
    # sort and remove any duplicate timestamps inside this call (keep first raw value)
    new_rows.sort(key=lambda x: x[0])
    dedup_new = []
    seen_new = set()
    for dt, v in new_rows:
        if dt in seen_new:
            continue
        seen_new.add(dt); dedup_new.append((dt, v))
    new_rows = dedup_new

    next_counter = int(st["next_counter"])
    blocks_hashed = 0
    raw_values_ingested = len(new_rows)
    discarded_this_call = 0
    segments_started_this_call = 0
    pending_raw = base64.b64decode(st["pending_raw_b64"]) if st.get("pending_raw_b64") else b""
    whitened_pending = base64.b64decode(st["whitened_pending_b64"]) if st.get("whitened_pending_b64") else b""
    whitened_available_before = len(whitened_pending)
    last_ts = parse_utc(st["current_segment_last_timestamp_utc"]) if st.get("current_segment_last_timestamp_utc") else None
    current_seg_id = int(st.get("current_segment_id", -1))
    segments_started_total = int(st.get("segments_started_total", 0))
    segments = [dict(x) for x in st.get("segments", [])]
    discarded_total = int(st.get("discarded_segment_tail_bytes_total", 0))
    counter_start = next_counter
    first_new_ts = iso_z(new_rows[0][0]) if new_rows else None
    last_new_ts = iso_z(new_rows[-1][0]) if new_rows else None

    for dt, value in new_rows:
        if last_ts is not None:
            if dt < last_ts:
                raise OutOfOrderIngestError(
                    f"{source}: cannot ingest timestamp {iso_z(dt)} older than already processed segment end {iso_z(last_ts)}; "
                    "ingest time ranges in chronological order")
        continues = last_ts is not None and (dt - last_ts).total_seconds() == 60
        if not continues:
            # close previous segment; incomplete trailing bytes are never mixed with the new segment
            if pending_raw:
                discarded_this_call += len(pending_raw)
                discarded_total += len(pending_raw)
                if segments:
                    segments[-1]["discarded_tail_bytes"] = int(segments[-1].get("discarded_tail_bytes", 0)) + len(pending_raw)
                pending_raw = b""
            current_seg_id += 1
            segments_started_this_call += 1
            segments_started_total += 1
            segments.append({
                "segment_id": current_seg_id,
                "start_timestamp_utc": iso_z(dt),
                "end_timestamp_utc": iso_z(dt),
                "values_ingested": 0,
                "blocks_hashed": 0,
                "counter_start": None,
                "counter_end_exclusive": next_counter,
                "discarded_tail_bytes": 0,
            })
        pending_raw += encode_float64_le(value)
        while len(pending_raw) >= CHUNK_BYTES:
            block = pending_raw[:CHUNK_BYTES]
            pending_raw = pending_raw[CHUNK_BYTES:]
            whitened_pending += _hash_block_v2(block, next_counter)
            if segments:
                if segments[-1]["counter_start"] is None:
                    segments[-1]["counter_start"] = next_counter
                segments[-1]["counter_end_exclusive"] = next_counter + 1
                segments[-1]["blocks_hashed"] = int(segments[-1]["blocks_hashed"]) + 1
            next_counter += 1
            blocks_hashed += 1
        if segments:
            segments[-1]["end_timestamp_utc"] = iso_z(dt)
            segments[-1]["values_ingested"] = int(segments[-1]["values_ingested"]) + 1
        last_ts = dt
        processed.add(iso_z(dt))

    digits: list[int] = []
    mapping_info = None
    whitened_consumed = 0
    whitened_left = whitened_pending
    if count > 0:
        if len(whitened_pending) == 0:
            raise InsufficientSourceData(
                f"{source}: insufficient whitened bytes for {count} digits: 0 bytes available; "
                f"new_rows={len(new_rows)}, blocks_hashed_this_call={blocks_hashed}, pending_raw_bytes={len(pending_raw)}")
        try:
            mapped = generate_dice(whitened_pending, None, take_from_index=1, take_count=count)
        except ValueError as exc:
            raise InsufficientSourceData(
                f"{source}: insufficient whitened bytes for {count} digits "
                f"({len(whitened_pending)} bytes available; new_rows={len(new_rows)}, blocks_hashed_this_call={blocks_hashed}, "
                f"pending_raw_bytes={len(pending_raw)}): {exc}") from exc
        digits = [int(v) for v in mapped["values"]]
        whitened_consumed = int(mapped["bytes_consumed"])
        whitened_left = whitened_pending[whitened_consumed:]
        mapping_info = {
            "function": "pulsar_entropy.core.map_digits.generate_dice",
            "mapping": mapped["mapping"], "accept_limit": mapped["accept_limit"],
            "bytes_consumed": whitened_consumed, "bytes_accepted": mapped["bytes_accepted"],
            "bytes_discarded": mapped["bytes_discarded"], "empirical_discard_rate": mapped["empirical_discard_rate"],
            "draws_accepted": mapped["draws_accepted"], "draws_rejected": mapped["draws_rejected"],
        }
    elif count == 0 and len(new_rows) == 0:
        # queue update with no new data is allowed and leaves state effectively unchanged
        pass

    text = format_values(digits, fmt="dice", layout="continuous") if count > 0 else ""
    output_sha = hashlib.sha256(text.encode("utf-8")).hexdigest() if count > 0 else None
    now = utc_now_iso()
    new_state = dict(st)
    new_state.update({
        "next_counter": next_counter,
        "blocks_hashed_total": int(st["blocks_hashed_total"]) + blocks_hashed,
        "raw_values_ingested_total": int(st["raw_values_ingested_total"]) + raw_values_ingested,
        "segments_started_total": segments_started_total,
        "current_segment_id": current_seg_id,
        "current_segment_last_timestamp_utc": iso_z(last_ts) if last_ts else None,
        "segments": segments,
        "discarded_segment_tail_bytes_total": discarded_total,
        "pending_raw_b64": base64.b64encode(pending_raw).decode("ascii"),
        "processed_timestamps": sorted(processed),
        "whitened_pending_b64": base64.b64encode(whitened_left).decode("ascii"),
        "total_digits_generated": int(st["total_digits_generated"]) + count,
        "updated_utc": now,
    })
    last_generation = None
    if count > 0:
        last_generation = {
            "utc": now, "start_time": iso_z(start_dt), "end_time": iso_z(end_dt), "count": count,
            "counter_start": counter_start, "counter_end_exclusive": next_counter,
            "blocks_hashed_this_call": blocks_hashed,
            "new_timestamps_count": raw_values_ingested,
            "first_new_timestamp_utc": first_new_ts, "last_new_timestamp_utc": last_new_ts,
            "whitened_bytes_available": len(whitened_pending), "whitened_bytes_consumed": whitened_consumed,
            "whitened_bytes_pending_after": len(whitened_left), "output_sha256": output_sha,
            "digits_preview": "".join(map(str, digits[:200])),
        }
        new_state["last_generation"] = last_generation
    p = save_state(source, new_state, state_dir)

    result = {
        "source": source,
        "start_time_utc": iso_z(start_dt), "end_time_utc": iso_z(end_dt), "count": count,
        "digits": digits, "text": text, "output_sha256": output_sha,
        "counter_start": counter_start, "counter_end_exclusive": next_counter,
        "blocks_hashed_this_call": blocks_hashed,
        "raw_values_ingested_this_call": raw_values_ingested,
        "new_timestamps_count": raw_values_ingested,
        "first_new_timestamp_utc": first_new_ts, "last_new_timestamp_utc": last_new_ts,
        "segments_started_this_call": segments_started_this_call,
        "discarded_segment_tail_bytes_this_call": discarded_this_call,
        "pending_raw_bytes_after": len(pending_raw),
        "whitened_bytes_available": len(whitened_pending), "whitened_bytes_consumed": whitened_consumed,
        "whitened_bytes_pending_after": len(whitened_left),
        "total_digits_generated_after": new_state["total_digits_generated"],
        "total_processed_timestamps_after": len(new_state["processed_timestamps"]),
        "segments_total_after": len(segments),
        "last_segment": segments[-1] if segments else None,
        "state_file": str(p),
        "state_dir": str(state_dir if state_dir is not None else get_state_dir()),
        "source_meta": source_meta, "mapping": mapping_info,
        "input_encoding": ENCODING,
        "salt_derivation": SALT_DERIVATION,
        "public_repro_salt_hex": PUBLIC_REPRO_SALT.hex(),
    }
    log_entry = {
        "event": event, "utc": now, "source": source, "state_file": str(p),
        "start_time_utc": iso_z(start_dt), "end_time_utc": iso_z(end_dt), "count": count,
        "counter_start": counter_start, "counter_end_exclusive": next_counter,
        "blocks_hashed_this_call": blocks_hashed,
        "counter_first_block": counter_start if blocks_hashed else None,
        "counter_last_block": next_counter - 1 if blocks_hashed else None,
        "new_timestamps_count": raw_values_ingested,
        "first_new_timestamp_utc": first_new_ts, "last_new_timestamp_utc": last_new_ts,
        "segments_started_this_call": segments_started_this_call,
        "discarded_segment_tail_bytes_this_call": discarded_this_call,
        "pending_raw_bytes_after": len(pending_raw),
        "whitened_bytes_available": len(whitened_pending),
        "whitened_bytes_consumed": whitened_consumed,
        "whitened_bytes_pending_after": len(whitened_left),
        "total_digits_generated_after": new_state["total_digits_generated"],
        "total_processed_timestamps_after": len(new_state["processed_timestamps"]),
        "segments_total_after": len(segments),
        "last_segment": segments[-1] if segments else None,
        "output_sha256": output_sha,
        "digits_preview": "".join(map(str, digits[:80])) if digits else "",
        "input_encoding": ENCODING,
    }
    _append_log(log_entry)
    return result


def generate_from_source(source: str, start_time: str | datetime, end_time: str | datetime, count: int) -> dict[str, Any]:
    """Required unified interface: generate ``count`` dice digits for one source/time range.

    State (counter, pending raw/whitened bytes, processed timestamps, last segment
    timestamp) is loaded from and saved to a per-source state file. Calls should
    be made in chronological order. State is committed only on success; if the
    range has insufficient unprocessed data, no state is written.
    """
    return _process(source, start_time, end_time, count, state_dir=None, event="generate")


def ingest_source_queue(source: str, start_time: str | datetime, end_time: str | datetime) -> dict[str, Any]:
    """Ingest new raw timestamps into the source queue without mapping digits (count=0).

    Used by the live-update experiment. Still hashes completed raw blocks with
    the same monotonically increasing counter and persists all state.
    """
    return _process(source, start_time, end_time, 0, state_dir=None, event="queue_ingest")


def reset_source_state(source: str, state_dir: Path | None = None) -> None:
    p = state_path(source, state_dir)
    if p.exists():
        p.unlink()
