"""Curated real-observation source registry and resumable cached downloader.

This module is deliberately conservative about provenance and network access:

* Every entry is a real Parkes PSRFITS observation whose size and SHA-256 are
  fixed in this repository.
* CSIRO DAP search responses are only used to resolve a short-lived presigned
  download URL for the exact matching filename/size.  No credentials are
  stored, no alternate source is silently substituted, and no unverified bytes
  are ever installed into the repository.
* Downloads are cached under ``<cache_dir>/downloads`` with ``.part`` resume
  support, checked by streaming SHA-256, retried on transient errors/checksum
  mismatch, and install only after full verification.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from .. import __version__
from ..config import PROJECT_ROOT

USER_AGENT = f"lightyear-moment/{__version__} source-acquire"
CSIRO_SEARCH_BASE = "https://data.csiro.au/dap/ws/v2/domains/pulsarObservations/search"


class SourceRegistryError(RuntimeError):
    """Base error for source registry / acquisition failures."""


class SourceAccessError(SourceRegistryError):
    """Raised for HTTP 401/403/404 or other access failures with fallback guidance."""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 url: Optional[str] = None, fallback: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.url = url
        self.fallback = fallback or message


class SourceChecksumError(SourceRegistryError):
    """Raised when downloaded or local bytes do not match sealed size/SHA-256."""


def default_cache_dir() -> Path:
    env = os.environ.get("LIGHTYEAR_CACHE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (PROJECT_ROOT / ".cache" / "lightyear-moment").resolve()


def _csiro_search_url(filename: str) -> str:
    q = urllib.parse.urlencode({"fileName": filename, "p": 1, "r": 25})
    return f"{CSIRO_SEARCH_BASE}?{q}"


SOURCE_CATALOG: dict[str, dict[str, Any]] = {
    "primary": {
        "id": "primary",
        "filename": "paf_241017_160822_B02.rf",
        "target": "J0437-4715",
        "relpath": "data_raw/paf_241017_160822_B02.rf",
        "size_bytes": 9529920,
        "sha256": "5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d",
        "format": "PSRFITS (FITS binary table, SUBINT extension)",
        "telescope": "Parkes",
        "project": "P737",
        "landing_url": "https://data.csiro.au/collection/csiro:77994",
        "search_url": _csiro_search_url("paf_241017_160822_B02.rf"),
        "csiro_dap_lookup": {
            "collection": "csiro:77994",
            "dataObjectId": "2981119v001",
            "verified_by": "CSIRO DAP pulsarObservations search API fileName lookup on 2026-12-24",
            "note": ("The original sealed provenance sidecar keeps collection/dataObjectId null because "
                     "that metadata was not present at sealing time; this live lookup is recorded here "
                     "without altering sealed historical files."),
        },
        "provenance_sidecar": "data_raw/paf_241017_160822_B02.rf.provenance.json",
        "attribution": ("Parkes PSRFITS, project P737, target J0437-4715; CSIRO Data Access Portal "
                        "collection csiro:77994 (live lookup), landing https://data.csiro.au/collection/csiro:77994"),
        "manual_help": (
            "Search CSIRO DAP for filename paf_241017_160822_B02.rf (or opening the landing page), "
            "download it manually, and verify size/SHA-256 with `python scripts/verify_observations.py`."),
    },
    "extra": {
        "id": "extra",
        "filename": "paf_241013_233305_B01.rf",
        "target": "J1022+1001",
        "relpath": "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf",
        "size_bytes": 7156800,
        "sha256": "99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239",
        "format": "PSRFITS (FITS binary table, SUBINT extension)",
        "telescope": "Parkes",
        "project": "P737",
        "landing_url": "https://data.csiro.au/collection/csiro:77994",
        "search_url": _csiro_search_url("paf_241013_233305_B01.rf"),
        "csiro_dap_lookup": {
            "collection": "csiro:77994",
            "dataObjectId": "2981037v001",
            "verified_by": "sealed provenance JSON and CSIRO DAP search API fileName lookup on 2026-12-24",
            "note": "Original provenance JSON: pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json",
        },
        "provenance_sidecar": "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json",
        "attribution": ("Parkes PSRFITS, project P737, target J1022+1001; CSIRO Data Access Portal "
                        "collection csiro:77994, dataObjectId 2981037v001, "
                        "https://data.csiro.au/collection/csiro:77994"),
        "manual_help": (
            "Open https://data.csiro.au/collection/csiro:77994, locate dataObjectId 2981037v001 / "
            "filename paf_241013_233305_B01.rf, download manually, then verify with "
            "`python scripts/verify_observations.py`."),
    },
}


def list_sources() -> list[dict[str, Any]]:
    return [dict(v) for v in SOURCE_CATALOG.values()]


def get_source_spec(target: str) -> dict[str, Any]:
    key = str(target).strip()
    if key in SOURCE_CATALOG:
        return dict(SOURCE_CATALOG[key])
    for spec in SOURCE_CATALOG.values():
        if key in (spec["filename"], spec["target"], spec["relpath"]):
            return dict(spec)
    raise SourceRegistryError(
        f"unknown source target {target!r}; choose one of: {', '.join(SOURCE_CATALOG)}")


def sha256_file(path: os.PathLike[str] | str, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_source_file(path: os.PathLike[str] | str, spec: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return False, {
            "path": str(p), "exists": False,
            "expected_size_bytes": int(spec["size_bytes"]),
            "expected_sha256": spec["sha256"],
        }
    size = p.stat().st_size
    digest = sha256_file(p)
    ok = bool(size == int(spec["size_bytes"]) and digest == spec["sha256"])
    return ok, {
        "path": str(p),
        "exists": True,
        "size_bytes": size,
        "expected_size_bytes": int(spec["size_bytes"]),
        "sha256": digest,
        "expected_sha256": spec["sha256"],
        "match": ok,
    }


def _http_error_fallback(spec: dict[str, Any], url: Optional[str], code: Optional[int], reason: str) -> str:
    lines = [
        f"Download blocked or unavailable (HTTP {code or 'error'}: {reason}).",
        "No credentials/tokens are stored or embedded by lightyear-moment.",
        f"Target: {spec['target']}  filename: {spec['filename']}  expected_size={spec['size_bytes']} bytes",
        f"Expected SHA-256: {spec['sha256']}",
        f"CSIRO DAP landing page: {spec.get('landing_url') or '(not recorded)'}",
        f"CSIRO DAP search URL: {spec.get('search_url') or '(none)'}",
        f"Direct URL attempted: {url or '(not resolved)'}",
        "Fallback options:",
        f"  1. {spec.get('manual_help', 'Download the file manually from CSIRO DAP.')}",
        f"  2. Put the downloaded file in the cache and run: lightyear-moment acquire --target {spec['id']} --offline",
        f"  3. Or verify any local copy with: python scripts/verify_observations.py --target {spec['id']} --path <file>",
        "  4. If CSIRO requires login/agreement, complete it in a browser; never paste credentials into this tool.",
    ]
    return "\n".join(lines)


def resolve_csiro_download_url(spec: dict[str, Any], *, search_url: Optional[str] = None,
                               timeout: float = 30.0) -> dict[str, Any]:
    """Resolve a short-lived presigned URL for the exact catalog entry."""
    url = search_url or spec.get("search_url")
    if not url:
        raise SourceAccessError(
            _http_error_fallback(spec, None, None, "no CSIRO search URL configured"),
            url=None, fallback=_http_error_fallback(spec, None, None, "no CSIRO search URL configured"))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        fallback = _http_error_fallback(spec, url, exc.code, str(exc.reason))
        raise SourceAccessError(fallback, status_code=exc.code, url=url, fallback=fallback) from exc
    except Exception as exc:
        fallback = _http_error_fallback(spec, url, None, f"{type(exc).__name__}: {exc}")
        raise SourceAccessError(fallback, url=url, fallback=fallback) from exc

    files = data.get("files")
    if not isinstance(files, list):
        fallback = _http_error_fallback(spec, url, None, "unexpected CSIRO response (missing files list)")
        raise SourceAccessError(fallback, url=url, fallback=fallback)
    matches = []
    for f in files:
        if not isinstance(f, dict):
            continue
        if f.get("filename") != spec["filename"]:
            continue
        try:
            fsize = int(float(f.get("fileSize")))
        except Exception:
            fsize = None
        if fsize is not None and fsize != int(spec["size_bytes"]):
            continue
        matches.append(f)
    if not matches:
        fallback = _http_error_fallback(
            spec, url, None, "filename/size not found in CSIRO search response")
        raise SourceAccessError(fallback, url=url, fallback=fallback)
    f = matches[0]
    link = f.get("presignedLink")
    href = link.get("href") if isinstance(link, dict) else None
    if not href:
        fallback = _http_error_fallback(
            spec, url, 403, "CSIRO record found but no presigned download link (may require login/embargo)")
        raise SourceAccessError(fallback, status_code=403, url=url, fallback=fallback)
    return {
        "url": href,
        "filename": f.get("filename"),
        "fileSize": f.get("fileSize"),
        "collection": f.get("collection"),
        "dataObjectId": f.get("dataObjectId"),
        "projectId": f.get("projectId"),
        "search_url": url,
        "presigned_link_expires": "short-lived AWS presigned URL; not persisted",
        "content_type": ctype,
    }


def _opener_for(url: str, headers: dict[str, str], timeout: float):
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def _download_once(url: str, part_path: Path, spec: dict[str, Any], *, timeout: float,
                   resume: bool = True) -> dict[str, Any]:
    """Perform one streaming download/append attempt into ``part_path``.

    Returns a summary dict; raises RuntimeError on transient network errors and
    SourceAccessError on 401/403/404.
    """
    expected_size = int(spec["size_bytes"])
    existing = part_path.stat().st_size if part_path.exists() else 0
    if existing > expected_size:
        part_path.unlink()
        existing = 0
    headers = {"User-Agent": USER_AGENT, "Accept": "application/octet-stream"}
    if resume and existing > 0:
        headers["Range"] = f"bytes={existing}-"
    try:
        resp = _opener_for(url, headers, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            fallback = _http_error_fallback(spec, url, exc.code, str(exc.reason))
            raise SourceAccessError(fallback, status_code=exc.code, url=url, fallback=fallback) from exc
        if exc.code == 416 and part_path.exists() and part_path.stat().st_size == expected_size:
            return {"resumed_from": existing, "bytes_written": 0, "complete": True, "http_status": 416}
        raise RuntimeError(f"HTTP {exc.code}: {exc.reason}") from exc

    with resp:
        status = getattr(resp, "status", None) or resp.getcode() or 200
        mode = "wb"
        skip_hash_prefix = 0
        if resume and existing > 0 and status == 206:
            mode = "ab"
            skip_hash_prefix = existing
        else:
            # Server ignored Range or this is a fresh download: restart cleanly.
            existing = 0
            skip_hash_prefix = 0
        written = 0
        with open(part_path, mode) as dst:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
                written += len(chunk)
                if existing + written > expected_size:
                    # Keep reading? No: avoid filling disk with an unexpected huge payload.
                    raise RuntimeError(
                        f"server sent more bytes ({existing + written}) than expected {expected_size}")
    return {
        "resumed_from": int(existing),
        "bytes_written": int(written),
        "complete": bool(part_path.exists() and part_path.stat().st_size == expected_size),
        "http_status": int(status),
        "skip_hash_prefix_unused": skip_hash_prefix,
    }


def download_source(spec: dict[str, Any], *, cache_dir: Optional[os.PathLike[str] | str] = None,
                    url: Optional[str] = None, search_url: Optional[str] = None,
                    install: bool = False, retries: int = 3, timeout: float = 120.0,
                    resume: bool = True, backoff_seconds: float = 1.0,
                    log: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """Download, verify, cache, and optionally install a catalog source.

    Retries cover transient HTTP/network errors and checksum mismatches (a
    mismatched complete part file is discarded and downloaded again).  A 401/
    403/404 response stops immediately with actionable manual fallback
    instructions; it is never retried in a loop.
    """
    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir else default_cache_dir()
    downloads_dir = cache_root / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    cache_path = downloads_dir / spec["filename"]
    part_path = downloads_dir / (spec["filename"] + ".part")
    target_path = (PROJECT_ROOT / spec["relpath"]).resolve()

    def say(msg: str) -> None:
        if log:
            log(msg)

    # Local repository copy is authoritative when present and valid.
    local_ok, local_detail = verify_source_file(target_path, spec)
    if local_ok:
        return {
            "target": spec["id"], "filename": spec["filename"], "status": "already_verified",
            "path": str(target_path), "cache_path": str(cache_path), "install_path": str(target_path),
            "downloaded": False, "verified": True, "detail": local_detail,
            "attribution": spec.get("attribution"),
        }
    if target_path.exists() and not local_ok:
        # Never silently overwrite a protected historical observation file.
        raise SourceChecksumError(
            f"existing local observation {target_path} does not match expected size/SHA-256; "
            f"refusing to overwrite it (size={local_detail.get('size_bytes')}, "
            f"sha256={local_detail.get('sha256')}, expected={spec['sha256']})")

    cache_ok, cache_detail = verify_source_file(cache_path, spec)
    if cache_ok:
        result_path = str(cache_path)
        installed = False
        if install:
            installed_path = _install_verified_file(cache_path, target_path)
            result_path = str(installed_path)
            installed = True
        return {
            "target": spec["id"], "filename": spec["filename"],
            "status": "cache_hit_verified" + ("_installed" if installed else ""),
            "path": result_path, "cache_path": str(cache_path),
            "install_path": str(target_path) if installed else None,
            "downloaded": False, "verified": True, "detail": cache_detail,
            "attribution": spec.get("attribution"),
        }

    # Resolve a fresh URL unless caller supplied one (useful for mirrors/tests).
    resolved = None
    if url is None:
        resolved = resolve_csiro_download_url(spec, search_url=search_url, timeout=min(timeout, 30.0))
        url = resolved["url"]
    assert url is not None

    attempts = max(1, int(retries))
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            say(f"[{spec['id']}] download attempt {attempt}/{attempts}: {spec['filename']}")
            info = _download_once(url, part_path, spec, timeout=timeout, resume=resume)
            if not info["complete"]:
                got = part_path.stat().st_size if part_path.exists() else 0
                raise RuntimeError(f"incomplete download: got {got} of {spec['size_bytes']} bytes")
            ok, detail = verify_source_file(part_path, spec)
            if not ok:
                # Invalid data: discard and force a clean restart next attempt.
                part_path.unlink(missing_ok=True)
                raise SourceChecksumError(
                    f"checksum mismatch for {spec['filename']}: "
                    f"size={detail.get('size_bytes')} expected={detail.get('expected_size_bytes')} "
                    f"sha256={detail.get('sha256')} expected_sha256={detail.get('expected_sha256')}")
            os.replace(part_path, cache_path)
            installed_path = None
            result_path = str(cache_path)
            if install:
                installed_path = str(_install_verified_file(cache_path, target_path))
                result_path = installed_path
            return {
                "target": spec["id"], "filename": spec["filename"],
                "status": "downloaded_verified" + ("_installed" if install else ""),
                "path": result_path, "cache_path": str(cache_path),
                "install_path": installed_path,
                "downloaded": True, "verified": True,
                "attempts": attempt, "download": info, "detail": detail,
                "resolved": ({k: v for k, v in resolved.items() if k != "url"} if resolved else None),
                "attribution": spec.get("attribution"),
            }
        except SourceAccessError:
            raise
        except Exception as exc:  # transient network or checksum mismatch
            last_error = exc
            say(f"[{spec['id']}] attempt {attempt} failed: {type(exc).__name__}: {exc}")
            if attempt < attempts:
                time.sleep(min(max(0.0, backoff_seconds) * attempt, 5.0))
                continue
    raise SourceRegistryError(
        f"failed to download/verify {spec['filename']} after {attempts} attempt(s): "
        f"{type(last_error).__name__ if last_error else 'error'}: {last_error}. "
        f"Cache directory: {downloads_dir}. {spec.get('manual_help', '')}")


def _install_verified_file(src: Path, dest: Path) -> Path:
    if dest.exists():
        raise SourceChecksumError(
            f"refusing to overwrite existing path {dest}; remove/move it manually if it is not the verified file")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".installing")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)
    return dest


__all__ = [
    "SOURCE_CATALOG", "SourceRegistryError", "SourceAccessError", "SourceChecksumError",
    "default_cache_dir", "list_sources", "get_source_spec", "verify_source_file",
    "resolve_csiro_download_url", "download_source",
]