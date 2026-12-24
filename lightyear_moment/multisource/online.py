"""Online latest-snapshot fetching for near-real-time physical observation sources.

Public, anonymous endpoints only:

* NMDB ``realtime.txt`` — rolling real-time feed for all stations; each
  supported station (OULU / APTY / NAIN) is filtered into a normalized CSV.
* NOAA SWPC GOES primary/secondary ``xrays-1-day.json`` — operational
  1-minute X-ray flux products for GOES-18 (primary) and GOES-19 (secondary).

Parkes PSRFITS and IceCube ODF are archive-only in this project and are not
served by this module.  No value is synthesized, interpolated, or gap-filled.
Each fetched response is preserved as an immutable, SHA-256-verified cache
snapshot with a manifest so provenance can point at the exact bytes used.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .sources import SourceDataError, SourceUnavailableError

ONLINE_SCHEMA = "lightyear-moment.online-snapshot/v1"
NMDB_REALTIME_URL = "https://www.nmdb.eu/rt/realtime.txt"
GOES_ONLINE_URLS = {
    "GOES18_XRSB": "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json",
    "GOES19_XRSB": "https://services.swpc.noaa.gov/json/goes/secondary/xrays-1-day.json",
}
ONLINE_SOURCE_URLS = {
    "NMDB_OULU": NMDB_REALTIME_URL,
    "NMDB_APTY": NMDB_REALTIME_URL,
    "NMDB_NAIN": NMDB_REALTIME_URL,
    **GOES_ONLINE_URLS,
}
ONLINE_SOURCE_NAMES: tuple[str, ...] = tuple(ONLINE_SOURCE_URLS)
NMDB_ONLINE_STATIONS = {
    "NMDB_OULU": "OULU", "NMDB_APTY": "APTY", "NMDB_NAIN": "NAIN",
}
GOES_ONLINE_SATELLITES = {"GOES18_XRSB": 18, "GOES19_XRSB": 19}
MAX_RESPONSE_BYTES = {"NMDB": 2_000_000, "GOES": 5_000_000}
DEFAULT_ONLINE_TIMEOUT = 20.0
DEFAULT_ONLINE_RETRIES = 2
USER_AGENT = (
    "lightyear-moment/1.0 (public-observation reader; "
    "https://github.com/www1223990/lightyear-moment)"
)
DEFAULT_ONLINE_CACHE_DIR_NAME = "multisource_online_cache"

LICENSE_NOTES = {
    "NMDB": (
        "NMDB realtime.txt is an experimental public service; the upstream header asks users to "
        "read http://www.nmdb.eu/nest/statements.html before using the data. Fetch at low frequency "
        "and keep the raw snapshot/hash."
    ),
    "GOES": (
        "NOAA SWPC public JSON. This is the operational 1-minute GOES XRS-B product, not NCEI "
        "science-quality 1-second L2 data; NOAA/SWPC attribution and data-quality caveats apply."
    ),
}

def default_online_cache_dir() -> Path:
    env = os.environ.get("LIGHTYEAR_MULTISOURCE_ONLINE_CACHE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return Path.home() / "LightyearMoment" / DEFAULT_ONLINE_CACHE_DIR_NAME


def online_source_url(source: str) -> str:
    try:
        return ONLINE_SOURCE_URLS[source]
    except KeyError as exc:
        raise SourceUnavailableError(
            f"source {source!r} is an archive/local-only source; it has no online near-real-time endpoint"
        ) from exc


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> datetime:
    text = str(value).strip().replace(" ", "T")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _http_get(url: str, timeout: float, accept: str, max_bytes: int) -> tuple[int, dict[str, str], bytes]:
    """Small stdlib-only GET helper (kept separate so tests can mock it)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": accept,
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        headers = {str(k).lower(): str(v) for k, v in (resp.headers or {}).items()}
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise SourceDataError(
                    f"online response from {url} exceeds cap of {max_bytes} bytes")
            chunks.append(chunk)
        return status, headers, b"".join(chunks)


def _sleep(seconds: float) -> None:
    time.sleep(max(0.0, seconds))


def _download_response(source: str, *, timeout: float, retries: int) -> tuple[int, dict[str, str], bytes]:
    url = online_source_url(source)
    kind = "NMDB" if source.startswith("NMDB_") else "GOES"
    accept = "text/plain" if kind == "NMDB" else "application/json"
    max_bytes = MAX_RESPONSE_BYTES[kind]
    attempts = max(1, int(retries) + 1)
    last_error = "unknown error"
    for attempt in range(attempts):
        try:
            status, headers, body = _http_get(url, timeout=float(timeout), accept=accept, max_bytes=max_bytes)
            if status != 200:
                last_error = f"HTTP {status}"
                retryable = status == 429 or 500 <= int(status) < 600
                if attempt + 1 < attempts and retryable:
                    _sleep(min(2.0 * (attempt + 1), 8.0))
                    continue
                break
            if not body:
                last_error = "empty response body"
                break
            return status, headers, body
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            retry_after = ""
            try:
                retry_after = str(exc.headers.get("Retry-After", "") or "")
            except Exception:
                retry_after = ""
            retryable = exc.code == 429 or 500 <= int(exc.code) < 600
            if attempt + 1 < attempts and retryable:
                delay = min(2.0 * (attempt + 1), 8.0)
                try:
                    delay = min(float(retry_after), 8.0) if retry_after else delay
                except ValueError:
                    pass
                _sleep(delay)
                continue
            if attempt + 1 < attempts and not retryable:
                break
        except SourceDataError:
            raise
        except SourceUnavailableError as exc:
            last_error = str(exc)
            if last_error == "empty response body" or last_error.startswith("HTTP "):
                break
            if attempt + 1 < attempts:
                _sleep(2.0 * (attempt + 1))
                continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < attempts:
                _sleep(2.0 * (attempt + 1))
                continue
    raise SourceUnavailableError(
        f"online fetch failed for {source} from {url} after {attempts} attempt(s): {last_error}. "
        "No local data was substituted; disable online mode to use the local snapshot."
    )


def _parse_nmdb_realtime(raw: bytes, station: str) -> tuple[bytes, dict[str, Any]]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceDataError(f"NMDB realtime response is not valid UTF-8: {exc}") from exc
    by_dt: dict[datetime, float] = {}
    stats: dict[str, Any] = {
        "raw_lines": 0, "comment_or_blank_lines": 0, "data_lines": 0,
        "target_station_rows": 0, "other_station_rows": 0,
        "malformed_lines": 0, "invalid_station_rows": 0,
        "duplicate_timestamps_within_snapshot": 0, "valid_rows": 0,
    }
    for line in text.splitlines():
        stats["raw_lines"] += 1
        s = line.strip()
        if not s or s.startswith("#"):
            stats["comment_or_blank_lines"] += 1
            continue
        stats["data_lines"] += 1
        parts = s.split(";")
        if len(parts) < 3:
            stats["malformed_lines"] += 1
            continue
        ts_text, sta, rate_text = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if sta != station:
            stats["other_station_rows"] += 1
            continue
        stats["target_station_rows"] += 1
        try:
            dt = datetime.strptime(ts_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            stats["invalid_station_rows"] += 1
            continue
        try:
            rate = float(rate_text)
        except ValueError:
            stats["invalid_station_rows"] += 1
            continue
        if not math.isfinite(rate):
            stats["invalid_station_rows"] += 1
            continue
        if dt in by_dt:
            stats["duplicate_timestamps_within_snapshot"] += 1
        # Upstream occasionally repeats a minute; keep the last value in this response.
        by_dt[dt] = rate
    if not by_dt:
        raise SourceDataError(
            f"NMDB realtime response contains no valid {station} rows "
            f"(data_lines={stats['data_lines']}, malformed={stats['malformed_lines']})")
    rows = sorted(by_dt.items(), key=lambda kv: kv[0])
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["timestamp_utc", "countrate_counts_per_s"])
    for dt, rate in rows:
        writer.writerow([_iso_z(dt), repr(float(rate))])
    stats["valid_rows"] = len(rows)
    stats["coverage_start_utc"] = _iso_z(rows[0][0])
    stats["coverage_end_utc"] = _iso_z(rows[-1][0])
    stats["unit"] = "countrate_counts_per_s"
    stats["duplicate_policy"] = (
        "duplicate minute inside one response keeps the last occurrence; "
        "minutes already processed in state are never re-ingested even if revised upstream")
    return buf.getvalue().encode("utf-8"), stats


def _goes_valid_rows(raw: bytes, satellite: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise SourceDataError(f"GOES SWPC response is not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise SourceDataError("GOES SWPC JSON is not a list of records")
    quality: dict[str, Any] = {
        "rows_total": len(data), "skipped_other_energy": 0, "skipped_other_satellite": 0,
        "invalid_electron_contaminated": 0, "invalid_zero_or_negative": 0,
        "invalid_nonfinite": 0, "invalid_unparsable": 0, "duplicate_timestamps": 0,
        "valid_rows": 0,
    }
    seen: set[str] = set()
    valid: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            quality["invalid_unparsable"] += 1
            continue
        if row.get("energy") != "0.1-0.8nm":
            quality["skipped_other_energy"] += 1
            continue
        try:
            row_sat = int(row.get("satellite", satellite))
        except Exception:
            row_sat = -1
        if row_sat != satellite:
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
        if not math.isfinite(value):
            quality["invalid_nonfinite"] += 1
            continue
        if value <= 0:
            quality["invalid_zero_or_negative"] += 1
            continue
        try:
            dt = _parse_iso(row.get("time_tag"))
        except Exception:
            quality["invalid_unparsable"] += 1
            continue
        ident = _iso_z(dt)
        if ident in seen:
            quality["duplicate_timestamps"] += 1
            continue
        seen.add(ident)
        valid.append({"timestamp_utc": ident, "dt": dt, "flux": value})
    if not valid:
        raise SourceDataError(
            f"GOES SWPC response contains no valid XRS-B rows for satellite {satellite} "
            f"(rows_total={quality['rows_total']})")
    valid.sort(key=lambda x: x["dt"])
    quality["valid_rows"] = len(valid)
    quality["coverage_start_utc"] = valid[0]["timestamp_utc"]
    quality["coverage_end_utc"] = valid[-1]["timestamp_utc"]
    return valid, quality


def _verify_file(path: Path, expected_sha: str) -> None:
    if not path.is_file():
        raise SourceDataError(f"cached online snapshot file missing: {path}")
    actual = _sha256_file(path)
    if actual != expected_sha:
        raise SourceDataError(
            f"cached online snapshot hash mismatch for {path}: expected {expected_sha}, got {actual}")


def fetch_online_snapshot(source: str, *, cache_dir: Optional[str | os.PathLike[str]] = None,
                          timeout: float = DEFAULT_ONLINE_TIMEOUT,
                          retries: int = DEFAULT_ONLINE_RETRIES,
                          fetched_at: Optional[str | datetime] = None) -> dict[str, Any]:
    """Fetch the upstream latest response and materialize an immutable cached snapshot.

    Returns a manifest dictionary with paths, SHA-256 hashes, upstream coverage
    and observation age.  Archive-only sources raise ``SourceUnavailableError``.
    Network failures never fall back to local files.
    """
    if source not in ONLINE_SOURCE_URLS:
        raise SourceUnavailableError(
            f"source {source!r} is an archive/local-only source; online latest fetching is "
            f"available only for: {', '.join(ONLINE_SOURCE_NAMES)}")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if retries < 0:
        raise ValueError("retries must be >= 0")
    now = _parse_iso(fetched_at) if isinstance(fetched_at, str) else (
        fetched_at.astimezone(timezone.utc) if isinstance(fetched_at, datetime) and fetched_at.tzinfo
        else fetched_at.replace(tzinfo=timezone.utc) if isinstance(fetched_at, datetime)
        else datetime.now(timezone.utc))
    url = ONLINE_SOURCE_URLS[source]
    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir else default_online_cache_dir()
    source_dir = cache_root / source

    status, headers, raw = _download_response(source, timeout=timeout, retries=retries)
    raw_sha = _sha256_bytes(raw)
    content_type = headers.get("content-type", "")

    kind = "NMDB" if source.startswith("NMDB_") else "GOES"
    if kind == "NMDB":
        station = NMDB_ONLINE_STATIONS[source]
        data_bytes, quality = _parse_nmdb_realtime(raw, station)
        latest_text = quality["coverage_end_utc"]
        latest_dt = _parse_iso(latest_text)
        extension = "txt"
        data_extension = f"{station}.csv"
        parser = "nmdb_realtime_semicolon_v1"
        normalization = (
            "filtered station rows, validated finite count rates, UTC timestamps, sorted and "
            "deduplicated inside the response; kept as CSV consumed by the standard NMDB loader")
        license_note = LICENSE_NOTES["NMDB"]
    else:
        satellite = GOES_ONLINE_SATELLITES[source]
        valid_rows, quality = _goes_valid_rows(raw, satellite)
        latest_text = quality["coverage_end_utc"]
        latest_dt = _parse_iso(latest_text)
        data_bytes = raw
        extension = "json"
        data_extension = "json"
        parser = "swpc_goes_xrays_1day_json_v1"
        normalization = (
            "raw SWPC JSON preserved byte-for-byte; the standard GOES loader filters "
            "XRS-B satellite rows, electron_contaminaton, non-finite and <=0 values")
        license_note = LICENSE_NOTES["GOES"]
    data_sha = _sha256_bytes(data_bytes)
    observation_age = round((now - latest_dt).total_seconds(), 3)
    source_dir.mkdir(parents=True, exist_ok=True)

    latest_manifest_path = source_dir / "latest.json"
    if latest_manifest_path.is_file():
        try:
            prior = json.loads(latest_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prior = None
        if (isinstance(prior, dict) and prior.get("source") == source
                and prior.get("source_url") == url
                and prior.get("raw_sha256") == raw_sha
                and prior.get("data_sha256") == data_sha):
            try:
                _verify_file(Path(prior["raw_path"]), prior["raw_sha256"])
                _verify_file(Path(prior["data_path"]), prior["data_sha256"])
                if not Path(prior.get("manifest_path", "")).is_file():
                    prior = None
            except Exception:
                prior = None
        else:
            prior = None
        if prior is not None:
            reused = dict(prior)
            reused.update({
                "fetched_at_utc": _iso_z(now),
                "http_status": status,
                "content_type": content_type or prior.get("content_type", ""),
                "observation_age_seconds": observation_age,
                "cache_reused": True,
                "snapshot_created_utc": prior.get("snapshot_created_utc") or prior.get("fetched_at_utc"),
                "cache_dir": str(cache_root),
            })
            return reused

    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    snapshot_id = f"{stamp}_{raw_sha[:12]}"
    raw_path = source_dir / f"{snapshot_id}_raw.{extension}"
    if kind == "NMDB":
        data_path = source_dir / f"{snapshot_id}_realtime_{station}.csv"
    else:
        data_path = raw_path
    manifest_path = source_dir / f"{snapshot_id}_manifest.json"

    for path, payload, expected in ((raw_path, raw, raw_sha), (data_path, data_bytes, data_sha)):
        if path.exists():
            _verify_file(path, expected)
        else:
            _write_atomic(path, payload)
            _verify_file(path, expected)

    manifest: dict[str, Any] = {
        "schema": ONLINE_SCHEMA,
        "source": source,
        "data_role": "near_real_time_online_snapshot",
        "source_url": url,
        "parser": parser,
        "normalization": normalization,
        "license_note": license_note,
        "rate_limit_note": "manual/low-frequency refresh; no polling loop; retries honor Retry-After",
        "fetched_at_utc": _iso_z(now),
        "snapshot_created_utc": _iso_z(now),
        "http_status": status,
        "content_type": content_type,
        "raw_bytes": len(raw),
        "raw_sha256": raw_sha,
        "raw_path": str(raw_path),
        "data_bytes": len(data_bytes),
        "data_sha256": data_sha,
        "data_path": str(data_path),
        "manifest_path": str(manifest_path),
        "cache_dir": str(cache_root),
        "snapshot_id": snapshot_id,
        "cache_reused": False,
        "quality": quality,
        "coverage_start_utc": quality["coverage_start_utc"],
        "coverage_end_utc": latest_text,
        "latest_observation_utc": latest_text,
        "observation_age_seconds": observation_age,
        "no_interpolation": True,
        "no_gap_fill": True,
        "archive_source": False,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _write_atomic(manifest_path, manifest_bytes)
    manifest["manifest_sha256"] = _sha256_bytes(manifest_bytes)
    _write_atomic(latest_manifest_path, (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return manifest


__all__ = [
    "ONLINE_SCHEMA", "NMDB_REALTIME_URL", "GOES_ONLINE_URLS", "ONLINE_SOURCE_URLS",
    "ONLINE_SOURCE_NAMES", "NMDB_ONLINE_STATIONS", "GOES_ONLINE_SATELLITES",
    "DEFAULT_ONLINE_TIMEOUT", "DEFAULT_ONLINE_RETRIES", "DEFAULT_ONLINE_CACHE_DIR_NAME",
    "default_online_cache_dir", "online_source_url", "fetch_online_snapshot",
]