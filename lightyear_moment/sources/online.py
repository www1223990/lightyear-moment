"""Online-first observation lookup for lightyear-moment.

The main project treats CSIRO Data Access Portal (DAP) as the primary way to
find real pulsar observations.  Local repository copies and the download cache
are auxiliary fallbacks used only when the network query fails or the caller
explicitly runs offline.

Honesty rules:
* Search results are used as returned by CSIRO DAP; no collection,
  dataObjectId, projectId or observation metadata is invented.
* CSIRO's search response does not provide an expected checksum for arbitrary
  files, so for dynamically discovered files the SHA-256 is computed locally
  after a full download and recorded as "computed after download", never
  misrepresented as a CSIRO-published checksum.
* Presigned download URLs are short-lived credentials-like links and are never
  written to provenance JSON, reports, logs or UI task records.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .. import __version__
from ..catalog_data import (
    ctpa_profile_for, fast_dataset_for, nanshan_object_for, preferred_online_sources,
)
from .registry import (
    CSIRO_SEARCH_BASE,
    SOURCE_CATALOG,
    USER_AGENT,
    SourceAccessError,
    SourceChecksumError,
    SourceRegistryError,
    _download_once,
    default_cache_dir,
    sha256_file,
    verify_source_file,
)


class OnlineSourceError(SourceRegistryError):
    """Raised when an online observation lookup/download cannot be completed."""


def csiro_search_url(pulsar_name: str, *, page: int = 1, page_size: int = 25) -> str:
    q = urllib.parse.urlencode({"pulsarName": pulsar_name, "p": int(page), "r": int(page_size)})
    return f"{CSIRO_SEARCH_BASE}?{q}"


def _with_page_params(url: str, *, page: int, page_size: int) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    query["p"] = [str(int(page))]
    query["r"] = [str(int(page_size))]
    return urllib.parse.urlunsplit(
        parts._replace(query=urllib.parse.urlencode(query, doseq=True)))


_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _safe_cache_filename(filename: str) -> str:
    """Return a deterministic local filename that is safe on Windows and POSIX.

    The original CSIRO filename remains in provenance; only the on-disk cache
    name is normalised.  Characters that are illegal on Windows (notably ':')
    are replaced and a short hash of the original name is appended to avoid
    collisions.
    """
    raw = str(filename)
    if not raw or raw in (".", "..") or "/" in raw or "\\" in raw or ".." in raw:
        raise OnlineSourceError(f"unsafe filename returned by CSIRO search: {raw!r}")
    cleaned = "".join(
        "_" if (ord(ch) < 32 or ch in '<>:"|?*') else ch for ch in raw
    ).rstrip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise OnlineSourceError(f"unsafe filename returned by CSIRO search: {raw!r}")
    if cleaned.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = "_" + cleaned
    if cleaned != raw:
        stem, dot, ext = cleaned.rpartition(".")
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        if dot and stem:
            cleaned = f"{stem[:100]}__{digest}.{ext}"
        else:
            cleaned = f"{cleaned[:100]}__{digest}"
    if len(cleaned) > 180:
        stem, dot, ext = cleaned.rpartition(".")
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        if dot and stem:
            cleaned = f"{stem[:150]}__{digest}.{ext}"
        else:
            cleaned = f"{cleaned[:150]}__{digest}"
    return cleaned


def _known_spec_for_pulsar(pulsar_name: str) -> Optional[dict[str, Any]]:
    key = str(pulsar_name).strip()
    low = key.lower()
    for spec in SOURCE_CATALOG.values():
        if key in (spec["id"], spec["filename"], spec["target"]) or low == str(spec["target"]).lower():
            return dict(spec)
    return None


def _candidate_from_record(f: dict[str, Any], *, source_query: str) -> Optional[dict[str, Any]]:
    if not isinstance(f, dict):
        return None
    filename = str(f.get("filename") or "").strip()
    if not filename.lower().endswith((".rf", ".fits", ".fit")):
        return None
    obs_type = str(f.get("obsType") or "").strip().lower()
    obs_mode = str(f.get("obsMode") or "").strip().upper()
    if obs_type and obs_type != "raw":
        return None
    if obs_mode and obs_mode != "PSR":
        return None
    try:
        size = int(float(f.get("fileSize")))
    except Exception:
        return None
    if size <= 0:
        return None
    link = f.get("presignedLink")
    href = link.get("href") if isinstance(link, dict) else None
    if not href:
        return None
    collection = f.get("collection")
    return {
        "filename": filename,
        "size_bytes": size,
        "collection": collection,
        "dataObjectId": f.get("dataObjectId"),
        "projectId": f.get("projectId"),
        "obsDate": f.get("obsDate"),
        "obsType": f.get("obsType"),
        "obsMode": f.get("obsMode"),
        "source_query": source_query,
        # In-memory only; never persist or log this URL.
        "_presigned_url": str(href),
    }


def search_csiro_observations(
    pulsar_name: str,
    *,
    max_size_bytes: Optional[int] = None,
    page_size: int = 25,
    max_pages: int = 5,
    page_delay_seconds: float = 0.2,
    timeout: float = 30.0,
    search_url: Optional[str] = None,
) -> dict[str, Any]:
    """Query CSIRO DAP for real raw PSRFITS observations of ``pulsar_name``.

    CSIRO caps ``resultsPerPage`` at 25 even when a larger ``r`` value is
    requested.  By default this scans the first five pages (up to 125 records),
    deduplicates records across pages, and then sorts all usable candidates by
    size globally.  That finds practical small files that are not on page one
    while still bounding request count for pulses with tens of thousands of
    search hits.

    Returns safe metadata only (no presigned URLs) plus a private mapping used
    internally during download.  The public candidate list is suitable for
    provenance/reporting.
    """
    base_url = search_url or csiro_search_url(pulsar_name, page=1, page_size=page_size)
    page_limit = max(1, int(max_pages))
    requested_page_size = max(1, int(page_size))
    fetch_page_size = requested_page_size
    all_files: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    pages_scanned = 0
    total_results = 0
    total_pages: Optional[int] = None
    results_per_page = requested_page_size
    pagination_warning: Optional[str] = None
    page = 1
    while page <= page_limit:
        url = base_url if page == 1 else _with_page_params(
            base_url, page=page, page_size=fetch_page_size)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if page == 1:
                raise SourceAccessError(
                    f"CSIRO DAP query failed with HTTP {exc.code} ({exc.reason}) for pulsar {pulsar_name}. "
                    f"Search URL: {url}. No credentials are stored by lightyear-moment; try again later, "
                    f"or run offline with a verified local/cache copy if available.",
                    status_code=exc.code, url=url) from exc
            pagination_warning = f"stopped at page {page}: HTTP {exc.code} ({exc.reason})"
            break
        except Exception as exc:
            if page == 1:
                raise OnlineSourceError(
                    f"CSIRO DAP query failed for pulsar {pulsar_name}: {type(exc).__name__}: {exc}. "
                    f"Search URL: {url}") from exc
            pagination_warning = f"stopped at page {page}: {type(exc).__name__}"
            break
        if not isinstance(data, dict) or not isinstance(data.get("files"), list):
            if page == 1:
                raise OnlineSourceError(
                    f"unexpected CSIRO DAP response for pulsar {pulsar_name}: missing files list")
            pagination_warning = f"stopped at page {page}: unexpected response shape"
            break
        pages_scanned += 1
        files = data["files"]
        if page == 1:
            try:
                total_results = int(data.get("totalResults") or 0)
            except (TypeError, ValueError):
                total_results = 0
            try:
                results_per_page = int(data.get("resultsPerPage") or requested_page_size)
            except (TypeError, ValueError):
                results_per_page = requested_page_size
            if results_per_page <= 0:
                results_per_page = requested_page_size
            fetch_page_size = results_per_page
            if total_results > 0:
                total_pages = (total_results + results_per_page - 1) // results_per_page
            else:
                total_pages = 1
        for f in files:
            if not isinstance(f, dict):
                continue
            key = (
                str(f.get("collection") or ""),
                str(f.get("dataObjectId") or ""),
                str(f.get("filename") or ""),
                str(f.get("fileSize") or ""),
                str(f.get("obsDate") or ""),
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)
            all_files.append(f)
        if page_limit and page >= page_limit:
            break
        if total_pages is not None and page >= total_pages:
            break
        if len(files) == 0 or len(files) < results_per_page:
            break
        if not data.get("next") and total_pages is None:
            break
        if page_delay_seconds and page_delay_seconds > 0:
            time.sleep(float(page_delay_seconds))
        page += 1
    candidates: list[dict[str, Any]] = []
    download_urls: dict[str, str] = {}
    skipped_reasons: dict[str, int] = {"not_raw_psrfits": 0, "no_presigned_link": 0, "too_large": 0}
    for f in all_files:
        if not isinstance(f, dict):
            continue
        fn = str(f.get("filename") or "")
        if not fn.lower().endswith((".rf", ".fits", ".fit")):
            skipped_reasons["not_raw_psrfits"] += 1
            continue
        if str(f.get("obsType") or "").strip().lower() not in ("", "raw"):
            skipped_reasons["not_raw_psrfits"] += 1
            continue
        if str(f.get("obsMode") or "").strip().upper() not in ("", "PSR"):
            skipped_reasons["not_raw_psrfits"] += 1
            continue
        c = _candidate_from_record(f, source_query=pulsar_name)
        if c is None:
            link = f.get("presignedLink")
            href = link.get("href") if isinstance(link, dict) else None
            skipped_reasons["no_presigned_link" if not href else "not_raw_psrfits"] += 1
            continue
        if max_size_bytes is not None and c["size_bytes"] > int(max_size_bytes):
            skipped_reasons["too_large"] += 1
            continue
        # Prefer smaller files first so a simple UI action stays practical.
        download_urls[c["filename"]] = c.pop("_presigned_url")
        candidates.append(c)
    candidates.sort(key=lambda c: (int(c["size_bytes"]), c["filename"]))
    result: dict[str, Any] = {
        "pulsar": pulsar_name,
        "search_url": base_url,
        "query_time_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_results": total_results,
        "pages_scanned": pages_scanned,
        "results_per_page": results_per_page,
        "response_file_count": len(all_files),
        "skipped_reasons": skipped_reasons,
        "candidates": candidates,
        "_download_urls": download_urls,
    }
    if pagination_warning:
        result["pagination_warning"] = pagination_warning
    return result


def _safe_public_search_result(found: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in found.items() if not k.startswith("_")}


def _download_dynamic(spec: dict[str, Any], url: str, cache_dir: Path, *, retries: int = 3,
                      timeout: float = 120.0, resume: bool = True, backoff_seconds: float = 1.0,
                      log: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    downloads_dir = cache_dir / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    filename = spec["filename"]
    local_filename = _safe_cache_filename(filename)
    cache_path = downloads_dir / local_filename
    part_path = downloads_dir / (local_filename + ".part")
    attempts = max(1, int(retries))
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            if log:
                log(f"[{spec['target']}] online download attempt {attempt}/{attempts}: {filename}")
            info = _download_once(url, part_path, spec, timeout=timeout, resume=resume)
            if not info["complete"]:
                got = part_path.stat().st_size if part_path.exists() else 0
                raise RuntimeError(f"incomplete download: got {got} of {spec['size_bytes']} bytes")
            actual_size = part_path.stat().st_size
            if actual_size != int(spec["size_bytes"]):
                part_path.unlink(missing_ok=True)
                raise SourceChecksumError(
                    f"size mismatch for {filename}: got {actual_size}, expected {spec['size_bytes']}")
            digest = sha256_file(part_path)
            expected = spec.get("sha256")
            if expected and digest != expected:
                part_path.unlink(missing_ok=True)
                raise SourceChecksumError(
                    f"SHA-256 mismatch for {filename}: got {digest}, expected {expected}")
            os.replace(part_path, cache_path)
            return {
                "cache_path": str(cache_path),
                "size_bytes": actual_size,
                "sha256": digest,
                "attempts": attempt,
                "download": info,
            }
        except SourceAccessError:
            raise
        except Exception as exc:
            last_error = exc
            if log:
                log(f"[{spec['target']}] attempt {attempt} failed: {type(exc).__name__}: {exc}")
            if attempt < attempts:
                time.sleep(min(max(0.0, backoff_seconds) * attempt, 5.0))
    raise OnlineSourceError(
        f"failed to download/verify {filename} after {attempts} attempt(s): "
        f"{type(last_error).__name__ if last_error else 'error'}: {last_error}")


def _write_provenance_sidecar(cache_dir: Path, filename: str, payload: dict[str, Any]) -> Path:
    sidecar = cache_dir / "provenance" / (filename + ".online-provenance.json")
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    tmp = sidecar.with_suffix(sidecar.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, sidecar)
    return sidecar


def _result(*, target: str, filename: str, path: str, size_bytes: int, sha256: str,
            source_status: str, online_checked: bool, online_error: Optional[str],
            provenance: dict[str, Any], cache_path: Optional[str] = None) -> dict[str, Any]:
    return {
        "target": target,
        "filename": filename,
        "path": str(Path(path).resolve()),
        "cache_path": cache_path,
        "size_bytes": int(size_bytes),
        "sha256": sha256,
        "source_status": source_status,
        "online_primary": True,
        "online_checked": bool(online_checked),
        "online_error": online_error,
        "verified": True,
        "provenance": provenance,
    }


def _try_local_fallback(spec: dict[str, Any], cache_dir: Path, *,
                        online_error: Optional[str], online_checked: bool) -> Optional[dict[str, Any]]:
    fallback_note = (
        "Online CSIRO query was unavailable; used verified local repository copy as auxiliary fallback."
        if online_checked else
        "Online lookup disabled by caller (offline mode); used verified local repository copy as auxiliary fallback.")
    # 1) Verified repository copy (auxiliary offline fallback).
    relpath = spec.get("relpath")
    if relpath:
        local_path = Path(relpath)
        if not local_path.is_absolute():
            from ..config import PROJECT_ROOT
            local_path = PROJECT_ROOT / relpath
        ok, detail = verify_source_file(local_path, spec)
        if ok:
            prov = {
                "archive": "CSIRO Data Access Portal",
                "collection": (spec.get("csiro_dap_lookup") or {}).get("collection"),
                "dataObjectId": (spec.get("csiro_dap_lookup") or {}).get("dataObjectId"),
                "landing_url": spec.get("landing_url"),
                "search_url": spec.get("search_url"),
                "lookup": spec.get("csiro_dap_lookup"),
                "attribution": spec.get("attribution"),
                "source_status": "local_repository_fallback",
                "sha256_verification": "matches sealed repository size/SHA-256",
                "note": fallback_note,
            }
            return _result(
                target=spec["target"], filename=spec["filename"], path=detail["path"],
                size_bytes=detail["size_bytes"], sha256=detail["sha256"],
                source_status="local_repository_fallback", online_checked=online_checked,
                online_error=online_error, provenance=prov,
                cache_path=str(cache_dir / "downloads" / _safe_cache_filename(spec["filename"])),
            )
    # 2) Verified cached copy (if spec has known checksum).
    cache_path = cache_dir / "downloads" / _safe_cache_filename(spec["filename"])
    ok, detail = verify_source_file(cache_path, spec)
    if ok:
        prov = {
            "archive": "CSIRO Data Access Portal",
            "collection": (spec.get("csiro_dap_lookup") or {}).get("collection"),
            "dataObjectId": (spec.get("csiro_dap_lookup") or {}).get("dataObjectId"),
            "landing_url": spec.get("landing_url"),
            "search_url": spec.get("search_url"),
            "lookup": spec.get("csiro_dap_lookup"),
            "attribution": spec.get("attribution"),
            "source_status": "cache_fallback",
            "sha256_verification": "matches registered size/SHA-256",
            "note": ("Online CSIRO query was unavailable; used verified cache as auxiliary fallback."
                     if online_checked else
                     "Online lookup disabled by caller (offline mode); used verified cache as auxiliary fallback."),
        }
        return _result(
            target=spec["target"], filename=spec["filename"], path=detail["path"],
            size_bytes=detail["size_bytes"], sha256=detail["sha256"],
            source_status="cache_fallback", online_checked=online_checked,
            online_error=online_error, provenance=prov, cache_path=detail["path"],
        )
    return None


def _resolve_known_online(spec: dict[str, Any], cache_dir: Path, *, search_url: Optional[str],
                          direct_url: Optional[str], retries: int, timeout: float,
                          resume: bool, backoff_seconds: float,
                          log: Optional[Callable[[str], None]]) -> dict[str, Any]:
    # Online lookup is primary: query CSIRO DAP for the exact known record.
    url = direct_url
    resolved_meta: Optional[dict[str, Any]] = None
    if url is None:
        from .registry import resolve_csiro_download_url
        resolved_meta = resolve_csiro_download_url(spec, search_url=search_url, timeout=min(timeout, 30.0))
        url = resolved_meta["url"]
    cache_path = cache_dir / "downloads" / _safe_cache_filename(spec["filename"])
    ok_cache, detail_cache = verify_source_file(cache_path, spec)
    prov_base = {
        "archive": "CSIRO Data Access Portal",
        "collection": (spec.get("csiro_dap_lookup") or {}).get("collection")
                      or (resolved_meta or {}).get("collection"),
        "dataObjectId": (spec.get("csiro_dap_lookup") or {}).get("dataObjectId")
                        or (resolved_meta or {}).get("dataObjectId"),
        "landing_url": spec.get("landing_url"),
        "search_url": spec.get("search_url"),
        "lookup": spec.get("csiro_dap_lookup"),
        "attribution": spec.get("attribution"),
        "known_registered_source": True,
        "sha256_verification": "matches registered expected size/SHA-256",
        "sha256_expected": spec["sha256"],
    }
    if ok_cache:
        prov = dict(prov_base, source_status="cache_hit_online_checked",
                    note="CSIRO DAP lookup succeeded; verified cache copy reused (auxiliary cache).")
        return _result(
            target=spec["target"], filename=spec["filename"], path=detail_cache["path"],
            size_bytes=detail_cache["size_bytes"], sha256=detail_cache["sha256"],
            source_status="cache_hit_online_checked", online_checked=True, online_error=None,
            provenance=prov, cache_path=detail_cache["path"],
        )
    dl = _download_dynamic(spec, url, cache_dir, retries=retries, timeout=timeout,
                           resume=resume, backoff_seconds=backoff_seconds, log=log)
    prov = dict(prov_base, source_status="downloaded_online",
                downloaded_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                resolved=(resolved_meta and {k: v for k, v in resolved_meta.items() if k != "url"}),
                note="Downloaded from CSIRO DAP presigned link and verified against registered size/SHA-256.")
    return _result(
        target=spec["target"], filename=spec["filename"], path=dl["cache_path"],
        size_bytes=dl["size_bytes"], sha256=dl["sha256"],
        source_status="downloaded_online", online_checked=True, online_error=None,
        provenance=prov, cache_path=dl["cache_path"],
    )


def _resolve_online_csiro_attempt(
    pulsar_name: str,
    *,
    cache_dir: Optional[os.PathLike[str] | str] = None,
    online: bool = True,
    allow_local_fallback: bool = True,
    max_size_bytes: int = 300_000_000,
    retries: int = 3,
    timeout: float = 120.0,
    resume: bool = True,
    backoff_seconds: float = 1.0,
    search_url: Optional[str] = None,
    direct_url: Optional[str] = None,
    log: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Resolve a real observation for ``pulsar_name`` with online as primary.

    For the two registered historical sources the exact registered filename,
    size and SHA-256 are used.  For other catalog pulsars CSIRO DAP is queried
    by ``pulsarName`` and the smallest raw PSRFITS file with a presigned link
    within ``max_size_bytes`` is downloaded and hashed locally.
    """
    name = str(pulsar_name).strip()
    if not name:
        raise OnlineSourceError("pulsar name must not be empty")
    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir else default_cache_dir()
    known = _known_spec_for_pulsar(name)

    online_error: Optional[str] = None
    if online:
        try:
            if known is not None:
                return _resolve_known_online(
                    known, cache_root, search_url=search_url, direct_url=direct_url,
                    retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, log=log)
            found = search_csiro_observations(
                name, max_size_bytes=max_size_bytes, timeout=min(timeout, 30.0), search_url=search_url)
            cands = found["candidates"]
            if not cands:
                raise OnlineSourceError(
                    f"CSIRO DAP returned no usable raw PSRFITS observation for {name} "
                    f"within max_size_bytes={max_size_bytes}. Search URL: {found['search_url']}. "
                    f"Skipped: {found['skipped_reasons']}. Try increasing the size limit or choose another pulsar.")
            chosen = cands[0]
            downloads_dir = cache_root / "downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)
            local_filename = _safe_cache_filename(chosen["filename"])
            cache_path = downloads_dir / local_filename
            sidecar_path = cache_root / "provenance" / (local_filename + ".online-provenance.json")
            # Reuse a cached dynamic file only if its recorded provenance matches this exact record.
            if cache_path.exists() and sidecar_path.exists():
                try:
                    prev = json.loads(sidecar_path.read_text(encoding="utf-8"))
                    if (prev.get("filename") == chosen["filename"]
                            and int(prev.get("size_bytes", -1)) == int(chosen["size_bytes"])
                            and prev.get("collection") == chosen["collection"]
                            and prev.get("dataObjectId") == chosen["dataObjectId"]):
                        digest = sha256_file(cache_path)
                        if digest == prev.get("sha256"):
                            prov = {
                                "archive": "CSIRO Data Access Portal",
                                "collection": chosen["collection"],
                                "dataObjectId": chosen["dataObjectId"],
                                "projectId": chosen["projectId"],
                                "obsDate": chosen["obsDate"],
                                "obsType": chosen["obsType"],
                                "obsMode": chosen["obsMode"],
                                "filename": chosen["filename"],
                                "local_filename": local_filename,
                                "size_bytes": chosen["size_bytes"],
                                "sha256": digest,
                                "sha256_source": "computed locally after full download; CSIRO search response does not include a checksum",
                                "search_url": found["search_url"],
                                "landing_url": (f"https://data.csiro.au/collection/{chosen['collection']}"
                                                if chosen.get("collection") else None),
                                "query_time_utc": found.get("query_time_utc"),
                                "candidate_selection": "smallest raw PSRFITS candidate with presigned download link within size limit",
                                "skipped_reasons": found.get("skipped_reasons"),
                                "source_status": "cache_hit_online_checked",
                                "note": "CSIRO DAP lookup succeeded; cached online-downloaded copy matches recorded size/SHA-256.",
                            }
                            return _result(
                                target=name, filename=chosen["filename"], path=detail_path(cache_path),
                                size_bytes=chosen["size_bytes"], sha256=digest,
                                source_status="cache_hit_online_checked", online_checked=True,
                                online_error=None, provenance=prov, cache_path=str(cache_path))
                except Exception:
                    pass
            spec = {
                "id": f"online:{name}", "filename": chosen["filename"], "target": name,
                "size_bytes": chosen["size_bytes"], "sha256": None,
            }
            url = direct_url or found["_download_urls"].get(chosen["filename"])
            if not url:
                raise OnlineSourceError(f"CSIRO DAP candidate {chosen['filename']} had no presigned download link")
            dl = _download_dynamic(spec, url, cache_root, retries=retries, timeout=timeout,
                                   resume=resume, backoff_seconds=backoff_seconds, log=log)
            prov = {
                "archive": "CSIRO Data Access Portal",
                "collection": chosen["collection"],
                "dataObjectId": chosen["dataObjectId"],
                "projectId": chosen["projectId"],
                "obsDate": chosen["obsDate"],
                "obsType": chosen["obsType"],
                "obsMode": chosen["obsMode"],
                "filename": chosen["filename"],
                "local_filename": local_filename,
                "size_bytes": dl["size_bytes"],
                "sha256": dl["sha256"],
                "sha256_source": "computed locally after full download; CSIRO search response does not include a checksum",
                "search_url": found["search_url"],
                "landing_url": (f"https://data.csiro.au/collection/{chosen['collection']}"
                                if chosen.get("collection") else None),
                "query_time_utc": found.get("query_time_utc"),
                "downloaded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "candidate_selection": "smallest raw PSRFITS candidate with presigned download link within size limit",
                "skipped_reasons": found.get("skipped_reasons"),
                "source_status": "downloaded_online",
                "note": "Downloaded from CSIRO DAP and hashed locally; no checksum was claimed from CSIRO.",
            }
            _write_provenance_sidecar(cache_root, local_filename, prov)
            return _result(
                target=name, filename=chosen["filename"], path=dl["cache_path"],
                size_bytes=dl["size_bytes"], sha256=dl["sha256"],
                source_status="downloaded_online", online_checked=True, online_error=None,
                provenance=prov, cache_path=dl["cache_path"])
        except SourceAccessError as exc:
            online_error = str(exc)
        except Exception as exc:
            online_error = f"{type(exc).__name__}: {exc}"

    # Online failed or was disabled: auxiliary local/cache fallback.
    if known is not None and allow_local_fallback:
        fb = _try_local_fallback(known, cache_root, online_error=online_error,
                                 online_checked=bool(online))
        if fb is not None:
            return fb
    # For dynamically discovered pulsars, scan cached provenance sidecars as a last resort.
    if allow_local_fallback and online is False:
        prov_dir = cache_root / "provenance"
        if prov_dir.is_dir():
            for sp in sorted(prov_dir.glob("*.online-provenance.json")):
                try:
                    prov = json.loads(sp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                fn = prov.get("filename")
                if not fn:
                    continue
                try:
                    local_fn = _safe_cache_filename(str(prov.get("local_filename") or fn))
                except OnlineSourceError:
                    continue
                fp = cache_root / "downloads" / local_fn
                if fp.exists() and fp.stat().st_size == int(prov.get("size_bytes", -1)):
                    digest = sha256_file(fp)
                    if digest == prov.get("sha256"):
                        p2 = dict(prov, source_status="cache_fallback",
                                  note="Online lookup disabled/unavailable; reused verified cache copy.")
                        return _result(
                            target=name, filename=fn, path=str(fp),
                            size_bytes=int(prov["size_bytes"]), sha256=digest,
                            source_status="cache_fallback", online_checked=False,
                            online_error=online_error, provenance=p2, cache_path=str(fp))
    if online_error:
        raise OnlineSourceError(
            f"online observation lookup failed for {name} and no verified local/cache fallback is available: "
            f"{online_error}")
    raise OnlineSourceError(
        f"offline mode: no verified local/cache observation available for {name}")


def resolve_online_observation(
    pulsar_name: str,
    *,
    cache_dir: Optional[os.PathLike[str] | str] = None,
    online: bool = True,
    allow_local_fallback: bool = True,
    max_size_bytes: int = 300_000_000,
    retries: int = 3,
    timeout: float = 120.0,
    resume: bool = True,
    backoff_seconds: float = 1.0,
    search_url: Optional[str] = None,
    direct_url: Optional[str] = None,
    source: Optional[str] = None,
    required_raw_bytes: Optional[int] = None,
    log: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Resolve a real public observation, with online as primary.

    Source preference comes from the verified catalogue metadata:
    CSIRO DAP (raw PSRFITS), XAO Nanshan 25 m public PSRFITS `.FTp` (aggregated
    across real historical observations), CTPA DR1 integrated polarization
    profiles (`.npz`, processed product with no time axis), and the ScienceDB
    FAST single-pulse PSRFITS archive for PSR J1922+3745 (one selected `.pazi`
    file fetched on demand, never the full dataset).  ``source`` may be
    ``auto``/``csiro``/``nanshan``/``ctpa``/``fast`` to prefer a specific
    archive; other verified sources remain fallbacks.  ``required_raw_bytes``
    is the raw whitener input budget needed by the caller (default: 6144 bytes,
    enough for about 1,000 decimal digits); Nanshan downloads enough distinct
    observations to satisfy it and CTPA rejects requests above its published
    profile capacity instead of fabricating data.
    """
    name = str(pulsar_name).strip()
    if not name:
        raise OnlineSourceError("pulsar name must not be empty")
    explicit = str(source or "auto").strip().lower()
    if explicit not in ("auto", "csiro", "nanshan", "ctpa", "fast"):
        raise OnlineSourceError(
            f"unknown source {source!r}; expected auto|csiro|nanshan|ctpa|fast")
    try:
        req = int(required_raw_bytes) if required_raw_bytes is not None else 6144
    except Exception as exc:
        raise OnlineSourceError("required_raw_bytes must be an integer") from exc
    if req <= 0:
        raise OnlineSourceError("required_raw_bytes must be positive")
    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir else default_cache_dir()
    known = _known_spec_for_pulsar(name)

    preferred = preferred_online_sources(name)
    if not preferred:
        preferred = ["csiro"]
    if search_url or direct_url:
        # Preserve the historical test/hook behaviour: explicit fake/direct
        # CSIRO endpoints bypass automatic source routing.
        order = ["csiro"]
    elif explicit != "auto":
        order = [explicit]
        for src in preferred:
            if src not in order:
                order.append(src)
    else:
        order = list(preferred)
        if known is not None and "csiro" in order:
            order.remove("csiro")
            order.insert(0, "csiro")

    errors: list[str] = []
    for src in order:
        try:
            if src == "csiro":
                return _resolve_online_csiro_attempt(
                    name, cache_dir=cache_root, online=online,
                    allow_local_fallback=allow_local_fallback,
                    max_size_bytes=max_size_bytes, retries=retries, timeout=timeout,
                    resume=resume, backoff_seconds=backoff_seconds,
                    search_url=search_url, direct_url=direct_url, log=log)
            if src == "nanshan":
                from .china import resolve_nanshan_observation
                obj = nanshan_object_for(name)
                if not obj:
                    raise OnlineSourceError(
                        f"{name} is not in the verified public XAO Nanshan object table")
                return resolve_nanshan_observation(
                    name, obj, cache_dir=cache_root, required_raw_bytes=req,
                    online=online, allow_local_fallback=allow_local_fallback,
                    retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, log=log)
            if src == "ctpa":
                from .china import resolve_ctpa_profile
                profile = ctpa_profile_for(name)
                if not profile:
                    raise OnlineSourceError(
                        f"{name} is not in the verified CTPA DR1 profile table")
                return resolve_ctpa_profile(
                    name, profile, cache_dir=cache_root, required_raw_bytes=req,
                    online=online, allow_local_fallback=allow_local_fallback,
                    retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, log=log)
            if src == "fast":
                from .fast_public import resolve_fast_singlepulse
                dataset = fast_dataset_for(name)
                if not dataset:
                    raise OnlineSourceError(
                        f"{name} is not in the verified ScienceDB FAST single-pulse table")
                return resolve_fast_singlepulse(
                    dataset["target"], cache_dir=cache_root, required_raw_bytes=req,
                    online=online, allow_local_fallback=allow_local_fallback,
                    retries=retries, timeout=timeout, resume=resume,
                    backoff_seconds=backoff_seconds, max_size_bytes=max_size_bytes,
                    log=log)
            errors.append(f"{src}: unsupported source key")
        except Exception as exc:
            errors.append(f"{src}: {type(exc).__name__}: {exc}")
            if log:
                log(f"source {src} unavailable for {name}: {type(exc).__name__}: {exc}")
    raise OnlineSourceError(
        f"observation lookup failed for {name} across attempted sources "
        f"({', '.join(order)}) and no verified local/cache fallback is available: "
        + " | ".join(errors))


def detail_path(p: Path) -> str:
    return str(Path(p).resolve())


__all__ = [
    "OnlineSourceError",
    "csiro_search_url",
    "search_csiro_observations",
    "resolve_online_observation",
]