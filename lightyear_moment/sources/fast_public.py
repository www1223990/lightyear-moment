"""FAST single-pulse PSRFITS archive (ScienceDB) for PSR J1922+3745.

Public dataset:
  A Sensitive Single-pulse Study of the First Tentatively Identified
  Open-Cluster Pulsar J1922+3745
  ScienceDB dataset id ``d2e2ae5b66574223b8e7d70cdc4b0bc8``
  DOI ``10.57760/sciencedb.o00138.00019`` (CC BY 4.0)

The dataset publishes 238 single-pulse PSRFITS archives (``.pazi``), each
containing one rotation with full-Stokes I/Q/U/V, 1024 frequency channels and
2048 phase bins (about 16.9 MB per file).  This module deliberately implements
**per-request single-file access**: the public file-tree API is queried to
locate one formal S/N>=6 archive, and only that one archive is downloaded into
the local cache.  The full 4.27 GB dataset is never downloaded as a package.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .china import (
    ChinaSourceError,
    _download_public_file,
    _http_read,
    _result_dict,
    _safe_name,
    _write_sidecar,
)
from .registry import USER_AGENT, sha256_file

FAST_DATASET_ID = "d2e2ae5b66574223b8e7d70cdc4b0bc8"
FAST_DATASET_DOI = "10.57760/sciencedb.o00138.00019"
FAST_LANDING_URL = f"https://www.scidb.cn/detail?dataSetId={FAST_DATASET_ID}"
FAST_FILELIST_URL = (
    "https://www.scidb.cn/api/gin-sdb-filetree/getAllUrl"
    f"?dataSetId={FAST_DATASET_ID}&type=&version=V1&global="
)
FAST_DATASET_TITLE = (
    "A Sensitive Single-pulse Study of the First Tentatively Identified "
    "Open-Cluster Pulsar J1922+3745"
)
FAST_LICENSE = "CC BY 4.0 (as stated on ScienceDB dataset page)"
FAST_EXPECTED_POLARIZATIONS = 4
FAST_EXPECTED_CHANNELS = 1024
FAST_EXPECTED_PHASE_BINS = 2048
FAST_EXPECTED_BLOCKS = 1
# Actual archives are ~16,868,160 bytes.  Only the requested single archive is
# ever downloaded; reject implausibly tiny or unexpectedly huge responses.
FAST_MIN_FILE_SIZE_BYTES = 1_000_000
FAST_MAX_FILE_SIZE_BYTES = 128_000_000

_FILE_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _archive_group(path: str) -> str:
    if "/formal_snr6/archives/" in path:
        return "formal_snr6"
    if "/below_snr6/archives/" in path:
        return "below_snr6"
    return "other"


def _parse_fast_file_url(url: str) -> Optional[dict[str, Any]]:
    """Parse one public ScienceDB file URL into safe metadata, or None."""
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
    except Exception:
        return None
    if parts.scheme != "https" or (parts.hostname or "").lower() != "download.scidb.cn":
        return None
    if parts.path != "/download":
        return None
    query = urllib.parse.parse_qs(parts.query)
    file_id = str((query.get("fileId") or [""])[0]).strip()
    path = str((query.get("path") or [""])[0]).strip()
    filename = str((query.get("fileName") or [""])[0]).strip()
    if not filename:
        filename = path.rsplit("/", 1)[-1]
    if not _FILE_ID_RE.match(file_id):
        return None
    if not filename.lower().endswith(".pazi") or "/" in filename or "\\" in filename or ".." in filename:
        return None
    if not path.startswith("/V1/") or ".." in path.split("/"):
        return None
    group = _archive_group(path)
    if group == "other":
        return None
    return {
        "url": urllib.parse.urlunsplit(parts),
        "file_id": file_id.lower(),
        "archive_path": path,
        "filename": filename,
        "archive_group": group,
    }


def search_fast_singlepulse_files(
    *, timeout: float = 60.0, retries: int = 3, backoff_seconds: float = 1.0
) -> dict[str, Any]:
    """List public FAST ``.pazi`` archives (metadata only; downloads no data files)."""
    raw = _http_read(
        FAST_FILELIST_URL,
        timeout=timeout,
        accept="text/plain,application/octet-stream,*/*",
        retries=retries,
        backoff_seconds=backoff_seconds,
    )
    text = raw.decode("utf-8-sig", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return search_fast_singlepulse_files_from_lines(lines)


def search_fast_singlepulse_files_from_lines(lines: list[str]) -> dict[str, Any]:
    """Parse public ScienceDB file-list lines into safe FAST candidate metadata."""
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_file_ids: set[str] = set()
    skipped = {
        "not_download_scidb_url": 0,
        "not_pazi": 0,
        "not_archives_group": 0,
        "duplicate": 0,
        "unsafe_metadata": 0,
    }
    for raw_line in lines:
        line = str(raw_line).strip()
        if not line:
            continue
        if "download.scidb.cn/download" not in line:
            skipped["not_download_scidb_url"] += 1
            continue
        parsed = _parse_fast_file_url(line)
        if parsed is None:
            low = line.lower()
            if ".pazi" not in low:
                skipped["not_pazi"] += 1
            elif "/formal_snr6/archives/" not in low and "/below_snr6/archives/" not in low:
                skipped["not_archives_group"] += 1
            else:
                skipped["unsafe_metadata"] += 1
            continue
        if parsed["url"] in seen_urls or parsed["file_id"] in seen_file_ids:
            skipped["duplicate"] += 1
            continue
        seen_urls.add(parsed["url"])
        seen_file_ids.add(parsed["file_id"])
        candidates.append(parsed)
    candidates.sort(
        key=lambda c: (
            0 if c["archive_group"] == "formal_snr6" else 1,
            c["filename"],
            c["file_id"],
        )
    )
    return {
        "dataset_id": FAST_DATASET_ID,
        "dataset_doi": FAST_DATASET_DOI,
        "dataset_title": FAST_DATASET_TITLE,
        "landing_url": FAST_LANDING_URL,
        "filelist_url": FAST_FILELIST_URL,
        "query_time_utc": _now_utc(),
        "response_line_count": len([x for x in lines if str(x).strip()]),
        "pazi_candidate_count": len(candidates),
        "formal_snr6_count": sum(1 for c in candidates if c["archive_group"] == "formal_snr6"),
        "below_snr6_count": sum(1 for c in candidates if c["archive_group"] == "below_snr6"),
        "skipped_reasons": skipped,
        "candidates": candidates,
    }


def _probe_remote_size(
    url: str, *, timeout: float = 30.0, retries: int = 3, backoff_seconds: float = 1.0
) -> int:
    """Return file size using a tiny GET Range probe (HEAD is unsupported)."""
    last_error: Optional[Exception] = None
    attempts = max(1, int(retries))
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/octet-stream",
                    "Range": "bytes=0-0",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode() or 200
                content_range = resp.headers.get("Content-Range") or ""
                content_length = resp.headers.get("Content-Length") or ""
                total: Optional[int] = None
                if status == 206 and "/" in content_range:
                    tail = content_range.rsplit("/", 1)[-1].strip()
                    if tail.isdigit():
                        total = int(tail)
                elif status == 200 and content_length.isdigit():
                    total = int(content_length)
                if total is not None and total > 0:
                    return total
                raise RuntimeError(
                    f"range probe returned HTTP {status} without a usable total size "
                    f"(Content-Range={content_range!r}, Content-Length={content_length!r})"
                )
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise ChinaSourceError(
                    f"HTTP {exc.code} ({exc.reason}) for ScienceDB public download URL: {url}"
                ) from exc
            last_error = exc
        except Exception as exc:
            last_error = exc
        if attempt < attempts:
            time.sleep(min(max(0.0, float(backoff_seconds)) * attempt, 5.0))
    raise ChinaSourceError(
        f"ScienceDB file size probe failed after {attempts} attempt(s): "
        f"{type(last_error).__name__ if last_error else 'error'}: {last_error}"
    )


def _fast_sidecar_path(cache_dir: Path, target: str) -> Path:
    return cache_dir / "provenance" / f"fast__{_safe_name(target)}.fast-provenance.json"


def _normalise_target(value: Any) -> str:
    text = str(value or "").strip().upper().replace(" ", "")
    if text.startswith("PSR"):
        text = text[3:]
    return text


def _inspect_fast_file(path: str, target: str) -> dict[str, Any]:
    """Validate the downloaded single-pulse archive with the PSRFITS adapter."""
    from ..sources import open_source

    src = open_source(path)
    md = src.inspect()
    if md.adapter != "psrfits":
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} is not recognised as PSRFITS (adapter={md.adapter!r})"
        )
    if _normalise_target(md.target) != _normalise_target(target):
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} header SRC_NAME={md.target!r} does not match "
            f"requested pulsar {target!r}"
        )
    if str(md.telescope).strip().upper() != "FAST":
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} header TELESCOP={md.telescope!r} is not FAST"
        )
    if int(md.n_blocks) != FAST_EXPECTED_BLOCKS:
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} has {md.n_blocks} SUBINT blocks; "
            f"expected {FAST_EXPECTED_BLOCKS} (one single-pulse rotation)"
        )
    if int(md.pols) != FAST_EXPECTED_POLARIZATIONS:
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} has {md.pols} Stokes parameters; "
            f"expected {FAST_EXPECTED_POLARIZATIONS} (I/Q/U/V)"
        )
    if int(md.channels) != FAST_EXPECTED_CHANNELS:
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} has {md.channels} frequency channels; "
            f"expected {FAST_EXPECTED_CHANNELS}"
        )
    if int(md.phase_bins) != FAST_EXPECTED_PHASE_BINS:
        raise ChinaSourceError(
            f"FAST archive {Path(path).name} has {md.phase_bins} phase bins; "
            f"expected {FAST_EXPECTED_PHASE_BINS}"
        )
    payload = int(md.payload_bytes_per_block) * int(md.n_blocks)
    return {
        "adapter": md.adapter,
        "target_header": str(md.target),
        "telescope": str(md.telescope),
        "start_mjd": float(md.start_mjd),
        "end_mjd": float(md.end_mjd),
        "start_utc": str(md.start_utc),
        "end_utc": str(md.end_utc),
        "n_blocks": int(md.n_blocks),
        "channels": int(md.channels),
        "pols": int(md.pols),
        "phase_bins": int(md.phase_bins),
        "payload_bytes": payload,
    }


def _load_fast_cache(
    cache_dir: Path,
    target: str,
    required_raw_bytes: int,
    *,
    online_error: Optional[str],
    online_checked: bool,
) -> Optional[dict[str, Any]]:
    sidecar = _fast_sidecar_path(cache_dir, target)
    if not sidecar.is_file():
        return None
    try:
        saved = json.loads(sidecar.read_text(encoding="utf-8"))
        local_name = str(saved.get("local_filename") or "")
        if not local_name or "/" in local_name or "\\" in local_name or ".." in local_name:
            return None
        fp = cache_dir / "downloads" / local_name
        if not fp.is_file() or fp.stat().st_size != int(saved.get("size_bytes", -1)):
            return None
        digest = sha256_file(fp)
        if digest != saved.get("sha256"):
            return None
        insp = _inspect_fast_file(str(fp), target)
    except Exception:
        return None
    if int(insp["payload_bytes"]) < int(required_raw_bytes):
        raise ChinaSourceError(
            f"cached FAST archive for {target} supplies {insp['payload_bytes']} payload bytes, "
            f"below requested {required_raw_bytes} raw bytes; request fewer output symbols"
        )
    prov = dict(saved.get("provenance") or {})
    prov.update({
        "source_status": "cache_fallback",
        "note": ("Online ScienceDB FAST file listing unavailable/disabled; reused the verified cached "
                 "single-pulse .pazi archive whose size, SHA-256 and PSRFITS schema match the saved "
                 "provenance sidecar."),
    })
    rec = {
        "filename": str(saved.get("filename") or fp.name),
        "local_filename": fp.name,
        "path": str(fp.resolve()),
        "url": saved.get("url"),
        "file_id": saved.get("file_id"),
        "archive_path": saved.get("archive_path"),
        "archive_group": saved.get("archive_group"),
        "size_bytes": fp.stat().st_size,
        "sha256": digest,
        **{k: insp[k] for k in (
            "target_header", "telescope", "start_mjd", "end_mjd", "start_utc", "end_utc",
            "n_blocks", "channels", "pols", "phase_bins", "payload_bytes",
        )},
    }
    return _result_dict(
        target=target,
        filename=str(saved.get("filename") or fp.name),
        paths=[str(fp.resolve())],
        size_bytes=fp.stat().st_size,
        sha256=digest,
        source_status="cache_fallback",
        online_checked=online_checked,
        online_error=online_error,
        provenance=prov,
        files=[rec],
        source_kind="fast",
        has_time_axis=True,
        payload_bytes=int(insp["payload_bytes"]),
        cache_path=str(fp.resolve()),
    )


def resolve_fast_singlepulse(
    pulsar_name: str,
    *,
    cache_dir: Path,
    required_raw_bytes: int,
    online: bool = True,
    allow_local_fallback: bool = True,
    retries: int = 3,
    timeout: float = 120.0,
    resume: bool = True,
    backoff_seconds: float = 1.0,
    max_size_bytes: int = FAST_MAX_FILE_SIZE_BYTES,
    log: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Resolve one FAST single-pulse ``.pazi`` archive for J1922+3745.

    Online lookup lists the public file tree, selects one deterministic
    S/N>=6 (``formal_snr6``) archive, and downloads only that file (about
    16.9 MB).  It never downloads the full dataset archive.
    """
    target = str(pulsar_name).strip()
    if _normalise_target(target) != "J1922+3745":
        raise ChinaSourceError(
            f"FAST single-pulse dataset currently covers only PSR J1922+3745, not {pulsar_name!r}"
        )
    cache_dir = Path(cache_dir)
    required = max(1, int(required_raw_bytes))
    online_error: Optional[str] = None

    if online:
        try:
            found = search_fast_singlepulse_files(
                timeout=min(float(timeout), 60.0),
                retries=max(1, int(retries)),
                backoff_seconds=backoff_seconds,
            )
            candidates = list(found.get("candidates") or [])
            if not candidates:
                raise ChinaSourceError(
                    f"ScienceDB FAST file list returned no usable .pazi single-pulse archives; "
                    f"skipped={found.get('skipped_reasons')}"
                )
            chosen = candidates[0]
            local_name = _safe_name(f"fast__{target}__{chosen['filename']}")
            local_path = cache_dir / "downloads" / local_name
            sidecar = _fast_sidecar_path(cache_dir, target)

            # Online-checked cache hit: reuse only when the saved record matches
            # this exact selected file and still matches size/SHA-256/schema.
            if local_path.is_file() and sidecar.is_file():
                try:
                    prev = json.loads(sidecar.read_text(encoding="utf-8"))
                    if (prev.get("file_id") == chosen["file_id"]
                            and prev.get("filename") == chosen["filename"]
                            and int(prev.get("size_bytes", -1)) == local_path.stat().st_size):
                        digest = sha256_file(local_path)
                        if digest == prev.get("sha256"):
                            insp = _inspect_fast_file(str(local_path), target)
                            if int(insp["payload_bytes"]) >= required:
                                prov = dict(prev.get("provenance") or {})
                                prov.update({
                                    "source_status": "cache_hit_online_checked",
                                    "query_time_utc": found.get("query_time_utc"),
                                    "note": ("ScienceDB FAST file list checked online; verified cached "
                                             "single-pulse archive matches recorded fileId, size, SHA-256 "
                                             "and PSRFITS schema."),
                                })
                                rec = {
                                    "filename": chosen["filename"],
                                    "local_filename": local_name,
                                    "path": str(local_path.resolve()),
                                    "url": chosen["url"],
                                    "file_id": chosen["file_id"],
                                    "archive_path": chosen["archive_path"],
                                    "archive_group": chosen["archive_group"],
                                    "size_bytes": local_path.stat().st_size,
                                    "sha256": digest,
                                    **{k: insp[k] for k in (
                                        "target_header", "telescope", "start_mjd", "end_mjd",
                                        "start_utc", "end_utc", "n_blocks", "channels",
                                        "pols", "phase_bins", "payload_bytes",
                                    )},
                                }
                                return _result_dict(
                                    target=target,
                                    filename=chosen["filename"],
                                    paths=[str(local_path.resolve())],
                                    size_bytes=local_path.stat().st_size,
                                    sha256=digest,
                                    source_status="cache_hit_online_checked",
                                    online_checked=True,
                                    online_error=None,
                                    provenance=prov,
                                    files=[rec],
                                    source_kind="fast",
                                    has_time_axis=True,
                                    payload_bytes=int(insp["payload_bytes"]),
                                    cache_path=str(local_path.resolve()),
                                )
                except Exception:
                    pass

            if log:
                log(f"[{target}] FAST single-pulse: selected {chosen['filename']} "
                    f"({chosen['archive_group']}); downloading only this file")
            expected_size = _probe_remote_size(
                chosen["url"],
                timeout=min(float(timeout), 60.0),
                retries=max(1, int(retries)),
                backoff_seconds=backoff_seconds,
            )
            if expected_size < FAST_MIN_FILE_SIZE_BYTES or expected_size > int(max_size_bytes):
                raise ChinaSourceError(
                    f"FAST archive {chosen['filename']} size {expected_size} bytes is outside the "
                    f"allowed single-file range [{FAST_MIN_FILE_SIZE_BYTES}, {max_size_bytes}]"
                )
            # The online-checked cache-hit branch above already verified the
            # sidecar.  Any unverified leftover at this exact cache path must
            # not be silently reused by the downloader.
            if local_path.is_file():
                try:
                    local_path.unlink()
                except OSError:
                    pass
            dl = _download_public_file(
                chosen["url"],
                local_name,
                expected_size,
                cache_dir,
                retries=retries,
                timeout=timeout,
                resume=resume,
                backoff_seconds=backoff_seconds,
                log=log,
            )
            local_path = Path(dl["cache_path"])
            insp = _inspect_fast_file(str(local_path), target)
            if int(insp["payload_bytes"]) < required:
                # A real archive smaller than the requested whitener budget
                # must be refused; the resolver may try another source.
                raise ChinaSourceError(
                    f"FAST archive {chosen['filename']} supplies {insp['payload_bytes']} payload "
                    f"bytes, below requested {required} raw bytes; request fewer output symbols"
                )
            status = "cache_hit_online_checked" if dl.get("from_cache") else "downloaded_online"
            prov = {
                "archive": "Science Data Bank (ScienceDB) — FAST single-pulse PSRFITS archive for PSR J1922+3745",
                "dataset_title": FAST_DATASET_TITLE,
                "dataset_id": FAST_DATASET_ID,
                "dataset_doi": FAST_DATASET_DOI,
                "landing_url": FAST_LANDING_URL,
                "filelist_url": FAST_FILELIST_URL,
                "license": FAST_LICENSE,
                "attribution": "Lei Zhang, Pei Wang, Di Li (FAST single-pulse study of PSR J1922+3745, ScienceDB)",
                "selected_file": chosen["filename"],
                "file_id": chosen["file_id"],
                "archive_path": chosen["archive_path"],
                "archive_group": chosen["archive_group"],
                "file_size_bytes": int(dl["size_bytes"]),
                "sha256": dl["sha256"],
                "sha256_source": ("computed locally after full download; ScienceDB file-tree API does not "
                                  "publish per-file checksums"),
                "query_time_utc": found.get("query_time_utc"),
                "downloaded_at_utc": _now_utc(),
                "selection_policy": (
                    "Query the public ScienceDB file-tree list; filter to FAST .pazi archives under "
                    "formal_snr6/archives (fall back only if none); sort by filename and download only "
                    "the first single-pulse archive. Never download the full 4.27 GB dataset."
                ),
                "pazi_file_count": found.get("pazi_candidate_count"),
                "formal_snr6_count": found.get("formal_snr6_count"),
                "below_snr6_count": found.get("below_snr6_count"),
                "data_level": (
                    "FAST PSRFITS single-pulse archive (.pazi): one rotation, full Stokes I/Q/U/V, "
                    "1024 frequency channels, 2048 phase bins; polarization-calibrated and "
                    "Faraday-corrected by dataset authors"
                ),
                "has_time_axis": True,
                "channels": int(insp["channels"]),
                "pols": int(insp["pols"]),
                "phase_bins": int(insp["phase_bins"]),
                "payload_bytes": int(insp["payload_bytes"]),
                "required_raw_bytes": required,
                "source_status": status,
                "note": ("Downloaded only the selected single-pulse archive (~16.9 MB) from ScienceDB's "
                         "public anonymous endpoint; hashed locally and validated with the PSRFITS adapter "
                         "(SRC_NAME=J1922+3745, TELESCOP=FAST, 1 SUBINT, 4 Stokes, 1024 channels, "
                         "2048 phase bins). CC BY 4.0 attribution applies."),
            }
            rec = {
                "filename": chosen["filename"],
                "local_filename": dl["local_filename"],
                "path": str(local_path.resolve()),
                "url": chosen["url"],
                "file_id": chosen["file_id"],
                "archive_path": chosen["archive_path"],
                "archive_group": chosen["archive_group"],
                "size_bytes": int(dl["size_bytes"]),
                "sha256": dl["sha256"],
                **{k: insp[k] for k in (
                    "target_header", "telescope", "start_mjd", "end_mjd", "start_utc", "end_utc",
                    "n_blocks", "channels", "pols", "phase_bins", "payload_bytes",
                )},
            }
            _write_sidecar(cache_dir, sidecar.name, {
                "target": target,
                "local_filename": dl["local_filename"],
                "filename": chosen["filename"],
                "file_id": chosen["file_id"],
                "url": chosen["url"],
                "archive_path": chosen["archive_path"],
                "archive_group": chosen["archive_group"],
                "size_bytes": int(dl["size_bytes"]),
                "sha256": dl["sha256"],
                "provenance": prov,
            })
            return _result_dict(
                target=target,
                filename=chosen["filename"],
                paths=[str(local_path.resolve())],
                size_bytes=int(dl["size_bytes"]),
                sha256=dl["sha256"],
                source_status=status,
                online_checked=True,
                online_error=None,
                provenance=prov,
                files=[rec],
                source_kind="fast",
                has_time_axis=True,
                payload_bytes=int(insp["payload_bytes"]),
                cache_path=str(local_path.resolve()),
            )
        except Exception as exc:
            online_error = f"{type(exc).__name__}: {exc}"
            if log:
                log(f"[{target}] FAST single-pulse source failed: {online_error}")

    if not online:
        online_error = online_error or "online lookup disabled by caller (offline mode)"

    if allow_local_fallback:
        cached = _load_fast_cache(
            cache_dir, target, required,
            online_error=online_error, online_checked=bool(online),
        )
        if cached is not None:
            return cached
    if online_error:
        raise ChinaSourceError(
            f"FAST single-pulse lookup failed for {pulsar_name} and no verified cache fallback is "
            f"available: {online_error}"
        )
    raise ChinaSourceError(f"FAST single-pulse lookup failed for {pulsar_name}")


__all__ = [
    "FAST_DATASET_ID", "FAST_DATASET_DOI", "FAST_DATASET_TITLE",
    "FAST_LANDING_URL", "FAST_FILELIST_URL", "FAST_LICENSE",
    "FAST_EXPECTED_CHANNELS", "FAST_EXPECTED_PHASE_BINS", "FAST_EXPECTED_POLARIZATIONS",
    "search_fast_singlepulse_files", "search_fast_singlepulse_files_from_lines",
    "resolve_fast_singlepulse",
]