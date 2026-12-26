"""Source adapters for the unified fifth-stage multi-source interface.

All observations come from real, public measurements already stored in the
repository:

* NMDB NEST Original 1-minute neutron-monitor count rates (OULU, APTY, NAIN);
* NOAA SWPC GOES-18/GOES-19 XRS-B 1-minute operational flux JSON;
* Parkes PSRFITS fold-mode SUBINT payloads (J0437-4715, J1022+1001);
* IceCube public ODF DOM hit ``q,t`` payloads (three local public ODF samples:
  the default LargeNChSample_122252 run, IC59 run 115150, and run 121585).

Classification (from the fifth-stage audit) is metadata, not a randomness
claim: A = current primary sources, B = historical real-observation sources,
C = limited-availability sources.  Nothing in this module invents timestamps or
fills missing observations.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..config import PROJECT_ROOT
from ..core.purify import purify_payload
from ..sources.base import sha256_file
from ..sources.psrfits import PSRFITSSource
from .odf import ODFError, iter_event_qt

# Legacy domain-separation label from the cloud phase3/phase4 stateful engine.
# It is kept explicitly here (not the local v1 rename label) so the unified
# interface continues existing cloud counters/state and reproduces phase4
# outputs exactly.  Core whitening and rejection mapping are unchanged.
LEGACY_WHITEN_DOMAIN = b"pulsar-entropy:v2:whiten:sha256-ctr"
SALT_DERIVATION = "SHA-256('icecube-random-experiment:v1:reproducible-salt')"
PUBLIC_REPRO_SALT = hashlib.sha256(b"icecube-random-experiment:v1:reproducible-salt").digest()

ICE_FRAME_START = b"\x00ICECUBE_ODF_EVENT_V1\x00"
ICE_FRAME_END = b"\x00END_ICECUBE_ODF_EVENT_V1\x00"
ICE_FRAME_LEN = struct.Struct(">Q")
DEFAULT_ICECUBE_MAX_EVENTS = 64


class SourceUnavailableError(RuntimeError):
    """Raised when the repository/configured data root lacks a real source file."""


class SourceDataError(RuntimeError):
    """Raised when a real source file exists but cannot be parsed safely."""


@dataclass(frozen=True)
class SourceSpec:
    name: str
    tier: str
    source_class: str
    label: str
    product_class: str
    notes: str
    cadence_seconds: Optional[float] = None
    data_role: str = "archive"
    online_supported: bool = False
    online_url: Optional[str] = None


_NMDB_RT_URL = "https://www.nmdb.eu/rt/realtime.txt"
_GOES18_1D_URL = "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json"
_GOES19_1D_URL = "https://services.swpc.noaa.gov/json/goes/secondary/xrays-1-day.json"

SOURCE_SPECS: dict[str, SourceSpec] = {
    "NMDB_OULU": SourceSpec(
        name="NMDB_OULU", tier="A", source_class="time_series",
        label="NMDB OULU（Oulu 中子监测站）",
        product_class="NMDB NEST Original 未校正 1 分钟计数率 + 实时新增观测",
        notes="主力来源。只使用真实时间戳；60 秒缺口切断分段，不插值、不补齐。支持在线获取 NMDB 最新实时快照。",
        cadence_seconds=60.0,
        data_role="near_real_time", online_supported=True, online_url=_NMDB_RT_URL,
    ),
    "NMDB_APTY": SourceSpec(
        name="NMDB_APTY", tier="A", source_class="time_series",
        label="NMDB APTY（Apatity 中子监测站）",
        product_class="NMDB NEST Original 未校正 1 分钟计数率 + 实时新增观测",
        notes="主力来源，与 OULU 独立建状态、独立分段。支持在线获取 NMDB 最新实时快照。",
        cadence_seconds=60.0,
        data_role="near_real_time", online_supported=True, online_url=_NMDB_RT_URL,
    ),
    "GOES18_XRSB": SourceSpec(
        name="GOES18_XRSB", tier="A", source_class="time_series",
        label="GOES-18 XRS-B 0.1–0.8 nm",
        product_class="NOAA SWPC 业务 1 分钟平均通量 JSON（非 1 秒科学质量 L2）",
        notes="主力辅助来源。过滤电子污染标记、非有限值与非正值零值；不插值。支持在线获取 SWPC 最新 1 天业务 JSON。",
        cadence_seconds=60.0,
        data_role="near_real_time", online_supported=True, online_url=_GOES18_1D_URL,
    ),
    "PARKES_J0437_PSRFITS": SourceSpec(
        name="PARKES_J0437_PSRFITS", tier="B", source_class="subintegration_stream",
        label="Parkes PSRFITS J0437-4715",
        product_class="Parkes 64 m PSRFITS fold-mode 真实观测（SUBINT 原始 int16 载荷）",
        notes="历史真实观测/归档来源。每个 SUBINT 独立成段，身份键 = 文件 SHA-256 + 子积分行号。无近实时获取模式。",
        data_role="archive",
    ),
    "PARKES_J1022_PSRFITS": SourceSpec(
        name="PARKES_J1022_PSRFITS", tier="B", source_class="subintegration_stream",
        label="Parkes PSRFITS J1022+1001",
        product_class="Parkes 64 m PSRFITS fold-mode 真实观测（SUBINT 原始 int16 载荷）",
        notes="历史真实观测/归档来源。每个 SUBINT 独立成段，身份键 = 文件 SHA-256 + 子积分行号。无近实时获取模式。",
        data_role="archive",
    ),
    "ICECUBE_ODF_QT": SourceSpec(
        name="ICECUBE_ODF_QT", tier="B", source_class="event_stream",
        label="IceCube ODF DOM q/t 事件帧（LargeNChSample 122252）",
        product_class="IceCube 公开 ODF 触发/校准 DOM hit 数据（非原始 PMT 电压波形）",
        notes="历史真实观测/归档来源。默认 2013-04-27 run 122252 大样本；每个事件独立成段，身份键 = 文件 SHA-256 + 事件索引 + 真实起始 tick。无近实时获取模式。",
        data_role="archive",
    ),
    "ICECUBE_ODF_IC59_RUN115150": SourceSpec(
        name="ICECUBE_ODF_IC59_RUN115150", tier="B", source_class="event_stream",
        label="IceCube ODF DOM q/t 事件帧（IC59 run 115150）",
        product_class="IceCube 公开 ODF 触发/校准 DOM hit 数据（2010 IC59 探测器配置，非原始 PMT 电压波形）",
        notes="历史真实观测/归档来源。2010-01-01 IC59 样本（8,348 事件 / 466,727 DOM hit）；每个事件独立成段，身份键 = 文件 SHA-256 + 事件索引 + 真实起始 tick。无近实时获取模式。",
        data_role="archive",
    ),
    "ICECUBE_ODF_RUN121585": SourceSpec(
        name="ICECUBE_ODF_RUN121585", tier="B", source_class="event_stream",
        label="IceCube ODF DOM q/t 事件帧（run 121585）",
        product_class="IceCube 公开 ODF 触发/校准 DOM hit 数据（2013-01 小样本，非原始 PMT 电压波形）",
        notes="历史真实观测/归档来源。2013-01-09～10 小样本（71 事件 / 15,975 DOM hit，足够 10,000 骰子但不宜单独作大样本）；每个事件独立成段，身份键 = 文件 SHA-256 + 事件索引 + 真实起始 tick。无近实时获取模式。",
        data_role="archive",
    ),
    "NMDB_NAIN": SourceSpec(
        name="NMDB_NAIN", tier="C", source_class="time_series",
        label="NMDB NAIN（Nain 中子监测站）",
        product_class="NMDB NEST Original 未校正 1 分钟计数率 + 实时新增观测",
        notes="有限可用来源，保留接入但不作为主力；缺失分钟不补齐。支持在线获取 NMDB 最新实时快照。",
        cadence_seconds=60.0,
        data_role="near_real_time", online_supported=True, online_url=_NMDB_RT_URL,
    ),
    "GOES19_XRSB": SourceSpec(
        name="GOES19_XRSB", tier="C", source_class="time_series",
        label="GOES-19 XRS-B 0.1–0.8 nm",
        product_class="NOAA SWPC 业务 1 分钟平均通量 JSON（非 1 秒科学质量 L2）",
        notes="有限可用来源。零值/电子污染行不进入生成器；一行的业务质量定义需继续监测。支持在线获取 SWPC 最新 1 天业务 JSON。",
        cadence_seconds=60.0,
        data_role="near_real_time", online_supported=True, online_url=_GOES19_1D_URL,
    ),
}

SOURCE_NAMES: tuple[str, ...] = tuple(SOURCE_SPECS)
PRIMARY_SOURCES: tuple[str, ...] = tuple(s.name for s in SOURCE_SPECS.values() if s.tier == "A")


@dataclass(frozen=True)
class Observation:
    source: str
    identity: str
    timestamp_utc: datetime
    payload: bytes
    payload_bytes: int
    physical_bytes: int
    framing_bytes: int
    units: int
    unit_label: str
    payload_kind: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoadedSource:
    spec: SourceSpec
    observations: list[Observation]
    meta: dict[str, Any]
    quality: dict[str, Any]


_CACHE: dict[tuple, LoadedSource] = {}


def clear_observation_cache() -> None:
    _CACHE.clear()


def resolve_data_root(data_root: Optional[str | os.PathLike[str]] = None) -> Path:
    if data_root:
        return Path(data_root).expanduser().resolve()
    env = os.environ.get("LIGHTYEAR_MULTISOURCE_DATA_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return Path(PROJECT_ROOT).resolve()


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        raise ValueError("empty timestamp")
    text = text.replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_seconds(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_precise(dt: datetime) -> str:
    text = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return text.rstrip("0").rstrip(".") + "Z"


def _file_stamp(path: Path) -> tuple[str, int, int]:
    if not path.exists():
        return (str(path), -1, -1)
    st = path.stat()
    return (str(path), int(st.st_size), int(st.st_mtime_ns))


def source_file_paths(source: str, data_root: Optional[str | os.PathLike[str]] = None,
                      nmdb_mode: str = "original_plus_live") -> list[tuple[str, Path]]:
    """Return (role, path) pairs of real source files for a source."""
    root = resolve_data_root(data_root)
    if source not in SOURCE_SPECS:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCE_NAMES}")
    if source.startswith("NMDB_"):
        sta = source.split("_", 1)[1]
        out: list[tuple[str, Path]] = []
        if nmdb_mode != "live_only" and nmdb_mode != "live_new_only":
            out.append(("historical_7d_original",
                        root / "phase4" / "NMDB" / "historical" / f"{sta}_7d_original.csv"))
        out.append(("live_new",
                    root / "phase4" / "NMDB" / "live" / "new" / f"{sta}.csv"))
        return out
    if source == "GOES18_XRSB":
        return [("swpc_7day", root / "phase4" / "GOES" / "raw" / "swpc_goes18_primary_xrays_7day.json")]
    if source == "GOES19_XRSB":
        return [("swpc_7day", root / "phase4" / "GOES" / "raw" / "swpc_goes19_secondary_xrays_7day.json")]
    if source == "PARKES_J0437_PSRFITS":
        return [("psrfits", root / "data_raw" / "paf_241017_160822_B02.rf")]
    if source == "PARKES_J1022_PSRFITS":
        return [("psrfits", root / "pulsar_entropy" / "data" / "downloads" / "paf_241013_233305_B01.rf")]
    if source == "ICECUBE_ODF_QT":
        return [("odf", root / "icecube_random" / "raw" / "LargeNChSample_122252.odf.gz")]
    if source == "ICECUBE_ODF_IC59_RUN115150":
        return [("odf", root / "icecube_random" / "raw" / "test-data" /
                 "Level1_IC59_data_Run00115150_Part00000000.odf.gz")]
    if source == "ICECUBE_ODF_RUN121585":
        return [("odf", root / "icecube_random" / "raw" / "neutrinos_run_121585.odf.gz")]
    raise ValueError(f"unhandled source {source}")


def _require_files(source: str, paths: list[tuple[str, Path]]) -> None:
    missing = [str(p) for _, p in paths if not p.is_file()]
    if missing:
        raise SourceUnavailableError(
            f"source {source}: required real observation file(s) missing: {', '.join(missing)}")


def _float64_observation(source: str, identity: str, dt: datetime, value: float) -> Observation:
    x = float(value)
    if not np.isfinite(x):
        raise ValueError(f"non-finite value for {source} at {identity}: {value!r}")
    payload = struct.pack("<d", x)
    return Observation(
        source=source,
        identity=identity,
        timestamp_utc=dt,
        payload=payload,
        payload_bytes=len(payload),
        physical_bytes=len(payload),
        framing_bytes=0,
        units=1,
        unit_label="values",
        payload_kind="float64_le",
    )


def _load_nmdb(source: str, root: Path, nmdb_mode: str, *,
               files_override: Optional[list[tuple[str, Path]]] = None,
               online_fetch: Optional[dict[str, Any]] = None) -> LoadedSource:
    if nmdb_mode not in ("original_plus_live", "original_only", "live_only", "live_new_only"):
        raise ValueError("nmdb_mode must be original_plus_live|original_only|live_only|live_new_only")
    sta = source.split("_", 1)[1]
    files = files_override if files_override is not None else source_file_paths(source, root, nmdb_mode)
    _require_files(source, files)
    by_identity: dict[str, Observation] = {}
    seen_hist: set[str] = set()
    seen_live: set[str] = set()
    quality = {
        "hist_rows_seen": 0, "live_rows_seen": 0, "valid_rows": 0,
        "invalid_rows": 0, "duplicate_rows": 0,
        "hist_loaded": 0, "live_new_loaded": 0,
        "source_overlap_duplicates_excluded_from_live": 0,
    }
    for role, path in files:
        is_hist = role == "historical_7d_original"
        with path.open("r", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                if is_hist:
                    quality["hist_rows_seen"] += 1
                else:
                    quality["live_rows_seen"] += 1
                try:
                    raw_ts = (row.get("timestamp_utc") or "").strip()
                    if not raw_ts:
                        raise ValueError("missing timestamp")
                    dt = parse_utc(raw_ts)
                    identity = iso_seconds(dt)
                    value = float(row.get("countrate_counts_per_s"))
                    obs = _float64_observation(source, identity, dt, value)
                except Exception:
                    quality["invalid_rows"] += 1
                    continue
                if is_hist:
                    if identity in seen_hist:
                        quality["duplicate_rows"] += 1
                        continue
                    seen_hist.add(identity)
                    by_identity[identity] = obs
                    quality["hist_loaded"] += 1
                else:
                    if identity in seen_live:
                        quality["duplicate_rows"] += 1
                        continue
                    seen_live.add(identity)
                    if identity in by_identity:
                        quality["source_overlap_duplicates_excluded_from_live"] += 1
                        quality["duplicate_rows"] += 1
                        continue
                    by_identity[identity] = obs
                    quality["live_new_loaded"] += 1
    observations = sorted(by_identity.values(), key=lambda o: (o.timestamp_utc, o.identity))
    quality["valid_rows"] = len(observations)
    meta = {
        "source": source,
        "station": sta,
        "tier": SOURCE_SPECS[source].tier,
        "data_mode": "online_latest_snapshot" if online_fetch else nmdb_mode,
        "data_role": SOURCE_SPECS[source].data_role,
        "product_class": SOURCE_SPECS[source].product_class,
        "identity_policy": "UTC minute timestamp (ISO-8601 Z); exact duplicate timestamps are skipped",
        "raw_files": [str(p) for _, p in files],
        "file_sha256": {p.name: sha256_file(str(p)) for _, p in files},
        "coverage_start_utc": iso_seconds(observations[0].timestamp_utc) if observations else None,
        "coverage_end_utc": iso_seconds(observations[-1].timestamp_utc) if observations else None,
        "encoding": "IEEE-754 binary64 little-endian (<f8), 8 bytes/value",
        "no_interpolation": True,
        "no_gap_fill": True,
    }
    if online_fetch is not None:
        meta["online_fetch"] = dict(online_fetch)
        meta["online_fetch_note"] = (
            "Online latest snapshot downloaded from the public upstream endpoint and cached "
            "immutably with SHA-256 verification; late/revised rows for already-processed "
            "minute identities are never re-ingested.")
    return LoadedSource(SOURCE_SPECS[source], observations, meta, quality)


def _load_goes(source: str, root: Path, *,
               online_fetch: Optional[dict[str, Any]] = None) -> LoadedSource:
    sat = 18 if source == "GOES18_XRSB" else 19
    if online_fetch is not None:
        path = Path(online_fetch["data_path"])
    else:
        files = source_file_paths(source, root)
        _require_files(source, files)
        path = files[0][1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SourceDataError(f"failed to parse GOES JSON {path}: {exc}") from exc
    if not isinstance(raw, list):
        raise SourceDataError(f"GOES JSON {path} is not a list of records")
    by_identity: dict[str, Observation] = {}
    quality = {
        "rows_total": len(raw), "skipped_other_energy": 0, "skipped_other_satellite": 0,
        "invalid_electron_contaminated": 0, "invalid_zero_or_negative": 0,
        "invalid_nonfinite": 0, "invalid_unparsable": 0, "duplicate_timestamps": 0,
        "valid_rows": 0,
    }
    for row in raw:
        if not isinstance(row, dict):
            quality["invalid_unparsable"] += 1
            continue
        if row.get("energy") != "0.1-0.8nm":
            quality["skipped_other_energy"] += 1
            continue
        try:
            row_sat = int(row.get("satellite", sat))
        except Exception:
            row_sat = -1
        if row_sat != sat:
            quality["skipped_other_satellite"] += 1
            continue
        if row.get("electron_contaminaton") is True:
            quality["invalid_electron_contaminated"] += 1
            continue
        try:
            value = float(row.get("flux"))
        except Exception:
            quality["invalid_unparsable"] += 1
            continue
        if not np.isfinite(value):
            quality["invalid_nonfinite"] += 1
            continue
        if value <= 0:
            quality["invalid_zero_or_negative"] += 1
            continue
        try:
            dt = parse_utc(row.get("time_tag"))
            identity = iso_seconds(dt)
            obs = _float64_observation(source, identity, dt, value)
        except Exception:
            quality["invalid_unparsable"] += 1
            continue
        if identity in by_identity:
            quality["duplicate_timestamps"] += 1
            continue
        by_identity[identity] = obs
    observations = sorted(by_identity.values(), key=lambda o: (o.timestamp_utc, o.identity))
    quality["valid_rows"] = len(observations)
    meta = {
        "source": source,
        "satellite": sat,
        "channel": "XRS-B 0.1-0.8nm",
        "tier": SOURCE_SPECS[source].tier,
        "data_mode": "online_latest_snapshot" if online_fetch else "local_snapshot",
        "data_role": SOURCE_SPECS[source].data_role,
        "product_class": SOURCE_SPECS[source].product_class,
        "identity_policy": "UTC minute time_tag (ISO-8601 Z); duplicate timestamps are skipped",
        "raw_files": [str(path)],
        "file_sha256": {path.name: sha256_file(str(path))},
        "coverage_start_utc": iso_seconds(observations[0].timestamp_utc) if observations else None,
        "coverage_end_utc": iso_seconds(observations[-1].timestamp_utc) if observations else None,
        "quality_filter": "exclude electron_contaminaton=true, non-finite flux, and flux<=0; no interpolation",
        "electron_contamination_field_semantics": (
            "SWPC flag; GOES-19 zero rows are mostly flagged but at least one zero row is not flagged, "
            "so flux<=0 is also excluded as an invalid operational sentinel. This is a data-quality "
            "decision, not proof that all remaining operational values are science-quality."),
        "encoding": "IEEE-754 binary64 little-endian (<f8), 8 bytes/value",
        "no_interpolation": True,
        "no_gap_fill": True,
    }
    if online_fetch is not None:
        meta["online_fetch"] = dict(online_fetch)
        meta["online_fetch_note"] = (
            "Online latest SWPC 1-day operational JSON cached immutably with SHA-256 verification; "
            "this is a 1-minute operational product, not NCEI 1-second science-quality L2 data.")
    return LoadedSource(SOURCE_SPECS[source], observations, meta, quality)


def _load_psrfits(source: str, root: Path) -> LoadedSource:
    files = source_file_paths(source, root)
    _require_files(source, files)
    path = files[0][1]
    try:
        src = PSRFITSSource(str(path))
        md = src.inspect()
    except Exception as exc:
        raise SourceDataError(f"failed to parse PSRFITS {path}: {exc}") from exc
    expected = "J0437-4715" if source == "PARKES_J0437_PSRFITS" else "J1022+1001"
    if expected not in str(md.target):
        raise SourceDataError(f"{path} target {md.target!r} does not match {expected}")
    observations: list[Observation] = []
    quality = {
        "n_subints": len(md.blocks), "raw_payload_samples": 0,
        "purified_values_total": 0, "purified_bytes_total": 0,
        "outliers_removed_total": 0, "discarded_tail_samples_total": 0,
    }
    for block in md.blocks:
        try:
            data = np.asarray(src.read_block(block.index)).ravel()
            pur = purify_payload(
                data, adapter_name="psrfits", pols=md.pols, channels=md.channels,
                phase_bins=md.phase_bins, mad_k=4.0, input_sample_dtype=md.sample_dtype,
            )
        except Exception as exc:
            raise SourceDataError(f"failed to purify {path} subint {block.index}: {exc}") from exc
        raw_bytes = bytes(pur["raw_bytes"])
        stats = pur["stats"]
        identity = f"psrfits:{md.sha256}:subint:{block.index}"
        dt = parse_utc(block.start_utc)
        obs = Observation(
            source=source,
            identity=identity,
            timestamp_utc=dt,
            payload=raw_bytes,
            payload_bytes=len(raw_bytes),
            physical_bytes=len(raw_bytes),
            framing_bytes=0,
            units=int(stats.get("kept_samples", 0)),
            unit_label="purified_int16_residuals",
            payload_kind="purified_int16_le",
            metadata={
                "subint_index": int(block.index),
                "start_utc": block.start_utc,
                "end_utc": block.end_utc,
                "raw_samples": int(data.size),
                "kept_samples": int(stats.get("kept_samples", 0)),
                "outliers_removed": int(stats.get("outliers_removed", 0)),
            },
        )
        observations.append(obs)
        quality["raw_payload_samples"] += int(data.size)
        quality["purified_values_total"] += obs.units
        quality["purified_bytes_total"] += len(raw_bytes)
        quality["outliers_removed_total"] += int(stats.get("outliers_removed", 0))
    observations.sort(key=lambda o: (o.timestamp_utc, o.identity))
    meta = {
        "source": source,
        "tier": SOURCE_SPECS[source].tier,
        "product_class": SOURCE_SPECS[source].product_class,
        "identity_policy": "PSRFITS file SHA-256 + SUBINT row index; real SUBINT start_utc retained",
        "raw_files": [str(path)],
        "psrfits_file_sha256": md.sha256,
        "telescope": md.telescope,
        "target": md.target,
        "obs_mode": md.obs_mode,
        "coverage_start_utc": md.start_utc,
        "coverage_end_utc": md.end_utc,
        "n_subints": len(md.blocks),
        "payload_construction": (
            "Each SUBINT is purified with the existing lightyear_moment.core.purify.purify_payload "
            "(per-series DC removal -> first difference -> per-series median/MAD clip -> int16 LE). "
            "SUBINTs are never mixed; incomplete 64-byte tails are discarded."),
        "encoding": "purified signed int16 little-endian (<i2), 2 bytes/residual",
        "no_interpolation": True,
        "no_gap_fill": True,
    }
    return LoadedSource(SOURCE_SPECS[source], observations, meta, quality)


def _load_icecube(source: str, root: Path, max_events: Optional[int]) -> LoadedSource:
    files = source_file_paths(source, root)
    _require_files(source, files)
    path = files[0][1]
    limit = int(max_events if max_events is not None else
                os.environ.get("LIGHTYEAR_ICECUBE_MAX_EVENTS", DEFAULT_ICECUBE_MAX_EVENTS))
    if limit <= 0:
        raise ValueError("icecube_max_events must be positive")
    file_sha = sha256_file(str(path))
    observations: list[Observation] = []
    quality = {
        "events_loaded": 0, "hits_loaded": 0, "physical_q_t_bytes": 0,
        "framing_bytes": 0, "scan_limit": limit, "scan_limit_reached": False,
    }
    more_seen = False
    try:
        for ev in iter_event_qt(path, max_events=limit + 1):
            if len(observations) >= limit:
                more_seen = True
                break
            dt = ev.start_utc
            identity = f"icecube:{file_sha}:event:{ev.source_index}:{ev.start_time_ticks}"
            frame = (
                ICE_FRAME_START
                + ICE_FRAME_LEN.pack(ev.n_hits)
                + ev.raw_qt
                + ICE_FRAME_END
            )
            obs = Observation(
                source=source,
                identity=identity,
                timestamp_utc=dt,
                payload=frame,
                payload_bytes=len(frame),
                physical_bytes=len(ev.raw_qt),
                framing_bytes=len(frame) - len(ev.raw_qt),
                units=int(ev.n_hits),
                unit_label="dom_hits",
                payload_kind="icecube_framed_qt_v1",
                metadata={
                    "event_index": int(ev.source_index),
                    "start_time_ticks": int(ev.start_time_ticks),
                    "run_id": int(ev.run_id),
                    "year": int(ev.year),
                    "n_hits": int(ev.n_hits),
                },
            )
            observations.append(obs)
            quality["events_loaded"] += 1
            quality["hits_loaded"] += int(ev.n_hits)
            quality["physical_q_t_bytes"] += int(len(ev.raw_qt))
            quality["framing_bytes"] += int(len(frame) - len(ev.raw_qt))
    except ODFError as exc:
        raise SourceDataError(f"failed to parse IceCube ODF {path}: {exc}") from exc
    quality["scan_limit_reached"] = bool(more_seen)
    observations.sort(key=lambda o: (o.timestamp_utc, o.identity))
    meta = {
        "source": source,
        "tier": SOURCE_SPECS[source].tier,
        "product_class": SOURCE_SPECS[source].product_class,
        "identity_policy": (
            "IceCube ODF file SHA-256 + event index + exact event start_time_ticks; "
            "real event start_utc retained as observation time"),
        "raw_files": [str(path)],
        "odf_file_sha256": file_sha,
        "coverage_start_utc": iso_precise(observations[0].timestamp_utc) if observations else None,
        "coverage_end_utc": iso_precise(observations[-1].timestamp_utc) if observations else None,
        "events_loaded": len(observations),
        "events_scan_limit": limit,
        "events_scan_limit_reached": bool(more_seen),
        "payload_construction": (
            "Per event: FRAME_START(22B) + uint64_be(n_hits) + n_hits*(raw_odf_q_8B||raw_odf_t_8B) + "
            "FRAME_END(27B). Framing is metadata and never claimed as physical entropy."),
        "encoding": "raw ODF q,t fields, 8 bytes each (16 bytes/hit); event frame markers are ASCII framing",
        "no_interpolation": True,
        "no_gap_fill": True,
    }
    return LoadedSource(SOURCE_SPECS[source], observations, meta, quality)


def load_source(source: str, *, data_root: Optional[str | os.PathLike[str]] = None,
                nmdb_mode: str = "original_plus_live",
                icecube_max_events: Optional[int] = None,
                online: bool = False,
                online_cache_dir: Optional[str | os.PathLike[str]] = None,
                online_timeout: float = 20.0,
                online_retries: int = 2,
                fetched_at: Optional[str | datetime] = None) -> LoadedSource:
    """Load real observations for one source.

    By default reads the local snapshot files in the repository/data root.
    With ``online=True`` an NMDB/GOES public upstream snapshot is fetched and
    cached immutably first; archive-only sources (Parkes, IceCube) reject
    online mode.  Results are cached by input file stat stamps for local mode
    and by snapshot hashes for online mode.
    """
    if source not in SOURCE_SPECS:
        raise ValueError(f"unknown source {source!r}; supported: {SOURCE_NAMES}")
    spec = SOURCE_SPECS[source]
    root = resolve_data_root(data_root)
    online_fetch: Optional[dict[str, Any]] = None
    files_override: Optional[list[tuple[str, Path]]] = None
    if online:
        from .online import fetch_online_snapshot
        online_fetch = fetch_online_snapshot(
            source, cache_dir=online_cache_dir, timeout=online_timeout,
            retries=online_retries, fetched_at=fetched_at)
        role = "online_nmdb_realtime" if source.startswith("NMDB_") else "online_swpc_1day"
        data_path = Path(online_fetch["data_path"])
        files_override = [(role, data_path)]
        key = None
    else:
        paths = source_file_paths(source, root, nmdb_mode)
        key = (
            source, str(root), nmdb_mode, int(icecube_max_events) if icecube_max_events else None,
            tuple(_file_stamp(p) for _, p in paths),
        )
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
    if spec.source_class == "time_series" and source.startswith("NMDB_"):
        loaded = _load_nmdb(source, root, nmdb_mode, files_override=files_override,
                            online_fetch=online_fetch)
    elif spec.source_class == "time_series" and source.startswith("GOES"):
        loaded = _load_goes(source, root, online_fetch=online_fetch)
    elif spec.source_class == "subintegration_stream":
        loaded = _load_psrfits(source, root)
    elif spec.source_class == "event_stream":
        loaded = _load_icecube(source, root, icecube_max_events)
    else:  # defensive
        raise ValueError(f"no adapter for {source}")
    if key is not None:
        _CACHE[key] = loaded
    return loaded


def source_summary(source: str, *, data_root: Optional[str | os.PathLike[str]] = None,
                   nmdb_mode: str = "original_plus_live",
                   icecube_max_events: Optional[int] = None) -> dict[str, Any]:
    """Return a JSON-friendly catalog/quality summary for one source."""
    spec = SOURCE_SPECS[source]
    base = {
        "name": spec.name, "tier": spec.tier, "source_class": spec.source_class,
        "label": spec.label, "product_class": spec.product_class, "notes": spec.notes,
        "data_role": spec.data_role,
        "online_supported": bool(spec.online_supported),
        "online_url": spec.online_url,
        "online_mode_note": (
            "可在线获取最新公开快照（联网下载、缓存、SHA-256 校验）；关闭在线选项时读取本地快照。"
            if spec.online_supported else
            "归档来源：无公开近实时接口，仅支持本地/归档快照，不宣称实时。"),
    }
    try:
        loaded = load_source(source, data_root=data_root, nmdb_mode=nmdb_mode,
                             icecube_max_events=icecube_max_events)
    except Exception as exc:
        base.update({"available": False, "error": f"{type(exc).__name__}: {exc}",
                     "observations": 0, "coverage_start_utc": None, "coverage_end_utc": None})
        return base
    obs = loaded.observations
    base.update({
        "available": True,
        "observations": len(obs),
        "coverage_start_utc": loaded.meta.get("coverage_start_utc"),
        "coverage_end_utc": loaded.meta.get("coverage_end_utc"),
        "quality": loaded.quality,
        "meta": loaded.meta,
    })
    return base


def source_catalog(*, data_root: Optional[str | os.PathLike[str]] = None,
                   nmdb_mode: str = "original_plus_live",
                   icecube_max_events: Optional[int] = None) -> list[dict[str, Any]]:
    return [source_summary(name, data_root=data_root, nmdb_mode=nmdb_mode,
                           icecube_max_events=icecube_max_events) for name in SOURCE_NAMES]


__all__ = [
    "LEGACY_WHITEN_DOMAIN", "SALT_DERIVATION", "PUBLIC_REPRO_SALT",
    "ICE_FRAME_START", "ICE_FRAME_END", "ICE_FRAME_LEN",
    "DEFAULT_ICECUBE_MAX_EVENTS", "SourceUnavailableError", "SourceDataError",
    "SourceSpec", "SOURCE_SPECS", "SOURCE_NAMES", "PRIMARY_SOURCES",
    "Observation", "LoadedSource", "load_source", "source_summary",
    "source_catalog", "source_file_paths", "resolve_data_root", "parse_utc",
    "iso_seconds", "iso_precise", "clear_observation_cache",
]