"""TOML configuration and batch-job support for lightyear-moment."""
from __future__ import annotations

import hashlib
import json
import os
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .sources.registry import default_cache_dir

CONFIG_KEYS = {
    "cache_dir", "output_dir", "report_dir",
    "mad_k", "streaming", "streaming_threshold_mb", "stream_chunk_rows",
    "merge_mode", "expand_mode", "format", "config_version",
}


class ConfigError(ValueError):
    """Raised for invalid/missing TOML config or batch job definitions."""


def _merge_section(base: dict, section: Any, name: str) -> None:
    if section is None:
        return
    if not isinstance(section, dict):
        raise ConfigError(f"[{name}] must be a TOML table")
    for k, v in section.items():
        if k in ("paths", "generate", "batch"):
            continue
        if k not in CONFIG_KEYS and k not in ("jobs",):
            # Keep forward compatibility but warn via error? Ignore unknown keys would hide typos.
            raise ConfigError(f"unknown config key [{name}].{k}")
        base[k] = v


def load_config(path: Optional[os.PathLike[str] | str] = None) -> dict[str, Any]:
    """Load and validate a TOML config file.

    Supported layout: keys may be top-level, under ``[lightyear]``, or grouped
    in ``[paths]`` / ``[generate]`` / ``[batch]``.  ``[[jobs]]`` is kept as a
    list for :func:`run_batch`.
    """
    if path is None:
        return {}
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config root must be a TOML table: {p}")

    cfg: dict[str, Any] = {"_path": str(p), "_base_dir": str(p.parent), "jobs": []}
    for key, val in data.items():
        if key in ("paths", "generate", "batch", "lightyear"):
            continue
        if key == "jobs":
            if not isinstance(val, list):
                raise ConfigError("[[jobs]] must be an array of tables")
            cfg["jobs"] = val
        elif key in CONFIG_KEYS:
            cfg[key] = val
        else:
            raise ConfigError(f"unknown top-level config key: {key}")
    for section in ("lightyear", "paths", "generate", "batch"):
        sec = data.get(section)
        if sec is None:
            continue
        if not isinstance(sec, dict):
            raise ConfigError(f"[{section}] must be a TOML table")
        for k, v in sec.items():
            if k == "jobs":
                if not isinstance(v, list):
                    raise ConfigError("[[jobs]] must be an array of tables")
                cfg["jobs"] = v
            elif k in CONFIG_KEYS:
                cfg[k] = v
            else:
                raise ConfigError(f"unknown config key [{section}].{k}")

    # Type/range validation
    if "mad_k" in cfg and not (isinstance(cfg["mad_k"], (int, float)) and cfg["mad_k"] > 0):
        raise ConfigError("mad_k must be > 0")
    if "streaming" in cfg and cfg["streaming"] not in ("auto", "on", "off"):
        raise ConfigError("streaming must be auto|on|off")
    if "streaming_threshold_mb" in cfg and not (isinstance(cfg["streaming_threshold_mb"], (int, float)) and cfg["streaming_threshold_mb"] >= 0):
        raise ConfigError("streaming_threshold_mb must be >= 0")
    if "stream_chunk_rows" in cfg and not (isinstance(cfg["stream_chunk_rows"], int) and cfg["stream_chunk_rows"] > 0):
        raise ConfigError("stream_chunk_rows must be a positive integer")
    if "merge_mode" in cfg and cfg["merge_mode"] not in ("sequential", "interleave", "hash_mix"):
        raise ConfigError("merge_mode must be sequential|interleave|hash_mix")
    if "expand_mode" in cfg and cfg["expand_mode"] not in ("direct_extract", "csprng_expand"):
        raise ConfigError("expand_mode must be direct_extract|csprng_expand")
    if "format" in cfg and cfg["format"] not in ("decimal", "dice", "range"):
        raise ConfigError("format must be decimal|dice|range")
    for k in ("cache_dir", "output_dir", "report_dir"):
        if k in cfg and not isinstance(cfg[k], str):
            raise ConfigError(f"{k} must be a string path")
    return cfg


def resolve_config_path(cfg: dict, value: Optional[str], key: str) -> Optional[str]:
    """Resolve a config-relative path; explicit CLI values stay as given."""
    if value is not None:
        return value
    raw = cfg.get(key)
    if not raw:
        return None
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path(cfg.get("_base_dir", str(PROJECT_ROOT))) / p
    return str(p.resolve())


def config_cache_dir(cfg: dict) -> Path:
    p = resolve_config_path(cfg, None, "cache_dir")
    return Path(p) if p else default_cache_dir()


def config_sha256(path: os.PathLike[str] | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_job_path(cfg: dict, raw: str) -> str:
    p = Path(raw).expanduser()
    if p.is_absolute():
        return str(p)
    base = Path(cfg.get("_base_dir", str(PROJECT_ROOT))) / p
    return str(base.resolve())


def run_batch(config_path: os.PathLike[str] | str, *, resume: bool = False,
              log=None) -> dict[str, Any]:
    """Run a TOML batch queue sequentially with optional verified resume.

    The state cache stores only job names, config hash, timestamps, output/
    report paths and output SHA-256.  It never stores salts, seeds or raw data.
    """
    from .pipeline import GenerateError, generate_entropy

    cfg_path = Path(config_path).expanduser().resolve()
    cfg = load_config(cfg_path)
    jobs = cfg.get("jobs") or []
    if not isinstance(jobs, list) or not jobs:
        raise ConfigError("batch config must contain at least one [[jobs]] entry")
    cdir = config_cache_dir(cfg)
    cdir.mkdir(parents=True, exist_ok=True)
    state_path = cdir / "batch_state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"jobs": {}}
    except Exception:
        state = {"jobs": {}}
    state.setdefault("jobs", {})
    cfg_hash = config_sha256(cfg_path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results = []
    all_ok = True

    def say(msg: str) -> None:
        if log:
            log(msg)

    for idx, job in enumerate(jobs, 1):
        if not isinstance(job, dict):
            raise ConfigError(f"job #{idx} must be a TOML table")
        job_name = str(job.get("name") or f"job_{idx:03d}")
        sources = job.get("sources") or []
        if isinstance(sources, str):
            sources = [sources]
        if not sources:
            results.append({"name": job_name, "status": "error", "error": "job has no sources"})
            all_ok = False
            continue
        src_paths = [_resolve_job_path(cfg, str(s)) for s in sources]
        out_path = _resolve_job_path(cfg, str(job["out"])) if job.get("out") else None
        report_path = _resolve_job_path(cfg, str(job["report"])) if job.get("report") else None
        if out_path is None:
            out_dir = resolve_config_path(cfg, None, "output_dir") or str(PROJECT_ROOT / "outputs")
            out_path = str(Path(out_dir) / f"batch_{job_name}_{stamp}.txt")
        if report_path is None:
            rep_dir = resolve_config_path(cfg, None, "report_dir") or str(PROJECT_ROOT / "reports")
            report_path = str(Path(rep_dir) / f"batch_{job_name}_{stamp}.json")
        out_path = str(Path(out_path).resolve())
        report_path = str(Path(report_path).resolve())

        # Resume only if the existing report matches this config hash and output SHA-256.
        if resume and Path(report_path).exists() and Path(out_path).exists():
            try:
                old = json.loads(Path(report_path).read_text(encoding="utf-8"))
                old_sha = old.get("output", {}).get("sha256")
                h = hashlib.sha256()
                with open(out_path, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                old_state = state["jobs"].get(job_name, {})
                if old_sha and h.hexdigest() == old_sha and old_state.get("config_sha256") == cfg_hash:
                    say(f"[{job_name}] resume: verified existing output/report, skipping")
                    results.append({"name": job_name, "status": "skipped_resume_verified",
                                    "out": out_path, "report": report_path, "output_sha256": old_sha})
                    continue
            except Exception:
                pass

        kw: dict[str, Any] = {
            "out_path": out_path, "report_path": report_path,
            "merge_mode": job.get("merge_mode", cfg.get("merge_mode", "sequential")),
            "output_digits": job.get("output_digits"),
            "take_count": job.get("take_count"),
            "take_from_index": int(job.get("take_from_index", 1)),
            "out_format": job.get("format", cfg.get("format", "decimal")),
            "preserve_leading_zeros": bool(job.get("preserve_leading_zeros", True)),
            "expand_mode": job.get("expand_mode", cfg.get("expand_mode", "direct_extract")),
            "range_min": job.get("range_min"), "range_max": job.get("range_max"),
            "mad_k": float(job.get("mad_k", cfg.get("mad_k", 4.0))),
            "allow_phase_extrapolation": bool(job.get("allow_phase_extrapolation", False)),
            "streaming": job.get("streaming", cfg.get("streaming", "auto")),
            "streaming_threshold_bytes": int(float(job.get("streaming_threshold_mb",
                                                         cfg.get("streaming_threshold_mb", 64.0))) * 1024 * 1024),
            "stream_chunk_rows": int(job.get("stream_chunk_rows", cfg.get("stream_chunk_rows", 32))),
        }
        for opt in ("start_time", "end_time", "data_length", "data_length_unit", "duration_seconds", "layout"):
            if opt in job:
                kw[opt] = job[opt]
        if kw["output_digits"] is None and kw["take_count"] is None:
            results.append({"name": job_name, "status": "error",
                            "error": "job requires output_digits or take_count"})
            all_ok = False
            continue
        try:
            say(f"[{job_name}] running: sources={len(src_paths)} out={out_path}")
            rep = generate_entropy(src_paths, **kw)
            out_sha = rep.get("output", {}).get("sha256")
            rec = {
                "name": job_name, "status": "ok", "out": out_path, "report": report_path,
                "output_sha256": out_sha,
                "streaming": bool(rep.get("streaming", {}).get("enabled")),
                "generated_at_utc": rep.get("generated_at_utc"),
                "config_sha256": cfg_hash,
            }
            state["jobs"][job_name] = rec
            state["updated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
            results.append(rec)
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            rec = {"name": job_name, "status": "error", "error": f"{type(exc).__name__}: {exc}",
                   "out": out_path, "report": report_path}
            state["jobs"][job_name] = rec
            state["updated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
            results.append(rec)

    summary = {
        "batch_config": str(cfg_path), "batch_config_sha256": cfg_hash,
        "state_cache_path": str(state_path), "jobs_total": len(jobs),
        "jobs_ok": sum(1 for r in results if r["status"] in ("ok", "skipped_resume_verified")),
        "jobs_failed": sum(1 for r in results if r["status"] == "error"),
        "all_ok": all_ok, "results": results,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return summary


__all__ = ["ConfigError", "load_config", "resolve_config_path", "config_cache_dir",
           "config_sha256", "run_batch"]