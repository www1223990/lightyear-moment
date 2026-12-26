"""High-level automatic job runner for lightyear-moment / 光年一瞬.

This is the single orchestration entry point used by both the CLI ``run``
command and the optional separate Web UI project (lightyear-moment-studio).
It performs, in order:

1. online-first observation lookup/download or verified local/cache fallback;
2. parameter validation and source resolution;
3. entropy generation (normal or time-anchored anniversary mode);
4. export of processed files into one self-contained job folder:

   <output_dir>/<UTC-timestamp>_<mode>_<format>_<count>/
     result.txt
     report.json
     provenance.json

No private salt, seed or raw observation payload is written or returned.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .anchor import AnchorError, load_catalog, parse_anchor_time, rank_candidates, run_anniversary
from .config import PROJECT_ROOT
from .pipeline import GenerateError, generate_entropy, _required_whitened_bytes
from .sources.online import OnlineSourceError, resolve_online_observation
from .sources.registry import SOURCE_CATALOG, default_cache_dir


class JobError(RuntimeError):
    """Raised when a high-level automation job cannot be completed truthfully."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _emit(progress: Optional[Callable[[dict[str, Any]], None]], stage: str,
          message: str, percent: int) -> None:
    if progress is None:
        return
    try:
        progress({"stage": stage, "message": message, "percent": int(percent),
                  "time_utc": _now_utc()})
    except Exception:
        # Progress listeners (e.g. UI polling) must never break the job.
        pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_catalog_entry(pulsar_name: str) -> dict[str, Any]:
    entries, _ = load_catalog()
    target = str(pulsar_name).strip().lower()
    for e in entries:
        names = {str(e["name"]).strip().lower()}
        for a in e.get("aliases") or []:
            names.add(str(a).strip().lower())
        if target in names:
            return dict(e)
    raise JobError(
        f"pulsar {pulsar_name!r} is not in the built-in catalog; choose one of: "
        f"{', '.join(e['name'] for e in entries)}")


def _auto_pulsar_for_anniversary(anchor_time: Any, lat: Optional[float], lon: Optional[float]) -> tuple[str, str]:
    """Choose a real source for 'auto' without requiring user location.

    If observer coordinates are supplied, rank the two registered real sources
    by altitude at the anchor time.  Without coordinates, use the primary
    registered real source (online-first) deterministically.
    """
    if lat is None or lon is None:
        return "J0437-4715", "auto_default_primary_registered_source_no_observer_location"
    _, mjd, _ = parse_anchor_time(anchor_time)
    entries, _ = load_catalog()
    registered = {s["target"] for s in SOURCE_CATALOG.values()}
    subset = [e for e in entries if e["name"] in registered]
    ranked, _ = rank_candidates(subset, mjd, float(lat), float(lon))
    return ranked[0]["name"], "auto_highest_altitude_among_registered_real_sources"


def _make_job_dir(output_dir: Optional[str | os.PathLike], mode: str, out_format: str, count: int) -> Path:
    base = Path(output_dir).expanduser().resolve() if output_dir else (
        Path.home() / "LightyearMoment" / "outputs")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    leaf = f"{stamp}_{mode}_{out_format}_{int(count)}"
    d = base / leaf
    n = 2
    while d.exists():
        d = base / f"{leaf}_{n}"
        n += 1
    d.mkdir(parents=True, exist_ok=False)
    return d


def _safe_source_for_provenance(source: dict[str, Any]) -> dict[str, Any]:
    """Keep only auditable source fields; never include presigned URLs."""
    keys = ("target", "filename", "path", "paths", "cache_path", "size_bytes", "sha256",
            "source_status", "source_kind", "has_time_axis", "payload_bytes",
            "file_count", "files", "online_primary", "online_checked", "verified",
            "provenance")
    out = {k: source.get(k) for k in keys if k in source}
    # The source path may be a cache path; it contains no credentials.
    out["online_error_present"] = bool(source.get("online_error"))
    # Do not persist raw error text (it can contain short-lived presigned URLs).
    if source.get("online_error"):
        err = str(source["online_error"])
        out["online_error_summary"] = err.splitlines()[0][:300]
    return out


def run_job(
    *,
    mode: str = "generate",
    pulsar: str = "auto",
    anchor_time: Optional[str] = None,
    count: int = 100,
    out_format: str = "decimal",
    range_min: Optional[int] = None,
    range_max: Optional[int] = None,
    start_index: int = 1,
    allow_phase_extrapolation: bool = False,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    output_dir: Optional[str | os.PathLike] = None,
    cache_dir: Optional[str | os.PathLike] = None,
    online: bool = True,
    allow_local_fallback: bool = True,
    source: Optional[str] = None,
    max_download_bytes: int = 300_000_000,
    retries: int = 3,
    timeout: float = 120.0,
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Run one complete auto job and return a JSON-serializable summary."""
    mode = str(mode).strip().lower()
    out_format = str(out_format).strip().lower()
    pulsar_req = str(pulsar).strip() or "auto"
    if mode not in ("generate", "anniversary"):
        raise JobError("mode must be 'generate' or 'anniversary'")
    if out_format not in ("decimal", "dice", "range"):
        raise JobError("format must be decimal|dice|range")
    try:
        count_i = int(count)
    except Exception as exc:
        raise JobError("count/digits must be an integer") from exc
    if count_i <= 0:
        raise JobError("count/digits must be positive")
    try:
        start_i = int(start_index)
    except Exception as exc:
        raise JobError("start_index must be an integer") from exc
    if start_i < 1:
        raise JobError("start_index is 1-based and must be >= 1")
    if out_format == "range":
        if range_min is None or range_max is None:
            raise JobError("range format requires range_min and range_max")
        if int(range_max) < int(range_min):
            raise JobError("range_min must be <= range_max")
    if mode == "anniversary":
        if not anchor_time:
            raise JobError("anniversary mode requires anchor_time")
        if out_format != "decimal":
            raise JobError("anniversary mode currently supports decimal output only")
    source_req = str(source or "auto").strip().lower()
    if source_req not in ("auto", "csiro", "nanshan", "ctpa", "fast"):
        raise JobError("source must be auto|csiro|nanshan|ctpa|fast")

    if out_format == "decimal":
        low_for_budget, high_for_budget = 0, 9
    elif out_format == "dice":
        low_for_budget, high_for_budget = 1, 6
    else:
        low_for_budget, high_for_budget = int(range_min), int(range_max)
    total_symbols_needed = int(start_i - 1 + count_i)
    raw_budget = _required_whitened_bytes(total_symbols_needed, low_for_budget, high_for_budget)
    required_raw_bytes = int(raw_budget["merged_raw_bytes_needed"])

    _emit(progress, "starting", "准备任务参数", 2)
    job_dir = _make_job_dir(output_dir, mode, out_format, count_i)
    result_path = job_dir / "result.txt"
    report_path = job_dir / "report.json"
    provenance_path = job_dir / "provenance.json"
    cache_path = Path(cache_dir).expanduser().resolve() if cache_dir else default_cache_dir()
    started_at = _now_utc()
    selected_pulsar = pulsar_req
    selection_note = "explicit_user_selected_pulsar"
    resolved_source: dict[str, Any] = {}

    def resolver_log(msg: str) -> None:
        _emit(progress, "resolving_source", msg[:200], 25)

    try:
        if pulsar_req.lower() == "auto":
            if mode == "anniversary":
                selected_pulsar, selection_note = _auto_pulsar_for_anniversary(anchor_time, lat, lon)
            else:
                selected_pulsar = "J0437-4715"
                selection_note = "auto_default_primary_registered_source"
        else:
            # Validate against the real built-in catalog and use its canonical name.
            entry = _canonical_catalog_entry(pulsar_req)
            selected_pulsar = entry["name"]

        _emit(progress, "resolving_source",
              f"联网查找 {selected_pulsar} 的真实原始观测（本地/缓存仅作后备）", 12)
        resolved_source = resolve_online_observation(
            selected_pulsar,
            cache_dir=cache_path,
            online=bool(online),
            allow_local_fallback=bool(allow_local_fallback),
            max_size_bytes=int(max_download_bytes),
            retries=int(retries),
            timeout=float(timeout),
            source=source_req,
            required_raw_bytes=required_raw_bytes,
            log=resolver_log,
        )
        src_paths = list(resolved_source.get("paths") or [resolved_source["path"]])
        src_path = src_paths[0]
        _emit(progress, "verifying",
              f"数据已校验：{resolved_source['filename']}（{resolved_source['source_status']}）", 55)

        if mode == "generate":
            _emit(progress, "generating", f"开始生成 {count_i} 个 {out_format} 输出", 70)
            gen_rep = generate_entropy(
                src_paths,
                out_path=str(result_path),
                report_path=str(report_path),
                merge_mode="sequential",
                out_format=out_format,
                range_min=(int(range_min) if range_min is not None else None),
                range_max=(int(range_max) if range_max is not None else None),
                output_digits=count_i,
                preserve_leading_zeros=True,
                expand_mode="direct_extract",
                take_from_index=start_i,
                mad_k=4.0,
                allow_phase_extrapolation=False,
                allow_protected_overwrite=False,
                streaming="auto",
            )
            honesty = {
                "generation_mode": "generate",
                "out_format": out_format,
                "expand_mode": gen_rep.get("expand_mode"),
                "phase_extrapolated": False,
                "observed_waveform_at_anchor": None,
                "salt_persisted": False,
                "note": "Generated from a real raw pulsar observation; no timing residuals or synthetic data used.",
            }
            pulsar_report = {
                "requested": pulsar_req,
                "selected": selected_pulsar,
                "selection_note": selection_note,
            }
        else:
            if not resolved_source.get("has_time_axis", True):
                raise JobError(
                    "anniversary mode requires an observation with a wall-clock time axis; "
                    "CTPA DR1 integrated polarization profiles have no time axis. Use generate "
                    "mode or select a time-stamped source.")
            if len(src_paths) != 1:
                raise JobError(
                    f"anniversary mode requires a single time-stamped observation file, but the "
                    f"selected source aggregated {len(src_paths)} Nanshan .FTp observations. "
                    f"Use generate mode for aggregated multi-observation sources.")
            _emit(progress, "generating",
                  f"按时间锚点 {anchor_time} 生成 {count_i} 位十进制输出（来自 {selected_pulsar}）", 70)
            ann_rep = run_anniversary(
                anchor_time,
                lat,
                lon,
                start_index=start_i,
                take_count=count_i,
                digit_mode="decimal",
                allow_phase_extrapolation=bool(allow_phase_extrapolation),
                out_path=str(result_path),
                report_path=str(report_path),
                pulsar_name=selected_pulsar,
                source_overrides={selected_pulsar: src_paths[0]},
            )
            honesty = {
                "generation_mode": "anniversary",
                "out_format": "decimal",
                "expand_mode": "direct_extract",
                "anchor_mode": ann_rep.get("anchor_mode"),
                "phase_extrapolated": bool(ann_rep.get("phase_extrapolated")),
                "observed_waveform_at_anchor": ann_rep.get("observed_waveform_at_anchor"),
                "honesty_note": ann_rep.get("honesty_note"),
                "salt_persisted": False,
            }
            pulsar_report = {
                "requested": pulsar_req,
                "selected": selected_pulsar,
                "selection_note": selection_note,
                "anchor_mode": ann_rep.get("anchor_mode"),
                "selected_pulsar_detail": ann_rep.get("selected_pulsar"),
            }

        if not result_path.exists() or not report_path.exists():
            raise JobError("generation finished without producing result.txt/report.json")
        _emit(progress, "exporting", "写入结果文件与来源记录", 92)
        result_sha = _sha256_file(result_path)
        report_sha = _sha256_file(report_path)
        provenance = {
            "schema": "lightyear-moment.provenance/v1",
            "package": "lightyear_moment",
            "package_version": __version__,
            "job": {
                "mode": mode,
                "pulsar_requested": pulsar_req,
                "pulsar_selected": selected_pulsar,
                "selection_note": selection_note,
                "anchor_time": anchor_time,
                "count": count_i,
                "out_format": out_format,
                "range_min": range_min,
                "range_max": range_max,
                "start_index": start_i,
                "allow_phase_extrapolation": bool(allow_phase_extrapolation),
                "lat": lat,
                "lon": lon,
                "online_primary": bool(online),
                "online_lookup": bool(online),
                "source_requested": source_req,
                "required_raw_bytes": int(required_raw_bytes),
                "max_download_bytes": int(max_download_bytes),
                "cache_dir": str(cache_path),
                "started_at_utc": started_at,
                "completed_at_utc": _now_utc(),
            },
            "pulsar": pulsar_report,
            "source": _safe_source_for_provenance(resolved_source),
            "honesty": honesty,
            "outputs": {
                "result": {"path": "result.txt", "sha256": result_sha,
                           "size_bytes": result_path.stat().st_size},
                "report": {"path": "report.json", "sha256": report_sha,
                           "size_bytes": report_path.stat().st_size},
                "provenance": {"path": "provenance.json"},
            },
            "salt_policy": (
                "Private salt is generated in memory for each run only; it is never written to "
                "result, report, provenance, cache or logs."),
            "raw_observation_content_present": False,
            "private_salt_present": False,
        }
        provenance_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False, default=str),
                                   encoding="utf-8")
        prov_sha = _sha256_file(provenance_path)
        _emit(progress, "completed", f"完成：{job_dir}", 100)
        return {
            "ok": True,
            "job_dir": str(job_dir),
            "files": {
                "result": str(result_path),
                "report": str(report_path),
                "provenance": str(provenance_path),
            },
            "outputs": {
                "result": {"name": "result.txt", "path": str(result_path), "sha256": result_sha,
                           "size_bytes": result_path.stat().st_size},
                "report": {"name": "report.json", "path": str(report_path), "sha256": report_sha,
                           "size_bytes": report_path.stat().st_size},
                "provenance": {"name": "provenance.json", "path": str(provenance_path),
                               "sha256": prov_sha, "size_bytes": provenance_path.stat().st_size},
            },
            "pulsar": pulsar_report,
            "source": _safe_source_for_provenance(resolved_source),
            "honesty": honesty,
            "provenance_path": str(provenance_path),
        }
    except (JobError, OnlineSourceError, AnchorError, GenerateError, ValueError, OSError) as exc:
        _emit(progress, "error", str(exc), 100)
        # Never leave a misleading half-finished job folder without explanation.
        try:
            if job_dir.exists() and not any(job_dir.iterdir()):
                job_dir.rmdir()
        except Exception:
            pass
        raise JobError(str(exc)) from exc


__all__ = ["JobError", "run_job"]