"""Read-only online accessibility probe for the built-in pulsar catalogue.

This script only queries public metadata / archive listings and performs tiny
HTTP range probes (no observation file bodies are downloaded into the project).
The single exception is the ~11.9 MB CTPA DR1 public archive, fetched once to
a temporary directory to verify its member list; it is deleted afterwards.

Outputs:
  reports/pulsar_online_accessibility_2026-12-26.json
  reports/pulsar_online_accessibility_2026-12-26.csv
  reports/pulsar_online_accessibility_2026-12-26.md
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lightyear_moment.anchor import load_catalog
from lightyear_moment.catalog_data import (
    ctpa_profile_for,
    fast_dataset_for,
    nanshan_object_for,
)
from lightyear_moment.sources import china as china_src
from lightyear_moment.sources import fast_public
from lightyear_moment.sources import online as online_src
from lightyear_moment.sources.registry import USER_AGENT

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "reports"
STAMP = "2026-12-26"
MAX_CSIRO_BYTES = 300_000_000
NANSHAN_MIN_FILES_FOR_STANDARD = 11  # 6144 * 1.25 / 512 = 15; see below note
# The actual resolver threshold for the default 6144-byte raw budget is 15 files
# (15 * 512 = 7680 >= 6144 * 1.25).  We use 11 as a "short-output accessible"
# floor only if fewer than 15 files exist; normally 15 is required for standard.


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_size(n: int | None) -> str:
    if n is None:
        return "unknown"
    n = int(n)
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f} GB"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1000:
        return f"{n / 1000:.1f} kB"
    return f"{n} B"


def _http_range_probe(url: str, *, timeout: float = 20.0, retries: int = 1) -> dict[str, Any]:
    """GET Range bytes=0-0 (read at most 1 byte) and return reachability."""
    last_err = None
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "*/*",
                    "Range": "bytes=0-0",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode() or 200
                first = resp.read(1)
                return {
                    "ok": status in (200, 206) and len(first) == 1,
                    "http_status": status,
                    "error": None,
                }
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code} ({exc.reason})"
            if exc.code in (401, 403, 404, 410):
                break
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
        if attempt + 1 < attempts:
            time.sleep(1.0)
    return {"ok": False, "http_status": None, "error": last_err}


def _check_local(entry: dict[str, Any]) -> dict[str, Any]:
    paths = [str(p) for p in (entry.get("source_paths") or [])]
    details = []
    ok = bool(paths)
    for p in paths:
        fp = Path(p)
        if not fp.is_file():
            ok = False
            details.append(f"missing:{p}")
        else:
            details.append(f"{fp.name}({_fmt_size(fp.stat().st_size)})")
    return {
        "source": "local",
        "ok": ok,
        "category": "accessible" if ok else "failed",
        "detail": "本地真实观测文件存在：" + ", ".join(details),
        "evidence": {"paths": [str(Path(p).name) for p in paths]},
        "checked_at_utc": _now_utc(),
    }


def _check_nanshan(object_name: str) -> dict[str, Any]:
    t0 = time.time()
    try:
        found = china_src.search_nanshan_observations(
            object_name, timeout=30.0, retries=2, max_records=300
        )
        candidates = list(found.get("candidates") or [])
        skipped = found.get("skipped_reasons")
        if not candidates:
            return {
                "source": "nanshan",
                "ok": False,
                "category": "metadata_only",
                "detail": f"XAO TAP 可查询 {object_name}，但无可用公开 .FTp 记录（{skipped}）",
                "evidence": {"object": object_name, "candidate_count": 0,
                             "response_rows": found.get("response_rows"),
                             "skipped_reasons": skipped},
                "checked_at_utc": _now_utc(),
                "elapsed_s": round(time.time() - t0, 2),
            }
        # Probe the first up to 2 public file URLs with tiny range requests.
        probe_errors = []
        probe_ok = None
        for c in candidates[:2]:
            p = _http_range_probe(c["url"], timeout=20.0, retries=1)
            if p["ok"]:
                probe_ok = {"filename": c["filename"], "size_bytes": int(c["size_bytes"]),
                            "http_status": p["http_status"]}
                break
            probe_errors.append(f"{c['filename']}: {p.get('error')}")
        count = int(found.get("candidate_count") or 0)
        payload_est = count * 512  # each public .FTp carries one 256-bin int16 block
        ev = {
            "object": object_name,
            "candidate_count": count,
            "response_rows": found.get("response_rows"),
            "skipped_reasons": skipped,
            "payload_bytes_estimate_for_listed_candidates": payload_est,
            "probed_file": probe_ok,
        }
        if probe_ok is None:
            return {
                "source": "nanshan",
                "ok": False,
                "category": "failed",
                "detail": (f"XAO TAP 返回 {count} 个候选，但首批 .FTp 下载探针失败："
                           + "; ".join(probe_errors)),
                "evidence": ev,
                "checked_at_utc": _now_utc(),
                "elapsed_s": round(time.time() - t0, 2),
            }
        # 15 files are required for the default 6144-byte budget; fewer files
        # can still serve small outputs (>=11 files -> ~5.6 kB raw payload).
        if count >= 15:
            cat, ok = "accessible", True
            detail = (f"XAO 公开 .FTp 可访问：候选 {count} 个，探针 {probe_ok['filename']} "
                      f"HTTP {probe_ok['http_status']}（列表 payload 约 {_fmt_size(payload_est)}）")
        elif count >= NANSHAN_MIN_FILES_FOR_STANDARD:
            cat, ok = "accessible_limited", True
            detail = (f"XAO 公开 .FTp 可访问但仅 {count} 个候选（约 {payload_est} B payload），"
                      "可支持较短输出，默认 6144B 预算可能不足")
        else:
            cat, ok = "metadata_only", False
            detail = (f"XAO TAP 仅有 {count} 个可用 .FTp（约 {payload_est} B payload），"
                      "不足以支撑标准生成预算")
        return {
            "source": "nanshan",
            "ok": ok,
            "category": cat,
            "detail": detail,
            "evidence": ev,
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }
    except Exception as exc:
        return {
            "source": "nanshan",
            "ok": False,
            "category": "failed",
            "detail": f"XAO TAP / 文件探针失败：{type(exc).__name__}: {str(exc)[:260]}",
            "evidence": {"object": object_name},
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }


def _check_csiro(name: str) -> dict[str, Any]:
    t0 = time.time()
    try:
        found = online_src.search_csiro_observations(
            name,
            max_size_bytes=MAX_CSIRO_BYTES,
            timeout=25.0,
            page_delay_seconds=0.1,
        )
        candidates = list(found.get("candidates") or [])
        urls = dict(found.get("_download_urls") or {})
        base_ev = {
            "total_results": found.get("total_results"),
            "pages_scanned": found.get("pages_scanned"),
            "candidate_count": len(candidates),
            "skipped_reasons": found.get("skipped_reasons"),
        }
        if not candidates:
            # Optionally identify the smallest file over the size limit to make
            # the "metadata only / over limit" reason precise.
            over_size = None
            if (found.get("skipped_reasons") or {}).get("too_large", 0) > 0:
                try:
                    wide = online_src.search_csiro_observations(
                        name, max_size_bytes=None, timeout=25.0, page_delay_seconds=0.1
                    )
                    if wide.get("candidates"):
                        c0 = wide["candidates"][0]
                        over_size = {"filename": c0["filename"], "size_bytes": int(c0["size_bytes"])}
                except Exception:
                    pass
            ev = dict(base_ev)
            if over_size:
                ev["smallest_over_limit"] = over_size
                detail = (f"CSIRO 有 {found.get('total_results')} 条结果，但 300MB 上限内无 raw PSRFITS 候选；"
                          f"最小候选 {over_size['filename']} 约 {_fmt_size(over_size['size_bytes'])}（超上限）")
            else:
                detail = (f"CSIRO 查询可达（total_results={found.get('total_results')}），"
                          f"但无可用 raw PSRFITS 候选（{found.get('skipped_reasons')}）")
            return {
                "source": "csiro",
                "ok": False,
                "category": "metadata_only",
                "detail": detail,
                "evidence": ev,
                "checked_at_utc": _now_utc(),
                "elapsed_s": round(time.time() - t0, 2),
            }
        probe_errors = []
        for c in candidates[:3]:
            url = urls.get(c["filename"])
            if not url:
                probe_errors.append(f"{c['filename']}: no_link")
                continue
            p = _http_range_probe(url, timeout=20.0, retries=1)
            if p["ok"]:
                ev = dict(base_ev)
                ev["probed_file"] = {
                    "filename": c["filename"], "size_bytes": int(c["size_bytes"]),
                    "obs_date": c.get("obsDate"), "http_status": p["http_status"],
                }
                return {
                    "source": "csiro",
                    "ok": True,
                    "category": "accessible",
                    "detail": (f"CSIRO DAP 可访问：候选 {len(candidates)} 个（扫描 {found.get('pages_scanned')} 页），"
                               f"最小探针 {c['filename']} 约 {_fmt_size(c['size_bytes'])}，"
                               f"HTTP {p['http_status']}"),
                    "evidence": ev,
                    "checked_at_utc": _now_utc(),
                    "elapsed_s": round(time.time() - t0, 2),
                }
            probe_errors.append(f"{c['filename']}: {p.get('error')}")
        ev = dict(base_ev)
        ev["probe_errors"] = probe_errors
        return {
            "source": "csiro",
            "ok": False,
            "category": "failed",
            "detail": "CSIRO 找到候选但下载探针全部失败：" + "; ".join(probe_errors),
            "evidence": ev,
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }
    except Exception as exc:
        return {
            "source": "csiro",
            "ok": False,
            "category": "failed",
            "detail": f"CSIRO DAP 查询失败：{type(exc).__name__}: {str(exc)[:260]}",
            "evidence": {"pulsar": name},
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }


def _check_fast_all(workdir: Path) -> dict[str, Any]:
    t0 = time.time()
    try:
        found = fast_public.search_fast_singlepulse_files(timeout=30.0, retries=2)
        candidates = list(found.get("candidates") or [])
        if not candidates or int(found.get("formal_snr6_count") or 0) < 1:
            return {
                "source": "fast",
                "ok": False,
                "category": "metadata_only",
                "detail": f"ScienceDB FAST 文件清单无 formal_snr6 .pazi 候选：{found.get('skipped_reasons')}",
                "evidence": {"candidate_count": len(candidates),
                             "formal_snr6_count": found.get("formal_snr6_count"),
                             "below_snr6_count": found.get("below_snr6_count")},
                "checked_at_utc": _now_utc(),
                "elapsed_s": round(time.time() - t0, 2),
            }
        chosen = candidates[0]
        size = fast_public._probe_remote_size(chosen["url"], timeout=25.0, retries=2)
        ev = {
            "filename": chosen["filename"],
            "file_id": chosen["file_id"],
            "archive_group": chosen["archive_group"],
            "size_bytes": size,
            "formal_snr6_count": found.get("formal_snr6_count"),
            "pazi_candidate_count": found.get("pazi_candidate_count"),
            "http_probe": "GET Range bytes=0-0 returned total size",
        }
        ok = 1_000_000 <= size <= fast_public.FAST_MAX_FILE_SIZE_BYTES
        return {
            "source": "fast",
            "ok": ok,
            "category": "accessible" if ok else "metadata_only",
            "detail": (f"ScienceDB FAST 单文件探针成功：{chosen['filename']} {_fmt_size(size)}；"
                       f"formal_snr6 {found.get('formal_snr6_count')} 个，总 .pazi {found.get('pazi_candidate_count')} 个"),
            "evidence": ev,
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }
    except Exception as exc:
        return {
            "source": "fast",
            "ok": False,
            "category": "failed",
            "detail": f"ScienceDB FAST 探针失败：{type(exc).__name__}: {str(exc)[:260]}",
            "evidence": {},
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }


def _check_ctpa_all(profiles: list[str], workdir: Path) -> dict[str, Any]:
    """Download CTPA archive once to temp, verify every requested npz member."""
    t0 = time.time()
    archive_dir = workdir / "ctpa"
    archive_dir.mkdir(parents=True, exist_ok=True)
    profiles = sorted(set(p for p in profiles if p))
    try:
        dl = china_src._download_public_file(
            china_src.CTPA_DOWNLOAD_URL,
            china_src.CTPA_ARCHIVE_FILENAME,
            china_src.CTPA_ARCHIVE_SIZE_BYTES,
            archive_dir,
            retries=2,
            timeout=120.0,
            resume=True,
            backoff_seconds=1.0,
        )
        archive_path = Path(dl["cache_path"])
        archive_ev = {
            "archive": china_src.CTPA_ARCHIVE_FILENAME,
            "archive_size_bytes": int(dl["size_bytes"]),
            "archive_sha256": dl["sha256"],
            "archive_sha256_source": "computed locally after download; NADC page does not publish per-file checksum",
            "download_status": "downloaded_online" if not dl.get("from_cache") else "reused_temp_cache",
        }
        results: dict[str, Any] = {}
        with tarfile.open(archive_path, "r:gz") as tf:
            members = {}
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                base = os.path.basename(m.name)
                if base.startswith("._"):
                    continue
                members[base] = m
            for profile in profiles:
                member_name = f"{profile}_CPTADR1_polprof.npz"
                member = members.get(member_name)
                if member is None:
                    results[profile] = {
                        "available": False,
                        "reason": f"archive accessible but member {member_name!r} not found",
                    }
                    continue
                tmp_profile = workdir / f"{profile}_CPTADR1_polprof.npz"
                try:
                    data = tf.extractfile(member).read()
                    if not data.startswith(b"PK"):
                        raise ValueError("member does not start with PK (invalid npz/zip)")
                    tmp_profile.write_bytes(data)
                    from lightyear_moment.sources import open_source
                    src = open_source(str(tmp_profile))
                    md = src.inspect()
                    ok = md.adapter == "ctpa" and str(md.target).strip() == profile
                    results[profile] = {
                        "available": bool(ok),
                        "reason": None if ok else f"adapter={md.adapter!r}, target={md.target!r}",
                        "member_name": member_name,
                        "member_size_bytes": len(data),
                        "member_sha256": hashlib.sha256(data).hexdigest(),
                    }
                except Exception as exc:
                    results[profile] = {
                        "available": False,
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                finally:
                    if tmp_profile.exists():
                        tmp_profile.unlink()
        ok_count = sum(1 for r in results.values() if r.get("available"))
        return {
            "source": "ctpa",
            "archive_ok": True,
            "archive_evidence": archive_ev,
            "profiles": results,
            "ok_count": ok_count,
            "total_profiles": len(profiles),
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }
    except Exception as exc:
        return {
            "source": "ctpa",
            "archive_ok": False,
            "archive_error": f"{type(exc).__name__}: {str(exc)[:260]}",
            "profiles": {p: {"available": False, "reason": "archive download failed"} for p in profiles},
            "ok_count": 0,
            "total_profiles": len(profiles),
            "checked_at_utc": _now_utc(),
            "elapsed_s": round(time.time() - t0, 2),
        }


STATUS_ZH = {
    "accessible": "实际可访问",
    "accessible_primary": "实际可访问（首选源）",
    "accessible_fallback": "实际可访问（后备源）",
    "accessible_local": "实际可访问（本地文件）",
    "accessible_limited": "可访问但容量有限",
    "metadata_only": "仅有元数据（无可用文件/超限/容量不足）",
    "failed": "当前失败（接口/网络/探测失败）",
}


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    entries, info = load_catalog()
    profiles = [ctpa_profile_for(e["name"]) for e in entries]
    profiles = [p for p in profiles if p]
    workdir = Path(tempfile.mkdtemp(prefix="pulsar_access_probe_"))
    print(f"probe workdir: {workdir}")

    print("checking CTPA archive members ...")
    ctpa_res = _check_ctpa_all(profiles, workdir)
    print(f"CTPA archive_ok={ctpa_res['archive_ok']} profiles={ctpa_res['ok_count']}/{ctpa_res['total_profiles']}")

    print("checking FAST single-pulse file list ...")
    fast_res = _check_fast_all(workdir)
    print(f"FAST ok={fast_res['ok']}")

    nanshan_objects = sorted({
        str(e.get("nanshan_object") or nanshan_object_for(e["name"]))
        for e in entries
        if "nanshan" in (e.get("online_sources") or [])
        and (e.get("nanshan_object") or nanshan_object_for(e["name"]))
    })
    print(f"checking {len(nanshan_objects)} Nanshan objects ...")
    nanshan_res: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_check_nanshan, obj): obj for obj in nanshan_objects}
        for fut in as_completed(futs):
            obj = futs[fut]
            try:
                nanshan_res[obj] = fut.result()
            except Exception as exc:
                nanshan_res[obj] = {
                    "source": "nanshan", "ok": False, "category": "failed",
                    "detail": f"worker error: {type(exc).__name__}: {exc}",
                    "evidence": {"object": obj}, "checked_at_utc": _now_utc(),
                }
    print(f"Nanshan checked: {len(nanshan_res)}")

    # Collect initial primary CSIRO checks (7 entries) plus any fallback CSIRO
    # needed if non-CSIRO primary does not yield a usable result.
    def source_result(entry: dict[str, Any], src: str) -> dict[str, Any] | None:
        if src == "nanshan":
            obj = str(entry.get("nanshan_object") or nanshan_object_for(entry["name"]) or "")
            return nanshan_res.get(obj)
        if src == "ctpa":
            prof = str(entry.get("ctpa_profile") or ctpa_profile_for(entry["name"]) or "")
            member = ctpa_res["profiles"].get(prof)
            if not ctpa_res["archive_ok"]:
                return {
                    "source": "ctpa", "ok": False, "category": "failed",
                    "detail": f"CTPA 归档下载失败：{ctpa_res.get('archive_error')}",
                    "evidence": {"profile": prof}, "checked_at_utc": _now_utc(),
                }
            if member and member.get("available"):
                return {
                    "source": "ctpa", "ok": True, "category": "accessible",
                    "detail": (f"CTPA DR1 归档可访问且含有效轮廓成员 {member.get('member_name')} "
                               f"({_fmt_size(member.get('member_size_bytes'))})；"
                               "处理后积分偏振轮廓、无时间轴"),
                    "evidence": {"profile": prof, **{k: member.get(k) for k in
                                 ("member_name", "member_size_bytes", "member_sha256")},
                                 "archive": ctpa_res.get("archive_evidence")},
                    "checked_at_utc": _now_utc(),
                }
            return {
                "source": "ctpa", "ok": False, "category": "metadata_only",
                "detail": f"CTPA 归档可访问但成员 {prof} 不可用：{member.get('reason') if member else 'not listed'}",
                "evidence": {"profile": prof}, "checked_at_utc": _now_utc(),
            }
        if src == "fast":
            return dict(fast_res)
        return None

    csiro_names: set[str] = set()
    for e in entries:
        if e.get("observation_available") and e.get("source_paths"):
            continue
        srcs = list(e.get("online_sources") or [])
        if not srcs:
            continue
        if srcs[0] == "csiro":
            csiro_names.add(e["name"])
        else:
            r0 = source_result(e, srcs[0])
            if not (r0 and r0.get("ok")):
                for src in srcs[1:]:
                    if src == "csiro":
                        csiro_names.add(e["name"])
                        break
                    rnext = source_result(e, src)
                    if rnext and rnext.get("ok"):
                        break

    print(f"checking {len(csiro_names)} CSIRO pulsars ...")
    csiro_res: dict[str, dict[str, Any]] = {}
    if csiro_names:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {pool.submit(_check_csiro, name): name for name in sorted(csiro_names)}
            for fut in as_completed(futs):
                name = futs[fut]
                try:
                    csiro_res[name] = fut.result()
                except Exception as exc:
                    csiro_res[name] = {
                        "source": "csiro", "ok": False, "category": "failed",
                        "detail": f"worker error: {type(exc).__name__}: {exc}",
                        "evidence": {"pulsar": name}, "checked_at_utc": _now_utc(),
                    }
    print(f"CSIRO checked: {len(csiro_res)}")

    out_entries: list[dict[str, Any]] = []
    for e in entries:
        name = e["name"]
        srcs = list(e.get("online_sources") or [])
        primary = srcs[0] if srcs else ("local" if e.get("observation_available") else None)
        checks: list[dict[str, Any]] = []
        if e.get("observation_available") and e.get("source_paths"):
            lr = _check_local(e)
            checks.append(lr)
            status = "accessible_local" if lr["ok"] else "failed"
            accessible_source = "local" if lr["ok"] else None
            detail = lr["detail"]
        else:
            accessible_source = None
            status = None
            detail = ""
            for src in srcs:
                if src == "csiro":
                    r = csiro_res.get(name)
                    if r is None:
                        # Entry had no CSIRO fallback needed at first pass; but
                        # if it reaches here, probe it now (rare).
                        r = _check_csiro(name)
                        csiro_res[name] = r
                elif src == "ctpa":
                    r = source_result(e, "ctpa")
                elif src in ("nanshan", "fast"):
                    r = source_result(e, src)
                else:
                    r = {"source": src, "ok": False, "category": "failed",
                         "detail": f"unknown source {src!r}", "evidence": {},
                         "checked_at_utc": _now_utc()}
                checks.append(r)
                if r.get("ok"):
                    accessible_source = src
                    if src == primary:
                        status = "accessible_primary"
                    else:
                        status = "accessible_fallback"
                    detail = r["detail"]
                    break
                detail = r["detail"]
            if status is None:
                cats = [c.get("category") for c in checks]
                if "metadata_only" in cats or "accessible_limited" in cats:
                    status = "metadata_only"
                    detail = next(c["detail"] for c in checks
                                  if c.get("category") in ("metadata_only", "accessible_limited"))
                elif "failed" in cats:
                    status = "failed"
                    detail = next(c["detail"] for c in checks if c.get("category") == "failed")
                else:
                    status = "failed"
                    detail = "没有可用的在线来源配置"
        out_entries.append({
            "name": name,
            "primary_source": primary,
            "online_sources": srcs,
            "local_available": bool(e.get("observation_available") and e.get("source_paths")),
            "status": status,
            "status_zh": STATUS_ZH.get(status, status),
            "accessible_source": accessible_source,
            "detail": detail,
            "checks": checks,
        })

    counts: dict[str, int] = {}
    for row in out_entries:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    source_counts: dict[str, int] = {}
    for row in out_entries:
        s = row["accessible_source"] or "none"
        source_counts[s] = source_counts.get(s, 0) + 1
    summary = {
        "catalog_entry_count": len(out_entries),
        "status_counts": counts,
        "accessible_source_counts": source_counts,
        "all_accessible_count": sum(
            1 for r in out_entries if r["status"].startswith("accessible")
        ),
        "not_accessible_count": sum(
            1 for r in out_entries if not r["status"].startswith("accessible")
        ),
    }
    report = {
        "generated_at_utc": _now_utc(),
        "probe_policy": {
            "mode": "read-only metadata/listing queries + tiny HTTP Range probes; no observation files downloaded into project",
            "exception": "CTPA DR1 11.9 MB archive downloaded once to a temporary directory to verify members; deleted with temp dir",
            "csiro_max_size_bytes": MAX_CSIRO_BYTES,
            "nanshan_standard_min_files": 15,
            "nanshan_limited_min_files": NANSHAN_MIN_FILES_FOR_STANDARD,
            "note": "online_sources order reflects catalogue routing preference; fallback checked only when primary was not accessible",
        },
        "catalog_info": info,
        "ctpa_probe": ctpa_res,
        "fast_probe": fast_res,
        "summary": summary,
        "entries": out_entries,
    }
    json_path = OUT_DIR / f"pulsar_online_accessibility_{STAMP}.json"
    csv_path = OUT_DIR / f"pulsar_online_accessibility_{STAMP}.csv"
    md_path = OUT_DIR / f"pulsar_online_accessibility_{STAMP}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([
            "name", "status_zh", "status", "primary_source", "accessible_source",
            "online_sources", "local_available", "detail",
            "checked_sources",
        ])
        for row in out_entries:
            w.writerow([
                row["name"], row["status_zh"], row["status"], row["primary_source"] or "",
                row["accessible_source"] or "", "|".join(row["online_sources"]),
                "yes" if row["local_available"] else "no", row["detail"],
                "; ".join(f"{c['source']}:{c.get('category')}" for c in row["checks"]),
            ])

    lines = []
    lines.append("# 内置脉冲星星表在线可达性检查（只读）")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{report['generated_at_utc']}")
    lines.append(f"- 星表条目总数：**{summary['catalog_entry_count']}**")
    lines.append(f"- 实际可访问：**{summary['all_accessible_count']}**")
    lines.append(f"- 非可访问：**{summary['not_accessible_count']}**")
    lines.append("- 状态计数：" + "，".join(f"{STATUS_ZH.get(k, k)} {v}" for k, v in sorted(counts.items())))
    lines.append("- 可用来源计数：" + "，".join(f"{k} {v}" for k, v in sorted(source_counts.items())))
    lines.append("")
    lines.append("## 探测口径")
    lines.append("")
    lines.append("- 只读元数据/文件清单查询 + 极小 HTTP Range 探针；不把观测文件下载到项目目录。")
    lines.append("- CTPA DR1 的 11.9 MB 归档下载到临时目录一次，用于核对每个目标 `.npz` 成员后可读；结束后删除临时目录。")
    lines.append(f"- CSIRO 以默认 300 MB 上限查找最小 raw PSRFITS 候选并对其 presigned 链接做 Range 探针；不把 presigned 链接写入报告。")
    lines.append("- 仅当首选源不可用时才检查后备源；`online_sources` 中的后备源未被逐一加压测试。")
    lines.append("")
    lines.append("## 非可访问条目")
    lines.append("")
    bad = [r for r in out_entries if not r["status"].startswith("accessible")]
    if not bad:
        lines.append("无。")
    else:
        lines.append("| 脉冲星 | 首选源 | 状态 | 说明 |")
        lines.append("|---|---|---|---|")
        for r in bad:
            d = str(r["detail"]).replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {r['name']} | {r['primary_source']} | {r['status_zh']} | {d} |")
    lines.append("")
    lines.append("## 全部逐颗清单")
    lines.append("")
    lines.append("| 脉冲星 | 首选源 | 可用来源 | 状态 | 说明 |")
    lines.append("|---|---|---|---|---|")
    for r in out_entries:
        d = str(r["detail"]).replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {r['name']} | {r['primary_source'] or 'local'} | "
                     f"{r['accessible_source'] or '-'} | {r['status_zh']} | {d} |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("WROTE", json_path)
    print("WROTE", csv_path)
    print("WROTE", md_path)
    print("SUMMARY", json.dumps(summary, ensure_ascii=False))
    # Clean temp workdir (includes 11.9 MB CTPA archive) after report is written.
    try:
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())