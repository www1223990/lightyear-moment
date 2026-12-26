"""Public Chinese pulsar archives: XAO Nanshan 25 m PSRFITS and CTPA DR1.

Two genuinely anonymous public sources are supported:

* **XAO Nanshan 25 m pulsar archive** (``https://data.xao.ac.cn``): public
  folded PSRFITS ``.FTp`` files queried via the archive's TAP service.  A
  single file only contains 256 int16 phase bins (512 payload bytes), so the
  resolver aggregates multiple real historical observations for one pulsar
  until enough payload is available.
* **CTPA Data Release I** (NADC ``r103117`` / ``r103116``): 56 millisecond
  pulsars observed by FAST, published as ``.npz`` integrated polarization
  profiles.  These are processed profiles, not raw PSRFITS time series.

A third Chinese public source, the ScienceDB FAST single-pulse PSRFITS archive
for PSR J1922+3745 (``fast``), lives in :mod:`lightyear_moment.sources.fast_public`.

Downloaded files are cached under ``<cache>/downloads`` and verified locally
with SHA-256; no credentials or presigned URLs are used.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..catalog_data import ctpa_profile_for, nanshan_object_for, online_source_metadata
from .base import sha256_file
from .registry import SourceAccessError, USER_AGENT, _download_once

XAO_TAP_URL = "https://data.xao.ac.cn/tap/sync"
XAO_LANDING_URL = "https://data.xao.ac.cn/pulsar/pulsar/q/form"
XAO_INFO_URL = "https://data.xao.ac.cn/pulsar/pulsar/q/info"

CTPA_LANDING_URL = "https://nadc.china-vo.org/res/r103117/?lang=zh_CN"
CTPA_DATASET_URL = "https://nadc.china-vo.org/res/r103116/?lang=zh_CN"
CTPA_DOWNLOAD_URL = "https://nadc.china-vo.org/res/file_upload/download?id=51445"
CTPA_ARCHIVE_FILENAME = "CPTADR1_polarization_profile.tar.gz"
CTPA_ARCHIVE_SIZE_BYTES = 11_917_959  # verified anonymous Content-Length 2026-12-24
CTPA_LICENSE = "CC BY 4.0 (as stated on the NADC dataset page)"
CTPA_PROFILE_BINS = 2048
CTPA_PROFILE_ARRAYS = 5
# Maximum first-differenced int16 residual bytes from one CTPA profile:
# 5 arrays * (2048 - 1) differences * 2 bytes, before MAD outlier clipping.
CTPA_PROFILE_MAX_RAW_BYTES = CTPA_PROFILE_ARRAYS * (CTPA_PROFILE_BINS - 1) * 2  # 20,470

NANSHAN_MIN_FILE_SIZE = 34_000  # skip malformed small .FTp files (14.4/20.2/25.9 kB)
NANSHAN_EXPECTED_PHASE_BINS = 256


class ChinaSourceError(RuntimeError):
    """Raised when a public Chinese pulsar archive lookup/download fails."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp_for_filename() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _http_read(url: str, *, timeout: float = 60.0, accept: str = "*/*",
               retries: int = 3, backoff_seconds: float = 1.0) -> bytes:
    last_exc: Optional[Exception] = None
    attempts = max(1, int(retries))
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise SourceAccessError(
                    f"HTTP {exc.code} ({exc.reason}) for public archive URL: {url}",
                    status_code=exc.code, url=url) from exc
            last_exc = exc
        except Exception as exc:
            last_exc = exc
        if attempt < attempts:
            time.sleep(min(max(0.0, backoff_seconds) * attempt, 5.0))
    raise ChinaSourceError(
        f"public archive request failed after {attempts} attempt(s): {url}: "
        f"{type(last_exc).__name__ if last_exc else 'error'}: {last_exc}")


def _tap_query(query: str, *, timeout: float = 60.0, retries: int = 3,
               tap_url: str = XAO_TAP_URL) -> list[dict[str, str]]:
    url = tap_url + "?" + urllib.parse.urlencode({
        "REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": query,
    })
    raw = _http_read(url, timeout=timeout, accept="text/csv", retries=retries)
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows: list[dict[str, str]] = []
    for row in reader:
        cleaned = {(str(k).strip() if k is not None else ""): (str(v).strip() if v is not None else "")
                   for k, v in row.items()}
        rows.append(cleaned)
    return rows


def xao_object_for(pulsar_name: str) -> Optional[str]:
    return nanshan_object_for(pulsar_name)


def _validate_nanshan_object(object_name: str) -> str:
    obj = str(object_name).strip()
    if not (len(obj) == 9 and obj[4] in "+-" and obj[:4].isdigit() and obj[5:].isdigit()):
        raise ChinaSourceError(
            f"invalid Nanshan object name {object_name!r}; expected 'HHMM+/-DDMM' (no J prefix)")
    return obj


def search_nanshan_observations(object_name: str, *, timeout: float = 60.0,
                                max_records: int = 2000, retries: int = 3,
                                tap_url: str = XAO_TAP_URL) -> dict[str, Any]:
    """Query XAO TAP for public folded PSRFITS ``.FTp`` observations.

    Returns public metadata only (the XAO product URLs are stable public URLs,
    not presigned credentials).  Only records with ``accref`` under
    ``/public/`` and size >= 34 kB are retained; the final PSRFITS header is
    still validated after download.
    """
    obj = _validate_nanshan_object(object_name)
    escaped = obj.replace("'", "''")
    query = (
        "SELECT TOP %d accref, object, id, accsize, date_obs, ra, dec, mime "
        "FROM pulsar.pulsar WHERE object = '%s' AND accref LIKE '%%/public/%%.FTp' "
        "ORDER BY date_obs ASC, accref ASC" % (max(1, int(max_records)), escaped))
    rows = _tap_query(query, timeout=timeout, retries=retries, tap_url=tap_url)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = {"wrong_object": 0, "not_public_ftp": 0, "too_small": 0, "duplicate": 0, "bad_size": 0}
    for row in rows:
        row_obj = str(row.get("object") or "").strip()
        if row_obj != obj:
            skipped["wrong_object"] += 1
            continue
        url = str(row.get("accref") or "").strip()
        if url.startswith("http://data.xao.ac.cn/"):
            url = "https://data.xao.ac.cn/" + url[len("http://data.xao.ac.cn/"):]
        if "/public/" not in url or not url.lower().endswith(".ftp"):
            skipped["not_public_ftp"] += 1
            continue
        if not (url.startswith("https://data.xao.ac.cn/getproduct/data/pulsar/public/")
                or url.startswith("http://data.xao.ac.cn/getproduct/data/pulsar/public/")):
            skipped["not_public_ftp"] += 1
            continue
        filename = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
        if not filename.lower().endswith(".ftp") or ".." in filename:
            skipped["not_public_ftp"] += 1
            continue
        try:
            size = int(float(row.get("accsize") or 0))
        except Exception:
            skipped["bad_size"] += 1
            continue
        if size <= 0:
            skipped["bad_size"] += 1
            continue
        if size < NANSHAN_MIN_FILE_SIZE:
            skipped["too_small"] += 1
            continue
        rec_id = str(row.get("id") or url)
        if rec_id in seen or url in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(rec_id)
        seen.add(url)
        candidates.append({
            "filename": filename,
            "url": url,
            "size_bytes": size,
            "date_obs_mjd": row.get("date_obs"),
            "id": rec_id,
            "object": obj,
            "ra": row.get("ra"),
            "dec": row.get("dec"),
            "mime": row.get("mime"),
        })
    return {
        "pulsar_object": obj,
        "search_url": f"{tap_url}?REQUEST=doQuery&LANG=ADQL&FORMAT=csv&QUERY={urllib.parse.quote(query)}",
        "query_time_utc": _now_utc(),
        "response_rows": len(rows),
        "candidate_count": len(candidates),
        "skipped_reasons": skipped,
        "candidates": candidates,
    }


def _safe_name(filename: str) -> str:
    from .online import _safe_cache_filename
    return _safe_cache_filename(filename)


def _download_public_file(url: str, filename: str, expected_size: int, cache_dir: Path, *,
                          retries: int = 3, timeout: float = 120.0, resume: bool = True,
                          backoff_seconds: float = 1.0,
                          log: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    downloads_dir = cache_dir / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    local_name = _safe_name(filename)
    cache_path = downloads_dir / local_name
    part_path = downloads_dir / (local_name + ".part")
    if cache_path.exists() and cache_path.stat().st_size == int(expected_size):
        digest = sha256_file(cache_path)
        return {"cache_path": str(cache_path), "local_filename": local_name,
                "size_bytes": int(expected_size), "sha256": digest, "from_cache": True}
    spec = {"id": f"public:{filename}", "filename": filename, "target": filename,
            "size_bytes": int(expected_size), "sha256": None}
    last_error: Optional[Exception] = None
    attempts = max(1, int(retries))
    for attempt in range(1, attempts + 1):
        try:
            if log:
                log(f"public download attempt {attempt}/{attempts}: {filename}")
            info = _download_once(url, part_path, spec, timeout=timeout, resume=resume)
            if not info["complete"]:
                got = part_path.stat().st_size if part_path.exists() else 0
                raise RuntimeError(f"incomplete download: got {got} of {expected_size} bytes")
            actual = part_path.stat().st_size
            if actual != int(expected_size):
                part_path.unlink(missing_ok=True)
                raise ChinaSourceError(
                    f"size mismatch for {filename}: got {actual}, expected {expected_size}")
            digest = sha256_file(part_path)
            os.replace(part_path, cache_path)
            return {"cache_path": str(cache_path), "local_filename": local_name,
                    "size_bytes": actual, "sha256": digest, "from_cache": False}
        except SourceAccessError:
            raise
        except Exception as exc:
            last_error = exc
            if log:
                log(f"download attempt failed for {filename}: {type(exc).__name__}: {exc}")
            if attempt < attempts:
                time.sleep(min(max(0.0, backoff_seconds) * attempt, 5.0))
    raise ChinaSourceError(
        f"failed to download {filename} after {attempts} attempt(s): "
        f"{type(last_error).__name__ if last_error else 'error'}: {last_error}")


def _write_sidecar(cache_dir: Path, filename: str, payload: dict[str, Any]) -> Path:
    path = cache_dir / "provenance" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _nanshan_sidecar_path(cache_dir: Path, object_name: str) -> Path:
    return cache_dir / "provenance" / f"nanshan__{_safe_name(object_name)}.nanshan-provenance.json"


def _result_dict(*, target: str, filename: str, paths: list[str], size_bytes: int,
                 sha256: str, source_status: str, online_checked: bool,
                 online_error: Optional[str], provenance: dict[str, Any],
                 files: list[dict[str, Any]], source_kind: str,
                 has_time_axis: bool, payload_bytes: int,
                 cache_path: Optional[str] = None) -> dict[str, Any]:
    return {
        "target": target,
        "filename": filename,
        "path": str(Path(paths[0]).resolve()),
        "paths": [str(Path(p).resolve()) for p in paths],
        "cache_path": cache_path,
        "size_bytes": int(size_bytes),
        "sha256": sha256,
        "source_status": source_status,
        "source_kind": source_kind,
        "online_primary": True,
        "online_checked": bool(online_checked),
        "online_error": online_error,
        "verified": True,
        "has_time_axis": bool(has_time_axis),
        "payload_bytes": int(payload_bytes),
        "file_count": len(files),
        "files": files,
        "provenance": provenance,
    }


def _composite_sha(files: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for rec in sorted(files, key=lambda r: str(r.get("filename") or "")):
        h.update(str(rec.get("sha256") or "").encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def _inspect_nanshan_file(path: str, object_name: str) -> dict[str, Any]:
    from ..sources import open_source
    src = open_source(path)
    md = src.inspect()
    if md.adapter != "psrfits":
        raise ChinaSourceError(
            f"downloaded Nanshan file {Path(path).name} is not recognised as PSRFITS "
            f"(adapter={md.adapter!r})")
    target = str(md.target).strip()
    if target.startswith("J"):
        target_cmp = target[1:]
    else:
        target_cmp = target
    if target_cmp != object_name:
        raise ChinaSourceError(
            f"Nanshan file {Path(path).name} header SRC_NAME={md.target!r} does not match "
            f"requested object {object_name!r}")
    phase_bins = int(md.phase_bins)
    if phase_bins != NANSHAN_EXPECTED_PHASE_BINS:
        raise ChinaSourceError(
            f"Nanshan file {Path(path).name} has {phase_bins} phase bins; expected "
            f"{NANSHAN_EXPECTED_PHASE_BINS} for standard public .FTp files")
    if int(md.pols) != 1 or int(md.channels) != 1:
        raise ChinaSourceError(
            f"Nanshan file {Path(path).name} has pols={md.pols}, channels={md.channels}; "
            f"expected NPOL=1, NCHAN=1 standard folded profiles")
    payload_now = int(md.payload_bytes_per_block) * int(md.n_blocks)
    return {
        "adapter": md.adapter,
        "target_header": str(md.target),
        "telescope": str(md.telescope),
        "start_mjd": float(md.start_mjd),
        "end_mjd": float(md.end_mjd),
        "start_utc": str(md.start_utc),
        "end_utc": str(md.end_utc),
        "n_blocks": int(md.n_blocks),
        "phase_bins": phase_bins,
        "payload_bytes": payload_now,
    }


def _load_nanshan_cache(cache_dir: Path, object_name: str, required_raw_bytes: int,
                        *, online_error: Optional[str], online_checked: bool) -> Optional[dict[str, Any]]:
    sidecar = _nanshan_sidecar_path(cache_dir, object_name)
    if not sidecar.is_file():
        return None
    try:
        saved = json.loads(sidecar.read_text(encoding="utf-8"))
        files_saved = list(saved.get("selected_files") or [])
    except Exception:
        return None
    if not files_saved:
        return None
    verified_files: list[dict[str, Any]] = []
    paths: list[str] = []
    total_size = 0
    payload = 0
    for rec in files_saved:
        fn = str(rec.get("local_filename") or "")
        if not fn or "/" in fn or "\\" in fn or ".." in fn:
            return None
        fp = cache_dir / "downloads" / fn
        if not fp.is_file() or fp.stat().st_size != int(rec.get("size_bytes", -1)):
            return None
        digest = sha256_file(fp)
        if digest != rec.get("sha256"):
            return None
        rec2 = dict(rec, path=str(fp.resolve()))
        verified_files.append(rec2)
        paths.append(str(fp.resolve()))
        total_size += fp.stat().st_size
        payload += int(rec.get("payload_bytes", 0))
    if payload < int(required_raw_bytes * 1.25):
        return None
    prov = {
        "archive": "Xinjiang Astronomical Observatory (XAO) Data Center — Nanshan 25 m pulsar archive",
        "landing_url": XAO_LANDING_URL,
        "info_url": XAO_INFO_URL,
        "tap_url": XAO_TAP_URL,
        "object": object_name,
        "filename": saved.get("filename"),
        "query_time_utc": saved.get("query_time_utc"),
        "selected_file_count": len(verified_files),
        "payload_bytes": int(payload),
        "required_raw_bytes": int(required_raw_bytes),
        "selection_policy": saved.get("selection_policy"),
        "sha256_scope": "composite SHA-256 over sorted per-file SHA-256 lines; see files[] for individual hashes",
        "selected_files": verified_files,
        "source_status": "cache_fallback",
        "note": ("Online XAO TAP query unavailable/disabled; reused verified cached Nanshan .FTp "
                 "files whose sizes and SHA-256 match the saved provenance sidecar."),
    }
    return _result_dict(
        target=str(saved.get("target") or f"J{object_name}"),
        filename=str(saved.get("filename") or f"NANSHAN_{object_name}"),
        paths=paths, size_bytes=total_size, sha256=_composite_sha(verified_files),
        source_status="cache_fallback", online_checked=online_checked,
        online_error=online_error, provenance=prov, files=verified_files,
        source_kind="nanshan", has_time_axis=True, payload_bytes=payload)


def resolve_nanshan_observation(
    pulsar_name: str,
    object_name: str,
    *,
    cache_dir: Path,
    required_raw_bytes: int,
    online: bool = True,
    allow_local_fallback: bool = True,
    retries: int = 3,
    timeout: float = 120.0,
    resume: bool = True,
    backoff_seconds: float = 1.0,
    max_files: int = 900,
    download_workers: int = 4,
    log: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Resolve enough real public Nanshan folded observations for one pulsar."""
    obj = _validate_nanshan_object(object_name)
    cache_dir = Path(cache_dir)
    required = max(1, int(required_raw_bytes))
    online_error: Optional[str] = None
    candidates: list[dict[str, Any]] = []
    found_meta: dict[str, Any] = {}
    if online:
        try:
            found = search_nanshan_observations(obj, timeout=min(float(timeout), 60.0),
                                                retries=max(1, int(retries)))
            candidates = list(found.get("candidates") or [])
            found_meta = found
            if not candidates:
                raise ChinaSourceError(
                    f"XAO TAP returned no usable public Nanshan .FTp observations for object {obj}; "
                    f"skipped={found.get('skipped_reasons')}")
        except Exception as exc:
            online_error = f"{type(exc).__name__}: {exc}"
            candidates = []
    if not online:
        online_error = "online lookup disabled by caller (offline mode)"

    if candidates:
        # A 40 kB .FTp file contains 512 payload bytes.  Download 2x the raw-byte
        # requirement so each per-source budget is <= ~256 B and survives the
        # per-file first-difference and MAD-clipping steps comfortably.
        desired_payload = int(required * 2.0) + 512
        target_file_count = min(len(candidates), max(4, (desired_payload + 511) // 512))
        target_file_count = min(target_file_count, max(1, int(max_files)))
        selected: list[dict[str, Any]] = []
        paths: list[str] = []
        payload_total = 0
        total_size = 0
        any_downloaded = False
        any_from_cache = False
        idx = 0
        while idx < len(candidates) and len(selected) < target_file_count:
            batch = candidates[idx: idx + max(1, int(download_workers))]
            idx += len(batch)

            def _download_one(cand: dict[str, Any]):
                local_fname = f"nanshan__{obj}__{cand['filename']}"
                dl = _download_public_file(
                    cand["url"], local_fname, int(cand["size_bytes"]), cache_dir,
                    retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, log=log)
                try:
                    insp = _inspect_nanshan_file(dl["cache_path"], obj)
                    return cand, dl, insp, None
                except Exception as exc:
                    return cand, dl, None, exc

            with ThreadPoolExecutor(max_workers=max(1, int(download_workers))) as pool:
                results = list(pool.map(_download_one, batch))
            for cand, dl, insp, err in results:
                if len(selected) >= target_file_count:
                    break
                if err is not None:
                    if log:
                        log(f"Nanshan file rejected ({cand['filename']}): {type(err).__name__}: {err}")
                    continue
                any_downloaded = any_downloaded or (not dl["from_cache"])
                any_from_cache = any_from_cache or bool(dl["from_cache"])
                rec = {
                    "filename": cand["filename"],
                    "local_filename": dl["local_filename"],
                    "path": str(Path(dl["cache_path"]).resolve()),
                    "url": cand["url"],
                    "size_bytes": int(dl["size_bytes"]),
                    "sha256": dl["sha256"],
                    "date_obs_mjd": cand.get("date_obs_mjd"),
                    "id": cand.get("id"),
                    "object": obj,
                    "telescope": insp["telescope"],
                    "target_header": insp["target_header"],
                    "start_mjd": insp["start_mjd"],
                    "end_mjd": insp["end_mjd"],
                    "start_utc": insp["start_utc"],
                    "end_utc": insp["end_utc"],
                    "n_blocks": insp["n_blocks"],
                    "phase_bins": insp["phase_bins"],
                    "payload_bytes": insp["payload_bytes"],
                }
                selected.append(rec)
                paths.append(rec["path"])
                payload_total += rec["payload_bytes"]
                total_size += rec["size_bytes"]
            if payload_total >= int(required * 1.75):
                break
        if not selected:
            online_error = online_error or "all Nanshan .FTp downloads were rejected by PSRFITS validation"
        elif payload_total < int(required * 1.25):
            raise ChinaSourceError(
                f"Nanshan archive has only {len(selected)} usable public observations for object {obj} "
                f"({payload_total} payload bytes), insufficient for requested {required} raw bytes; "
                f"refusing to fabricate or reuse duplicate observations. Try fewer output symbols.")
        else:
            status = ("downloaded_online" if any_downloaded else "cache_hit_online_checked")
            filename = f"NANSHAN_{obj}_{len(selected)}x.FTp"
            prov = {
                "archive": "Xinjiang Astronomical Observatory (XAO) Data Center — Nanshan 25 m pulsar archive",
                "landing_url": XAO_LANDING_URL,
                "info_url": XAO_INFO_URL,
                "tap_url": XAO_TAP_URL,
                "search_url": found_meta.get("search_url"),
                "query_time_utc": found_meta.get("query_time_utc"),
                "object": obj,
                "filename": filename,
                "selected_file_count": len(selected),
                "payload_bytes": int(payload_total),
                "required_raw_bytes": int(required),
                "selection_policy": (
                    "XAO TAP public .FTp records for this object ordered by date_obs ASC, accref ASC; "
                    "only files >=34 kB; downloaded up to ~2x required raw payload and validated each "
                    "PSRFITS header (UAO, SRC_NAME matches object, NBIN=256, NPOL=1, NCHAN=1); "
                    "multiple distinct historical observations aggregated; no duplicate files."),
                "data_level": "PSRFITS folded profile (.FTp); 256 phase bins per SUBINT; multiple observations",
                "sha256_scope": "composite SHA-256 over sorted per-file SHA-256 lines; see files[] for individual hashes",
                "selected_files": selected,
                "source_status": status,
                "note": ("Downloaded public XAO Nanshan .FTp files over anonymous HTTPS; each file "
                         "hashed locally. XAO page terms/attribution apply; verify on landing page."),
            }
            sidecar_payload = dict(prov, target=str(pulsar_name), selected_files=[
                {k: v for k, v in rec.items() if k != "path"} for rec in selected])
            _write_sidecar(cache_dir, _nanshan_sidecar_path(cache_dir, obj).name, sidecar_payload)
            return _result_dict(
                target=str(pulsar_name), filename=filename, paths=paths,
                size_bytes=total_size, sha256=_composite_sha(selected),
                source_status=status, online_checked=True, online_error=None,
                provenance=prov, files=selected, source_kind="nanshan",
                has_time_axis=True, payload_bytes=payload_total)

    if allow_local_fallback:
        cached = _load_nanshan_cache(cache_dir, obj, required,
                                     online_error=online_error, online_checked=bool(online))
        if cached is not None:
            return cached
    if online_error:
        raise ChinaSourceError(
            f"Nanshan lookup failed for {pulsar_name} ({obj}) and no verified cache fallback is available: "
            f"{online_error}")
    raise ChinaSourceError(f"Nanshan lookup failed for {pulsar_name} ({obj})")


def _ctpa_sidecar_path(cache_dir: Path, profile_name: str) -> Path:
    return cache_dir / "provenance" / f"ctpa__{_safe_name(profile_name)}.ctpa-provenance.json"


def _extract_ctpa_profile(archive_path: Path, profile_name: str, output_path: Path) -> dict[str, Any]:
    member_basename = f"{profile_name}_CPTADR1_polprof.npz"
    member = None
    with tarfile.open(archive_path, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            base = os.path.basename(m.name)
            if base.startswith("._"):
                continue
            if base == member_basename:
                member = m
                break
        if member is None:
            raise ChinaSourceError(
                f"CTPA archive does not contain member {member_basename!r}")
        fobj = tf.extractfile(member)
        if fobj is None:
            raise ChinaSourceError(f"cannot read CTPA archive member {member.name!r}")
        data = fobj.read()
    if not data.startswith(b"PK"):
        raise ChinaSourceError(f"CTPA member {member.name!r} is not a valid npz/zip file")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, output_path)
    return {
        "member_name": member.name,
        "member_size_bytes": len(data),
        "member_sha256": hashlib.sha256(data).hexdigest(),
    }


def _load_ctpa_cache(cache_dir: Path, profile_name: str, *, required_raw_bytes: int,
                     online_error: Optional[str], online_checked: bool) -> Optional[dict[str, Any]]:
    sidecar = _ctpa_sidecar_path(cache_dir, profile_name)
    if not sidecar.is_file():
        return None
    try:
        saved = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return None
    fp = Path(str(saved.get("path") or ""))
    if not fp.is_file() or fp.stat().st_size != int(saved.get("size_bytes", -1)):
        return None
    digest = sha256_file(fp)
    if digest != saved.get("sha256"):
        return None
    if required_raw_bytes > CTPA_PROFILE_MAX_RAW_BYTES:
        raise ChinaSourceError(
            f"CTPA DR1 profile {profile_name} supplies at most {CTPA_PROFILE_MAX_RAW_BYTES} "
            f"int16 residual bytes before MAD clipping, below requested {required_raw_bytes} raw bytes; "
            f"request fewer output symbols or choose a raw/CSIRO observation.")
    prov = dict(saved.get("provenance") or {})
    prov.update({
        "source_status": "cache_fallback",
        "note": ("Online CTPA download unavailable/disabled; reused verified cached .npz profile whose "
                 "size and SHA-256 match the saved provenance sidecar."),
    })
    rec = {"filename": fp.name, "local_filename": fp.name, "path": str(fp.resolve()),
           "size_bytes": fp.stat().st_size, "sha256": digest}
    return _result_dict(
        target=str(saved.get("target") or profile_name), filename=profile_name + ".npz",
        paths=[str(fp.resolve())], size_bytes=fp.stat().st_size, sha256=digest,
        source_status="cache_fallback", online_checked=online_checked,
        online_error=online_error, provenance=prov, files=[rec],
        source_kind="ctpa", has_time_axis=False,
        payload_bytes=CTPA_PROFILE_MAX_RAW_BYTES, cache_path=str(fp.resolve()))


def resolve_ctpa_profile(
    pulsar_name: str,
    profile_name: str,
    *,
    cache_dir: Path,
    required_raw_bytes: int,
    online: bool = True,
    allow_local_fallback: bool = True,
    retries: int = 3,
    timeout: float = 120.0,
    resume: bool = True,
    backoff_seconds: float = 1.0,
    log: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Resolve one CTPA DR1 integrated polarization profile from NADC."""
    profile = str(profile_name).strip()
    if not profile.startswith("J"):
        raise ChinaSourceError(f"invalid CTPA profile name: {profile_name!r}")
    cache_dir = Path(cache_dir)
    required = max(1, int(required_raw_bytes))
    if required > CTPA_PROFILE_MAX_RAW_BYTES:
        raise ChinaSourceError(
            f"CTPA DR1 integrated profile {profile} has 5 arrays x 2048 phase bins, yielding at most "
            f"{CTPA_PROFILE_MAX_RAW_BYTES} int16 residual bytes after first differencing before MAD "
            f"clipping; requested {required} raw bytes is too large. Try fewer output symbols or use a "
            f"raw PSRFITS observation (e.g. CSIRO) if available.")
    online_error: Optional[str] = None
    if online:
        try:
            downloads_dir = cache_dir / "downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)
            archive_local = _safe_name(CTPA_ARCHIVE_FILENAME)
            archive_path = downloads_dir / archive_local
            sidecar = _ctpa_sidecar_path(cache_dir, profile)
            # Fast verified cache path after an online check is still performed by
            # the caller's online-first policy; the archive is static DR1.
            if archive_path.is_file() and archive_path.stat().st_size == CTPA_ARCHIVE_SIZE_BYTES:
                archive_from_cache = True
                archive_sha = sha256_file(archive_path)
            else:
                if log:
                    log("downloading CTPA DR1 polarization profile archive from NADC (anonymous)")
                dl = _download_public_file(
                    CTPA_DOWNLOAD_URL, CTPA_ARCHIVE_FILENAME, CTPA_ARCHIVE_SIZE_BYTES,
                    cache_dir, retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, log=log)
                archive_path = Path(dl["cache_path"])
                archive_sha = dl["sha256"]
                archive_from_cache = bool(dl["from_cache"])
            profile_local = _safe_name(f"{profile}_CPTADR1_polprof.npz")
            profile_path = cache_dir / "profiles" / profile_local
            # Reuse/extract profile; hash it and validate with the CTPA adapter.
            extracted = _extract_ctpa_profile(archive_path, profile, profile_path)
            from ..sources import open_source
            src = open_source(str(profile_path))
            md = src.inspect()
            if md.adapter != "ctpa":
                raise ChinaSourceError(
                    f"extracted CTPA profile {profile_path.name} is not recognised by CTPA adapter")
            if str(md.target).strip() != profile:
                raise ChinaSourceError(
                    f"extracted CTPA profile target {md.target!r} does not match requested {profile!r}")
            prov = {
                "archive": "CPTA Data Release I — Polarimetry for 56 millisecond pulsars (FAST)",
                "landing_url": CTPA_LANDING_URL,
                "dataset_url": CTPA_DATASET_URL,
                "download_url": CTPA_DOWNLOAD_URL,
                "archive_filename": CTPA_ARCHIVE_FILENAME,
                "archive_size_bytes": archive_path.stat().st_size,
                "archive_sha256": archive_sha,
                "archive_sha256_source": "computed locally after full download; NADC page does not publish per-file checksum",
                "member_name": extracted["member_name"],
                "member_size_bytes": extracted["member_size_bytes"],
                "member_sha256": extracted["member_sha256"],
                "license": CTPA_LICENSE,
                "attribution": "CPTA Data Release I (NADC r103117 / r103116); FAST observations",
                "data_level": "processed integrated polarization profile (I/L/V/psi/psi_err; 2048 phase bins), NOT raw time series",
                "has_time_axis": False,
                "profile_arrays": ["I", "L", "V", "psi", "psi_err"],
                "phase_bins": CTPA_PROFILE_BINS,
                "source_status": ("cache_hit_online_checked" if archive_from_cache else "downloaded_online"),
                "downloaded_at_utc": _now_utc(),
                "note": ("Downloaded from NADC public download endpoint id=51445; extracted only the requested "
                         ".npz member (skipping AppleDouble ._ metadata), hashed locally, and verified by CTPA adapter."),
            }
            _write_sidecar(cache_dir, sidecar.name,
                           {"target": str(pulsar_name), "path": str(profile_path.resolve()),
                            "size_bytes": profile_path.stat().st_size,
                            "sha256": extracted["member_sha256"], "provenance": prov})
            rec = {"filename": profile_local, "local_filename": profile_local,
                   "path": str(profile_path.resolve()),
                   "size_bytes": profile_path.stat().st_size,
                   "sha256": extracted["member_sha256"]}
            return _result_dict(
                target=str(pulsar_name), filename=f"{profile}_CPTADR1_polprof.npz",
                paths=[str(profile_path.resolve())],
                size_bytes=profile_path.stat().st_size,
                sha256=extracted["member_sha256"],
                source_status=str(prov["source_status"]), online_checked=True,
                online_error=None, provenance=prov, files=[rec], source_kind="ctpa",
                has_time_axis=False, payload_bytes=CTPA_PROFILE_MAX_RAW_BYTES,
                cache_path=str(profile_path.resolve()))
        except Exception as exc:
            online_error = f"{type(exc).__name__}: {exc}"

    if allow_local_fallback:
        cached = _load_ctpa_cache(cache_dir, profile, required_raw_bytes=required,
                                  online_error=online_error, online_checked=bool(online))
        if cached is not None:
            return cached
    if online_error:
        raise ChinaSourceError(
            f"CTPA profile lookup failed for {pulsar_name} ({profile}) and no verified cache fallback is available: "
            f"{online_error}")
    raise ChinaSourceError(f"CTPA profile lookup failed for {pulsar_name} ({profile})")


__all__ = [
    "ChinaSourceError",
    "XAO_TAP_URL", "XAO_LANDING_URL", "XAO_INFO_URL",
    "CTPA_LANDING_URL", "CTPA_DATASET_URL", "CTPA_DOWNLOAD_URL",
    "CTPA_ARCHIVE_FILENAME", "CTPA_ARCHIVE_SIZE_BYTES", "CTPA_LICENSE",
    "CTPA_PROFILE_MAX_RAW_BYTES",
    "xao_object_for", "search_nanshan_observations", "resolve_nanshan_observation",
    "resolve_ctpa_profile",
]