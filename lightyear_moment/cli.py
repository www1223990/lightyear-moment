"""Command line interface for lightyear_moment / 光年一瞬 (v1.0.0)."""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import __version__
from .config import (
    PROJECT_ROOT, PROTECTED_ARTIFACTS, REPORTS_DIR, OUTPUTS_DIR, SECONDS_PER_DAY,
    DEFAULT_QUANTIZATION_MODE, MOD16_OUTPUT_MODES, QUANTIZATION_MODES,
    ensure_output_writable,
)
from .sources import open_source
from .sources.base import SourceError, mjd_to_iso, sha256_file
from .timeaxis.slicer import (
    SliceError, SliceSpec, slice_source, estimate_raw_samples_for_digits,
)
from .pipeline import GenerateError, generate_entropy, _resolve_source_paths, protected_hashes
from .sources.merge import FusionError
from .validators.decimal_validator import DecimalValidationError, run_decimal_validation
from .anchor import AnchorError, load_catalog, run_anniversary
from .final_summary import build_final_summary
from .sources.registry import (
    SourceRegistryError, SourceAccessError, SourceChecksumError,
    default_cache_dir, download_source, get_source_spec, list_sources, verify_source_file,
)
from .configfile import (
    ConfigError, config_cache_dir, load_config, resolve_config_path, run_batch,
)
from .automation import JobError, run_job
from .multisource import (
    InsufficientSourceData, OutOfOrderIngestError, SourceUnavailableError,
    SOURCE_NAMES, generate_from_source, source_catalog,
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _print_source(md) -> None:
    print("=" * 78)
    print(f"SOURCE: {md.path}")
    print(f"  adapter / format      : {md.adapter} / {md.format} (v{md.format_version})")
    print(f"  source_id             : {md.source_id}")
    print(f"  sha256                : {md.sha256}")
    print(f"  filesize_bytes        : {md.filesize_bytes:,}")
    print(f"  telescope / target    : {md.telescope} / {md.target}")
    print(f"  project / backend     : {md.project} / {md.backend}")
    print(f"  obs_mode              : {md.obs_mode}")
    print(f"  coverage (UTC)        : {md.start_utc}  ..  {md.end_utc}")
    print(f"  coverage (MJD)        : {md.start_mjd:.8f}  ..  {md.end_mjd:.8f}  (duration {md.duration_seconds:.3f} s)")
    print(f"  blocks/subints        : {md.n_blocks}")
    print(f"  channels / pols / bins: {md.channels} / {md.pols} / {md.phase_bins}")
    print(f"  samples_per_block     : {md.samples_per_block:,}")
    print(f"  sample dtype / endian : {md.sample_dtype} / {md.byte_order}")
    print(f"  payload bytes/block   : {md.payload_bytes_per_block:,}")
    print(f"  DATA column offset    : {md.data_column_offset_bytes} bytes (within BINTABLE row)")
    print(f"  sliceable time range  : {md.start_utc} .. {md.end_utc}")
    if md.extra.get("subint_extensions"):
        for e in md.extra["subint_extensions"]:
            print(f"    SUBINT ext: header@{e['header_offset']} data@{e['header_end_offset']} "
                  f"NAXIS1={e['naxis1_bytes']} NAXIS2={e['naxis2_rows']} TDIM={e['tdim']} "
                  f"dtype={e['dtype']} ({e['byte_order']})")
    print(f"  blocks ({len(md.blocks)}):")
    for b in md.blocks[:12]:
        extra = b.extra or {}
        print(f"    [{b.index}] {b.start_utc} .. {b.end_utc}  dur={b.nominal_duration_seconds:.4f}s "
              f"n_samples={b.n_samples:,} TSUBINT={extra.get('tsubint_seconds')} OFFS_SUB={extra.get('offs_sub_seconds')}")
    if len(md.blocks) > 12:
        print(f"    ... ({len(md.blocks) - 12} more blocks)")
    print("=" * 78)


def _protected_hashes() -> dict:
    out = {}
    for rel, expected in PROTECTED_ARTIFACTS.items():
        p = PROJECT_ROOT / rel
        actual = sha256_file(str(p)) if p.exists() else None
        out[rel] = {
            "expected_sha256": expected,
            "actual_sha256": actual,
            "unchanged": bool(actual == expected),
        }
    return out


# ---------------------------------------------------------------------------
# subcommands
# ---------------------------------------------------------------------------
def cmd_inspect_sources(args) -> int:
    ok = True
    payload = []
    for p in args.sources:
        try:
            src = open_source(p)
            md = src.inspect()
            if args.json:
                payload.append(md.to_dict())
            else:
                _print_source(md)
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"ERROR inspecting {p}: {type(exc).__name__}: {exc}", file=sys.stderr)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0 if ok else 1


def _run_slice_test(label: str, adapter, spec: SliceSpec) -> dict:
    """Run one slice, return summary with the raw payload excluded."""
    res = slice_source(adapter, spec)
    s = dict(res.summary)
    s["label"] = label
    # sanity info about raw data (statistics only, no content leakage concerns for report)
    arr = res.chunk.data
    s["raw_array_shape"] = [int(x) for x in arr.shape]
    s["raw_array_dtype"] = str(arr.dtype)
    s["raw_data_min"] = int(np.min(arr))
    s["raw_data_max"] = int(np.max(arr))
    return s


def cmd_slice_test(args) -> int:
    primary_path = args.source
    extra_sources = args.extra_source or []
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = args.output or str(REPORTS_DIR / f"stage1_sources_{stamp}.json")
    if not os.path.isabs(out_path):
        out_path = str(Path(out_path))
    try:
        ensure_output_writable(out_path, force=getattr(args, "force", False), label="stage1 report")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    before_protected = _protected_hashes()

    primary = open_source(primary_path)
    md = primary.inspect()
    print(f"Primary raw source: {md.path}")
    print(f"  target={md.target} telescope={md.telescope} project={md.project} "
          f"coverage={md.start_utc}..{md.end_utc} ({md.duration_seconds:.3f}s)")
    _print_source(md)

    inspections = [md.to_dict()]
    extra_infos = []
    for ep in extra_sources:
        try:
            src = open_source(ep)
            emd = src.inspect()
            inspections.append(emd.to_dict())
            provenance = None
            prov_path = os.fspath(ep) + ".provenance.json"
            if os.path.exists(prov_path):
                with open(prov_path, "r", encoding="utf-8") as pf:
                    provenance = json.load(pf)
            extra_infos.append({
                "path": emd.path, "source_id": emd.source_id, "target": emd.target,
                "telescope": emd.telescope, "project": emd.project,
                "start_utc": emd.start_utc, "end_utc": emd.end_utc,
                "duration_seconds": round(emd.duration_seconds, 3),
                "sha256": emd.sha256, "n_blocks": emd.n_blocks,
                "channels": emd.channels, "pols": emd.pols, "phase_bins": emd.phase_bins,
                "status": "parsed_ok",
                "dap_provenance": provenance,
                "multi_source_note": "independent real observation of a different pulsar (not a shard of the primary file)",
            })
            print(f"Extra raw source parsed: {emd.path} target={emd.target} "
                  f"coverage={emd.start_utc}..{emd.end_utc}")
        except Exception as exc:  # noqa: BLE001
            extra_infos.append({"path": os.path.abspath(ep), "status": "parse_failed",
                                "error": f"{type(exc).__name__}: {exc}"})
            print(f"WARNING extra source failed: {ep}: {exc}", file=sys.stderr)

    # -------- choose test timestamps inside real coverage (works for any source) --------
    span_s = md.duration_seconds
    start_offset_s = min(max(span_s * 0.08, 1.0), max(span_s * 0.5, 0.5))
    start_mjd = md.start_mjd + start_offset_s / SECONDS_PER_DAY
    start_iso = mjd_to_iso(start_mjd)
    end_mjd = min(md.start_mjd + min(start_offset_s + 45.0, span_s * 0.72) / SECONDS_PER_DAY, md.end_mjd)
    end_iso = mjd_to_iso(end_mjd)

    slice_tests = {}
    # 1) start_time + end_time
    spec_time = SliceSpec(start_time=start_iso, end_time=end_iso)
    slice_tests["time_window"] = _run_slice_test("start_time + end_time", primary, spec_time)
    print(f"[slice-test] time_window {start_iso} .. {end_iso} -> blocks "
          f"{slice_tests['time_window']['block_indices']} samples={slice_tests['time_window']['n_raw_samples']}")

    # 2) data_length (samples)
    spec_len = SliceSpec(start_time=md.start_mjd, data_length=131072, data_length_unit="samples")
    slice_tests["data_length"] = _run_slice_test("data_length=131072 samples", primary, spec_len)
    print(f"[slice-test] data_length -> blocks {slice_tests['data_length']['block_indices']} "
          f"samples={slice_tests['data_length']['n_raw_samples']}")

    # 3) duration_seconds
    spec_dur = SliceSpec(start_time=start_iso, duration_seconds=35.0)
    slice_tests["duration_seconds"] = _run_slice_test("duration_seconds=35", primary, spec_dur)
    print(f"[slice-test] duration_seconds=35 -> blocks {slice_tests['duration_seconds']['block_indices']} "
          f"samples={slice_tests['duration_seconds']['n_raw_samples']}")

    # 4) output_digits reverse estimate
    spec_digits = SliceSpec(start_time=md.start_mjd, output_digits=100000)
    slice_tests["output_digits_100000"] = _run_slice_test("output_digits=100000 (reverse length)", primary, spec_digits)
    print(f"[slice-test] output_digits=100000 -> estimated raw samples "
          f"{slice_tests['output_digits_100000']['estimated_raw_samples']} "
          f"selected={slice_tests['output_digits_100000']['n_raw_samples']} "
          f"blocks={slice_tests['output_digits_100000']['block_indices']}")

    # 5) negative checks: out-of-coverage must error; allow_phase_extrapolation must flag
    far_future = "2035-01-01T00:00:00Z"
    neg = {}
    try:
        slice_source(primary, SliceSpec(start_time=far_future, duration_seconds=10.0))
        neg["out_of_coverage_without_flag"] = {"raised": False, "error": None}
    except SliceError as exc:
        neg["out_of_coverage_without_flag"] = {"raised": True, "error": str(exc)}
        print(f"[negative-check] out-of-coverage raised SliceError as required: {exc}")
    try:
        res_ex = slice_source(primary, SliceSpec(start_time=far_future, duration_seconds=10.0,
                                                 allow_phase_extrapolation=True))
        neg["out_of_coverage_with_flag"] = {
            "raised": False,
            "phase_extrapolated": res_ex.summary["phase_extrapolated"],
            "actual_start_utc": res_ex.summary["actual_start_utc"],
            "actual_end_utc": res_ex.summary["actual_end_utc"],
            "n_raw_samples": res_ex.summary["n_raw_samples"],
            "extrapolation_note": res_ex.summary["extrapolation_note"],
        }
        print(f"[negative-check] allow_phase_extrapolation=True -> phase_extrapolated="
              f"{res_ex.summary['phase_extrapolated']} actual={res_ex.summary['actual_start_utc']}.."
              f"{res_ex.summary['actual_end_utc']} (clipped to real coverage, clearly flagged)")
    except SliceError as exc:
        neg["out_of_coverage_with_flag"] = {"raised": True, "error": str(exc)}

    # -------- adapter support / parser paths --------
    adapter_support = {
        "psrfits": {"status": "implemented_full_parser", "magic": "FITSTYPE='PSRFITS', SIMPLE=T, .rf/.fits",
                     "payload": "SUBINT BINTABLE DATA column, big-endian int16, TDIM-based reshape"},
        "fil": {"status": "implemented_header_parser_and_8/16/32bit_reader",
                "magic": "HEADER_START ... HEADER_END", "packed_1_2_4bit": "recognised, decoding not implemented"},
        "sigmf": {"status": "implemented_stdlib_json_parser",
                  "magic": ".sigmf-meta JSON global.datatype + .sigmf-data", "external_sigmf_package_required": False},
    }

    after_protected = _protected_hashes()
    report = {
        "stage": "stage1_sources",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "primary_source": md.to_dict(),
        "sources_inspected": inspections,
        "extra_sources": extra_infos,
        "slice_tests": slice_tests,
        "negative_checks": neg,
        "adapter_support": adapter_support,
        "time_slicing_rules": {
            "end_condition_priority": "mutually exclusive: only one of end_time / data_length / duration_seconds / output_digits",
            "default_start": "earliest available coverage",
            "default_end": "latest available coverage",
            "time_granularity_note": "PSRFITS fold-mode is sliced at SUBINT blocks (whole blocks overlapping the window are included); partial last block by sample count marks time_end_approximate=true",
            "out_of_coverage": "raises SliceError with coverage range; allow_phase_extrapolation=True clips to real data and sets phase_extrapolated=true",
        },
        "protected_artifacts": {
            "checked_before": before_protected,
            "checked_after": after_protected,
            "all_unchanged": bool(all(v["unchanged"] for v in after_protected.values())),
        },
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    print(f"\nWrote stage1 report: {out_path}")
    print(f"Protected artifacts unchanged: {report['protected_artifacts']['all_unchanged']}")
    for rel, info in after_protected.items():
        print(f"  {rel}: {info['actual_sha256']} unchanged={info['unchanged']}")
    return 0


def cmd_slice(args) -> int:
    src = open_source(args.source)
    spec = SliceSpec(
        start_time=args.start_time, end_time=args.end_time,
        data_length=args.data_length, data_length_unit=args.unit,
        duration_seconds=args.duration_seconds, output_digits=args.output_digits,
        allow_phase_extrapolation=args.allow_phase_extrapolation,
    )
    try:
        res = slice_source(src, spec)
    except (SliceError, SourceError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    out = dict(res.summary)
    out["raw_array_shape"] = [int(x) for x in res.chunk.data.shape]
    out["raw_array_dtype"] = str(res.chunk.data.dtype)
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    return 0


def _str2bool(v):
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "1", "yes", "y", "on"):
        return True
    if s in ("false", "0", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError("expected true|false")


def _print_generate_summary(rep: dict) -> None:
    out = rep["output"]
    print("=" * 78)
    print(f"GENERATE  stage2  expand_mode={rep['expand_mode']}  format={out['format']}  count={out['count']}")
    print(f"  output file : {out['path']}")
    print(f"  output sha256: {out['sha256']}")
    print(f"  layout      : {out['layout']}")
    print("-" * 78)
    print("INPUT SOURCES")
    for s, u in zip(rep["input_sources"], rep["fusion"]["source_usage"]):
        w = s.get("actual_sliced_window", {})
        print(f"  [{s['source_entry_id']}] {s['target']} ({s['telescope']}) {os.path.basename(s['path'])}")
        print(f"      sha256={s['sha256']}")
        print(f"      actual window: {w.get('start_utc')} .. {w.get('end_utc')}  blocks={w.get('block_indices')}")
        print(f"      used={u['used']} blocks_used={u['blocks_used']} bytes_used={u['bytes_used_in_fused_stream']}")
        print(f"      authenticity={s['authenticity']['classification']}")
    print("-" * 78)
    print("PURIFICATION")
    for pr in rep["purification"]["per_source"]:
        st = pr["stats"]
        print(f"  {pr['source_entry_id']} {pr['source_target']}: raw_samples={st['raw_payload_samples']:,} "
              f"kept={st['kept_samples']:,} outliers={st['outliers_removed']:,} "
              f"outlier_fraction={st['outlier_fraction']:.6f} usable_bytes={pr['purified_usable_bytes']:,} "
              f"reserved={pr['bytes_reserved_for_fusion']:,}")
    refill_any = any(r.get("dynamic_refill_triggered") for r in rep["dynamic_refill"]["per_source"])
    print(f"  dynamic_refill_triggered={refill_any}")
    for r in rep["dynamic_refill"]["per_source"]:
        if r.get("attempts"):
            print(f"    {r['source_entry_id']}: attempts={len(r['attempts'])} "
                  f"initial_raw_samples={r['initial_estimated_raw_samples']} -> final={r['final_raw_samples']}")
    print("-" * 78)
    fus = rep["fusion"]
    print(f"FUSION mode={fus['mode']} block_size={fus['block_size_bytes']} "
          f"fused_bytes={fus['summary']['fused_bytes_length']:,} "
          f"provenance_blocks={fus['summary']['provenance_block_count']} "
          f"all_sources_used={fus['summary']['all_sources_used']}")
    for u in fus["source_usage"]:
        print(f"  source {u['source_entry_id']} {u['source_id']}: used={u['used']} "
              f"bytes_used={u['bytes_used_in_fused_stream']:,} sha256={u['source_file_sha256']}")
    if fus["mode"] == "hash_mix":
        print(f"  domain_label={fus['summary']['hash_mix_domain_label']}")
    print("-" * 78)
    wi = rep["whitening"]["info"]
    print(f"WHITENING expand_mode={rep['expand_mode']}")
    print(f"  method: {wi.get('algorithm')}")
    print(f"  hash_blocks={wi.get('hash_blocks')} output_bytes={wi.get('output_bytes')} "
          f"raw_bytes_consumed={wi.get('raw_bytes_consumed', 'n/a')} "
          f"physical_entropy_bytes={wi.get('physical_entropy_bytes', 'n/a')}")
    print(f"  salt: {rep['whitening']['salt_handling']}")
    print(f"  note: {rep['whitening']['expand_mode_note']}")
    print("-" * 78)
    rs = rep["rejection_sampling"]
    print(f"REJECTION SAMPLING: {rs.get('mapping')} alphabet={rs['alphabet_size']} "
          f"bytes_consumed={rs['bytes_consumed']} discarded={rs['bytes_discarded']} "
          f"take_from_index={rs['take_from_index']} ({rs['take_index_base']})")
    if out["format"] == "decimal":
        print(f"  preserve_leading_zeros={out['preserve_leading_zeros']} "
              f"leading_zero_rejections={rs.get('leading_zero_rejections')}")
    st = out["statistics"]
    print(f"  frequencies ({st['categories']} categories): {st['frequencies']}")
    cs = st["chi_square"]
    print(f"  chi-square: statistic={cs['statistic']:.6f} df={cs['df']} p={cs['p_value']} "
          f"critical_0.05={cs['critical_value_alpha_0.05']} pass={cs['pass_at_0.05']}")
    if out.get("extracted_values") is not None:
        print(f"  extracted values ({len(out['extracted_values'])}): {''.join(str(v) for v in out['extracted_values'])}")
    print(f"  preview first 32: {out['preview_first_32']}")
    print("-" * 78)
    pa = rep["protected_artifacts"]
    print(f"PROTECTED artifact SHA-256 unchanged: {pa['all_unchanged']}")
    for rel, info in pa["checked_after"].items():
        print(f"  {rel}: {info['actual_sha256']} unchanged={info['unchanged']}")
    print("=" * 78)


def _apply_generate_config(args) -> tuple[dict, Optional[str]]:
    cfg: dict = {}
    cfg_path = getattr(args, "config", None)
    if cfg_path:
        cfg = load_config(cfg_path)
        if args.streaming == "auto" and "streaming" in cfg:
            args.streaming = cfg["streaming"]
        if args.streaming_threshold_mb == 64.0 and "streaming_threshold_mb" in cfg:
            args.streaming_threshold_mb = float(cfg["streaming_threshold_mb"])
        if args.stream_chunk_rows == 32 and "stream_chunk_rows" in cfg:
            args.stream_chunk_rows = int(cfg["stream_chunk_rows"])
        if args.mad_k == 4.0 and "mad_k" in cfg:
            args.mad_k = float(cfg["mad_k"])
        if args.merge_mode == "sequential" and "merge_mode" in cfg:
            args.merge_mode = cfg["merge_mode"]
        if args.expand_mode == "direct_extract" and "expand_mode" in cfg:
            args.expand_mode = cfg["expand_mode"]
        if args.out_format == "decimal" and "format" in cfg:
            args.out_format = cfg["format"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if args.out is None:
        od = resolve_config_path(cfg, None, "output_dir")
        if od:
            args.out = str(Path(od) / f"stage2_{args.out_format}_{stamp}.txt")
    if args.report is None:
        rd = resolve_config_path(cfg, None, "report_dir")
        if rd:
            args.report = str(Path(rd) / f"stage2_{args.out_format}_{stamp}.json")
    return cfg, cfg_path


def cmd_generate(args) -> int:
    try:
        _apply_generate_config(args)
        paths = _resolve_source_paths(args.sources, args.source_dir)
        rep = generate_entropy(
            paths,
            out_path=args.out,
            report_path=args.report,
            merge_mode=args.merge_mode,
            merge_block_size=args.merge_block_size,
            start_time=args.start_time,
            end_time=args.end_time,
            data_length=args.data_length,
            data_length_unit=args.data_length_unit,
            duration_seconds=args.duration_seconds,
            output_digits=args.output_digits,
            out_format=args.out_format,
            range_min=args.range_min,
            range_max=args.range_max,
            preserve_leading_zeros=args.preserve_leading_zeros,
            expand_mode=args.expand_mode,
            take_from_index=args.take_from_index,
            take_count=args.take_count,
            layout=args.layout,
            mad_k=args.mad_k,
            allow_phase_extrapolation=args.allow_phase_extrapolation,
            allow_protected_overwrite=getattr(args, "force", False),
            streaming=getattr(args, "streaming", "auto"),
            streaming_threshold_bytes=int(getattr(args, "streaming_threshold_mb", 64.0) * 1024 * 1024),
            stream_chunk_rows=getattr(args, "stream_chunk_rows", 32),
        )
    except (GenerateError, SliceError, SourceError, ValueError, FusionError, ConfigError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    _print_generate_summary(rep)
    return 0


def cmd_batch(args) -> int:
    cfg_path = getattr(args, "config", None)
    if not cfg_path:
        print("ERROR: batch requires --config PATH", file=sys.stderr)
        return 2
    try:
        summary = run_batch(cfg_path, resume=bool(getattr(args, "resume", False)))
    except (ConfigError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "json", False):
        print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    else:
        print("=" * 78)
        print(f"BATCH QUEUE  config={summary['batch_config']}")
        for r in summary["results"]:
            if r["status"] == "error":
                print(f"  [ERROR] {r['name']}: {r['error']}")
            else:
                print(f"  [{r['status']}] {r['name']} -> {r['out']}  sha256={r['output_sha256']}")
        print(f"  jobs_total={summary['jobs_total']} ok={summary['jobs_ok']} failed={summary['jobs_failed']}")
        print(f"  state_cache={summary['state_cache_path']}")
        print("=" * 78)
    return 0 if summary["all_ok"] else 1


# ---------------------------------------------------------------------------
# stage-3 subcommands
# ---------------------------------------------------------------------------
def cmd_validate_decimal(args) -> int:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = args.report or str(REPORTS_DIR / f"decimal_validation_{stamp}.json")
    csv_dir = args.csv_dir or str(REPORTS_DIR / f"decimal_validation_{stamp}_csv")
    try:
        rep = run_decimal_validation(
            args.pulsar_digits,
            control_path=args.control_digits,
            report_path=report_path,
            csv_dir=csv_dir,
            control_count=args.control_count,
            regenerate_control=args.regenerate_control,
            alpha=args.alpha,
            n_segments=args.segments,
            max_lag=args.max_lag,
            allow_protected_overwrite=getattr(args, "force", False),
        )
    except (DecimalValidationError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    kr = rep["key_results"]
    print("=" * 78)
    print("DECIMAL VALIDATION (stage 3)")
    print(f"  pulsar digits: n={kr['pulsar_n']}  path={rep['inputs']['pulsar']['path']}")
    print(f"    chi2 df=9   statistic={kr['pulsar_chi2_statistic']:.6f}  p={kr['pulsar_chi2_p_value']}  "
          f"critical(0.05)={kr['pulsar_chi2_critical_alpha_0.05']:.6f}")
    print(f"    2-gram df=99 statistic={kr['pulsar_bigram_statistic']:.6f}  p={kr['pulsar_bigram_p_value']}  "
          f"critical(0.05)={kr['pulsar_bigram_critical_alpha_0.05']:.6f}  min_row_p={kr['pulsar_bigram_min_row_p_value']}")
    print(f"    3-gram run={kr['pulsar_trigram_run']}  reason={kr['pulsar_trigram_reason']}")
    print(f"    segments any_exceed_bonferroni={kr['pulsar_segment_any_exceed_bonferroni']}  "
          f"bonf_alpha={kr['pulsar_segment_bonferroni_alpha']}  critical={kr['pulsar_segment_bonferroni_critical']}  "
          f"mean_trend_p={kr['pulsar_segment_mean_trend_p_value']}")
    print(f"    gap worst_p={kr['pulsar_gap_worst_p_value']} digit={kr['pulsar_gap_worst_digit']}  "
          f"pass={kr['pulsar_gap_pass_at_0.05']}")
    print(f"    Ljung-Box p={kr['pulsar_ljung_box_p_value']}  runs p={kr['pulsar_runs_p_value']}")
    print("-" * 78)
    print("CONTROL (independent os.urandom) & TWO-SAMPLE COMPARISON")
    print(f"    control chi2 p={kr['control_chi2_p_value']}  2gram p={kr['control_bigram_p_value']}  "
          f"gap worst p={kr['control_gap_worst_p_value']}")
    print(f"    2x10 contingency chi2={kr['comparison_contingency_chi2_statistic']:.6f} "
          f"p={kr['comparison_contingency_2x10_p_value']}")
    print(f"    KS statistic={kr['comparison_ks_statistic']:.6f}  p={kr['comparison_ks_p_value']}")
    print(f"    2-gram between groups chi2={kr['comparison_bigram_between_statistic']:.6f} "
          f"df={kr['comparison_bigram_between_df']} p={kr['comparison_bigram_between_p_value']}")
    print(f"    indistinguishable_at_alpha_0.05={rep['two_sample_comparison']['indistinguishable_at_alpha_0.05']}")
    print(f"    conclusion: {rep['conclusion']['statement']}")
    print("-" * 78)
    print(f"  report: {rep['_written_files']['report']} sha256={rep['_written_files']['report_sha256']}")
    for k in ("control_sequence", "csv_2gram", "csv_segments", "csv_gaps"):
        info = rep["output_files"][k]
        print(f"  {k}: {info['path']} sha256={info['sha256']}")
    print(f"  protected_artifacts.all_unchanged={rep['protected_artifacts']['all_unchanged']}")
    print("=" * 78)
    return 0


def cmd_catalog(args) -> int:
    try:
        entries, info = load_catalog(args.catalog)
    except (AnchorError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    rows = [{
        "name": e["name"],
        "ra_j2000": e["ra_j2000"],
        "dec_j2000": e["dec_j2000"],
        "spin_period_ms": e.get("spin_period_ms"),
        "observation_available": bool(e.get("source_paths")),
        "catalog_only": not bool(e.get("source_paths")),
        "source_paths": list(e.get("source_paths", [])),
        "coordinate_source": e.get("coordinate_source"),
        "source_note": e.get("source_note"),
    } for e in entries]
    if args.json:
        payload = {
            "catalog": {k: v for k, v in info.items() if k != "entries"},
            "entries": rows,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
        return 0
    print("=" * 78)
    print(f"PULSAR CATALOG  mode={info.get('mode')}  entries={len(rows)}")
    for e in rows:
        p = f"{e['spin_period_ms']:.6f}" if e.get("spin_period_ms") is not None else "n/a"
        tag = "local-real-file" if e["observation_available"] else "catalog-only"
        print(f"  {e['name']:<14} RA {e['ra_j2000']:<16} Dec {e['dec_j2000']:<18} P0={p:>12} ms  [{tag}]")
    print("-" * 78)
    print("Only entries tagged local-real-file can be used as entropy sources; catalog-only entries are sky-ranking references only.")
    print("=" * 78)
    return 0


def cmd_acquire(args) -> int:
    if getattr(args, "config", None) and args.cache_dir is None:
        try:
            cfg = load_config(args.config)
            if cfg.get("cache_dir"):
                args.cache_dir = str(config_cache_dir(cfg))
        except ConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    if args.list:
        rows = []
        for spec in list_sources():
            local_path = (PROJECT_ROOT / spec["relpath"]).resolve()
            ok, detail = verify_source_file(local_path, spec)
            cache_path = Path(args.cache_dir).expanduser().resolve() if args.cache_dir else default_cache_dir()
            cache_ok, _ = verify_source_file(cache_path / "downloads" / spec["filename"], spec)
            rows.append({
                "id": spec["id"], "filename": spec["filename"], "target": spec["target"],
                "size_bytes": spec["size_bytes"], "sha256": spec["sha256"],
                "relpath": spec["relpath"], "local_verified": ok, "cache_verified": cache_ok,
                "landing_url": spec.get("landing_url"), "search_url": spec.get("search_url"),
                "attribution": spec.get("attribution"),
            })
        if args.json:
            print(json.dumps({"cache_dir": str(args.cache_dir or default_cache_dir()), "sources": rows},
                             indent=2, ensure_ascii=False))
        else:
            print("=" * 78)
            print("REGISTERED REAL OBSERVATION SOURCES")
            for r in rows:
                print(f"  [{r['id']}] {r['target']}  {r['filename']}  {r['size_bytes']} bytes")
                print(f"      sha256={r['sha256']}")
                print(f"      repo path: {r['relpath']}  local_verified={r['local_verified']}  cache_verified={r['cache_verified']}")
                print(f"      landing: {r['landing_url']}")
            print("=" * 78)
        return 0

    targets = ["primary", "extra"] if args.target == "all" else [args.target]
    results = []
    failed = False
    for name in targets:
        spec = get_source_spec(name)
        try:
            if args.offline:
                local_path = (PROJECT_ROOT / spec["relpath"]).resolve()
                ok, detail = verify_source_file(local_path, spec)
                cache_dir = Path(args.cache_dir).expanduser().resolve() if args.cache_dir else default_cache_dir()
                cache_path = cache_dir / "downloads" / spec["filename"]
                if not ok:
                    cok, cdetail = verify_source_file(cache_path, spec)
                    if cok:
                        if args.install:
                            from .sources.registry import _install_verified_file
                            installed = _install_verified_file(cache_path, local_path)
                            ok, detail = verify_source_file(installed, spec)
                        else:
                            ok, detail = cok, cdetail
                if not ok:
                    raise SourceRegistryError(
                        f"[{name}] no verified local/cache copy for {spec['filename']}; "
                        f"cache={cache_path}, repo={local_path}. Re-run without --offline or follow manual fallback: "
                        f"{spec.get('manual_help')}")
                res = {"target": name, "filename": spec["filename"], "status": "offline_verified",
                       "path": detail["path"], "verified": True, "detail": detail,
                       "attribution": spec.get("attribution")}
            else:
                res = download_source(
                    spec, cache_dir=args.cache_dir, url=args.url if len(targets) == 1 else None,
                    search_url=args.search_url if len(targets) == 1 else None,
                    install=args.install, retries=args.retries, timeout=args.timeout,
                    resume=not args.no_resume,
                )
            results.append(res)
        except (SourceRegistryError, SourceChecksumError, SourceAccessError) as exc:
            failed = True
            results.append({"target": name, "filename": spec["filename"], "status": "error",
                            "error": str(exc), "verified": False})
    if args.json:
        print(json.dumps({"results": results}, indent=2, ensure_ascii=False))
    else:
        for res in results:
            if res.get("status") == "error":
                print(f"ERROR [{res['target']}]: {res['error']}", file=sys.stderr)
            else:
                print(f"[{res['target']}] {res['status']}: {res['path']}")
                if res.get("verified"):
                    print(f"  verified: size/SHA-256 OK ({res['filename']})")
                if res.get("attribution"):
                    print(f"  attribution: {res['attribution']}")
    return 1 if failed else 0


def cmd_anniversary(args) -> int:
    try:
        rep = run_anniversary(
            args.anchor_time,
            args.anchor_lat,
            args.anchor_lon,
            start_index=args.start_index,
            take_count=args.take_count,
            digit_mode=args.digit_mode,
            allow_phase_extrapolation=args.allow_phase_extrapolation,
            out_path=args.out,
            report_path=args.report,
            catalog_path=args.catalog,
            allow_protected_overwrite=getattr(args, "force", False),
        )
    except (AnchorError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    # Concise stdout: only the requested digits (details are in the JSON report).
    print(rep["generation"]["digits"])
    return 0


def cmd_multisource(args) -> int:
    """Unified persistent-state multi-source generation (fifth-stage integration)."""
    if getattr(args, "list_sources", False):
        rows = source_catalog(data_root=args.data_root, nmdb_mode=args.nmdb_mode,
                              icecube_max_events=args.icecube_max_events)
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0
    if not args.source:
        print(f"ERROR: --source is required (choose from: {', '.join(SOURCE_NAMES)})", file=sys.stderr)
        return 2
    if not args.start or not args.end:
        print("ERROR: --start and --end are required (ISO-8601 UTC timestamps)", file=sys.stderr)
        return 2
    count = 0 if args.ingest_only else int(args.count)
    try:
        if args.out:
            ensure_output_writable(args.out, force=getattr(args, "force", False), label="output")
        if args.report:
            ensure_output_writable(args.report, force=getattr(args, "force", False), label="report")
        result = generate_from_source(
            args.source, args.start, args.end, count,
            state_dir=args.state_dir, data_root=args.data_root,
            nmdb_mode=args.nmdb_mode, icecube_max_events=args.icecube_max_events,
            out_format=args.out_format, range_min=args.range_min,
            range_max=args.range_max,
            online=bool(getattr(args, "online", False)),
            online_cache_dir=getattr(args, "online_cache_dir", None),
            online_timeout=float(getattr(args, "online_timeout", 20.0)),
            online_retries=int(getattr(args, "online_retries", 2)),
        )
    except InsufficientSourceData as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print(json.dumps({"error": "insufficient_source_data", "details": exc.details},
                         ensure_ascii=False, indent=2, default=str), file=sys.stderr)
        return 2
    except (OutOfOrderIngestError, SourceUnavailableError, ValueError, OSError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.out and count > 0:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(result["text"], encoding="utf-8")
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                                     encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, default=str))
    else:
        print(f"source                : {result['source']} (tier {result['source_tier']}, {result['source_class']})")
        print(f"window (UTC)          : {result['start_time_utc']} .. {result['end_time_utc']}")
        print(f"data mode             : {result.get('data_mode') or result.get('source_meta', {}).get('data_mode')}")
        if result.get("source_meta", {}).get("online_fetch"):
            of = result["source_meta"]["online_fetch"]
            print(f"online snapshot       : {of.get('source_url')} | fetched={of.get('fetched_at_utc')} | "
                  f"latest={of.get('latest_observation_utc')} | raw_sha256={of.get('raw_sha256')}")
        print(f"new real observations : {result['new_timestamps_count']} "
              f"(duplicates skipped={result['duplicates_skipped_in_window']})")
        print(f"blocks hashed / hashB : {result['blocks_hashed_this_call']} / {result['hash_output_bytes_this_call']}")
        print(f"counter               : {result['counter_start']} -> {result['counter_end_exclusive']}")
        print(f"output format         : {result.get('out_format', 'dice')}")
        print(f"output values         : {result['digits_generated']}")
        if count > 0:
            print(f"output sha256         : {result['output_sha256']}")
            print(result["text"].strip())
        print(f"state file            : {result['state_file']}")
    return 0


def cmd_final_summary(args) -> int:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = args.report or str(REPORTS_DIR / f"final_summary_{stamp}.json")
    try:
        rep = build_final_summary(
            validation_report=args.validation_report,
            observed_report=args.observed_report,
            phase_report=args.phase_report,
            stage1_report=args.stage1_report,
            out_path=report_path,
            run_tests=not args.skip_tests,
            allow_protected_overwrite=getattr(args, "force", False),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    vk = rep["decimal_validation_key_results"]
    print("=" * 78)
    print("PULSAR ENTROPY STAGE 3 FINAL SUMMARY")
    print(f"  unittest: {rep['unittest_results'].get('status')} "
          f"ran_tests={rep['unittest_results'].get('ran_tests')} "
          f"failures={rep['unittest_results'].get('failures')} errors={rep['unittest_results'].get('errors')}")
    print(f"  pulsar 100k decimal chi2 p={vk['chi2']['p_value']}  "
          f"2-gram p={vk['bigram']['p_value']}  gap worst p={vk['gap']['worst_p_value']}")
    print(f"  pulsar vs urandom indistinguishable_at_alpha_0.05="
          f"{vk['two_sample_comparison']['indistinguishable_at_alpha_0.05']}")
    print(f"  two-sample p: contingency={vk['two_sample_comparison']['contingency_2x10']['p_value']} "
          f"KS={vk['two_sample_comparison']['ks_two_sample']['p_value']} "
          f"2gram_between={vk['two_sample_comparison']['bigram_transition_between']['p_value']}")
    a = rep["anniversary_mode_test_results"]
    print(f"  anniversary observed: {a['observed_window_test']['pulsar']} "
          f"mode={a['observed_window_test']['anchor_mode']} digits={a['observed_window_test']['digits']}")
    print(f"  anniversary strict outside-window: {a['outside_window_strict_default_test']['status']}")
    print(f"  anniversary phase_extrapolated opt-in: {a['phase_extrapolated_opt_in_test']['pulsar']} "
          f"mode={a['phase_extrapolated_opt_in_test']['anchor_mode']} "
          f"observed_waveform_at_anchor={a['phase_extrapolated_opt_in_test']['observed_waveform_at_anchor']} "
          f"digits={a['phase_extrapolated_opt_in_test']['digits']}")
    print("-" * 78)
    print("STAGE-3 OUTPUT FILE SHA-256")
    for rel, info in rep["stage3_output_files_sha256"].items():
        print(f"  {rel}: {info['sha256']}")
    print(f"  {rep['_written_files']['report']}: {rep['_written_files']['report_sha256']}")
    pa = rep["protected_artifacts"]
    print(f"protected_artifacts.all_unchanged={pa['all_unchanged']}")
    print("-" * 78)
    print("DIRECTORY TREE")
    print(rep["directory_tree_text"])
    print("-" * 78)
    print("QUICK RUN EXAMPLES")
    for ex in rep["quick_run_examples"]:
        print(f"  {ex}")
    print("=" * 78)
    return 0


def cmd_run(args) -> int:
    def show_progress(ev: dict) -> None:
        if args.json:
            return
        if not getattr(args, "quiet", False):
            print(f"[{ev.get('percent', 0):3d}%] {ev.get('stage')}: {ev.get('message')}", file=sys.stderr)

    try:
        res = run_job(
            mode=args.mode,
            pulsar=args.pulsar,
            anchor_time=args.anchor_time,
            count=args.count,
            out_format=args.out_format,
            range_min=args.range_min,
            range_max=args.range_max,
            start_index=args.start_index,
            allow_phase_extrapolation=args.allow_phase_extrapolation,
            lat=args.lat,
            lon=args.lon,
            output_dir=args.output_dir,
            cache_dir=args.cache_dir,
            online=not args.offline,
            allow_local_fallback=bool(args.allow_local_fallback),
            source=getattr(args, "source", "auto"),
            max_download_bytes=int(args.max_download_mb * 1024 * 1024),
            retries=args.retries,
            timeout=args.timeout,
            progress=show_progress,
        )
    except (JobError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    else:
        print("=" * 78)
        print("RUN COMPLETED (auto job)")
        print(f"  job folder : {res['job_dir']}")
        print(f"  result     : {res['files']['result']}")
        print(f"  report     : {res['files']['report']}")
        print(f"  provenance : {res['files']['provenance']}")
        print(f"  pulsar     : {res['pulsar'].get('selected')}")
        print(f"  source     : {res['source'].get('filename')} ({res['source'].get('source_status')})")
        h = res.get("honesty", {})
        if h.get("anchor_mode"):
            print(f"  anchor_mode: {h.get('anchor_mode')}  phase_extrapolated={h.get('phase_extrapolated')}")
        print("=" * 78)
    return 0


def cmd_purify_quantize(args) -> int:
    """Purify a PSRFITS payload with an explicitly selected quantization mode."""
    import hashlib
    from .core.purify import purify_payload
    from .sources.psrfits import PSRFITSSource

    src = PSRFITSSource(args.source)
    md = src.inspect()
    if md.adapter != "psrfits":
        print(f"ERROR: purify only supports PSRFITS, got adapter={md.adapter!r}", file=sys.stderr)
        return 2
    if not (md.pols and md.channels and md.phase_bins):
        print("ERROR: PSRFITS metadata missing pols/channels/phase_bins", file=sys.stderr)
        return 2
    try:
        blocks = [src.read_block(i) for i in range(md.n_blocks)]
        data = np.concatenate([np.asarray(b).ravel() for b in blocks])
        block_slices = [
            {"block_index": i, "n_samples_taken": int(np.asarray(b).size)}
            for i, b in enumerate(blocks)
        ]
        pur = purify_payload(
            data, adapter_name="psrfits", pols=md.pols, channels=md.channels,
            phase_bins=md.phase_bins, block_slices=block_slices,
            mad_k=float(args.mad_k), input_sample_dtype=str(md.sample_dtype),
            quantization_mode=args.mode, mod16_output=args.mod16_output,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    raw = bytes(pur["raw_bytes"])
    summary = {
        "source": {
            "path": str(args.source),
            "sha256": md.sha256,
            "target": md.target,
            "telescope": md.telescope,
            "pols": int(md.pols), "channels": int(md.channels),
            "phase_bins": int(md.phase_bins), "n_blocks": int(md.n_blocks),
        },
        "quantization_mode": args.mode,
        "mod16_output": args.mod16_output if args.mode == "mod16_wrap" else None,
        "output_bytes": len(raw),
        "output_sha256": hashlib.sha256(raw).hexdigest(),
        "stats": pur["stats"],
        "byte_stream_written": False,
        "raw_payload_included": False,
    }
    try:
        if args.out:
            ensure_output_writable(args.out, force=args.force, label="purified byte stream")
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_bytes(raw)
            summary["byte_stream_written"] = True
            summary["output_path"] = str(args.out)
        if args.stats_out:
            ensure_output_writable(args.stats_out, force=args.force, label="stats JSON")
            Path(args.stats_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.stats_out).write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            summary["stats_out"] = str(args.stats_out)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        st = pur["stats"]
        print(f"PURIFY mode={args.mode} mod16_output={summary['mod16_output']} "
              f"kept={st['kept_samples']} output_bytes={len(raw)} "
              f"sha256={summary['output_sha256']} clipped={st['quantization']['clipped_count']}")
        if args.out:
            print(f"  output: {args.out}")
        if args.stats_out:
            print(f"  stats : {args.stats_out}")
    return 0


# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lightyear-moment",
        description="光年一瞬 / Lightyear Moment — raw pulsar-observation entropy toolkit v1.0.0 "
                    "(also: python -m lightyear_moment; legacy alias: python -m pulsar_entropy)")
    p.add_argument("--config", default=None, help="optional TOML config file (may also follow generate/batch/acquire)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("inspect-sources", help="parse metadata and print sliceable time range")
    pi.add_argument("--sources", nargs="+", required=True, help="raw observation files (.rf/.fits/.fil/.sigmf-data)")
    pi.add_argument("--json", action="store_true", help="emit metadata as JSON")
    pi.set_defaults(func=cmd_inspect_sources)

    ps = sub.add_parser("slice-test", help="run required slicing tests and write reports/stage1_sources.json")
    ps.add_argument("--source", required=True, help="primary real raw observation file")
    ps.add_argument("--extra-source", action="append", default=[], help="additional real raw observation file(s) to inspect")
    ps.add_argument("--output", default=None,
                    help="output JSON report path (default: reports/stage1_sources_<UTC timestamp>.json)")
    ps.add_argument("--force", action="store_true", help="allow overwriting a protected historical artifact path")
    ps.set_defaults(func=cmd_slice_test)

    psl = sub.add_parser("slice", help="slice raw samples according to time/length rules and print summary JSON")
    psl.add_argument("--source", required=True)
    psl.add_argument("--start-time", default=None, help="ISO8601 UTC or 'MJD <value>' or numeric MJD")
    psl.add_argument("--end-time", default=None)
    psl.add_argument("--data-length", type=int, default=None)
    psl.add_argument("--unit", default="samples", choices=["samples", "bytes", "subints", "blocks"])
    psl.add_argument("--duration-seconds", type=float, default=None)
    psl.add_argument("--output-digits", type=int, default=None)
    psl.add_argument("--allow-phase-extrapolation", action="store_true")
    psl.set_defaults(func=cmd_slice)

    pg = sub.add_parser("generate", help="generate decimal/dice/range output + stage2 JSON report from real raw sources")
    pg.add_argument("--sources", nargs="+", default=None, help="one or more raw observation files (.rf/.fits/.fil/.sigmf-data)")
    pg.add_argument("--source-dir", default=None, help="directory of raw observation files")
    pg.add_argument("--merge-mode", choices=["sequential", "interleave", "hash_mix"], default="sequential")
    pg.add_argument("--merge-block-size", type=int, default=64)
    pg.add_argument("--start-time", default=None, help="ISO8601 UTC or 'MJD <value>' or numeric MJD (per source coverage)")
    eg = pg.add_mutually_exclusive_group()
    eg.add_argument("--end-time", default=None)
    eg.add_argument("--data-length", type=int, default=None)
    eg.add_argument("--duration-seconds", type=float, default=None)
    eg.add_argument("--output-digits", type=int, default=None)
    pg.add_argument("--data-length-unit", default="samples", choices=["samples", "bytes", "subints", "blocks"])
    pg.add_argument("--format", dest="out_format", choices=["decimal", "dice", "range"], default="decimal")
    pg.add_argument("--range-min", type=int, default=None)
    pg.add_argument("--range-max", type=int, default=None)
    pg.add_argument("--preserve-leading-zeros", type=_str2bool, default=True)
    pg.add_argument("--expand-mode", choices=["direct_extract", "csprng_expand"], default="direct_extract")
    pg.add_argument("--take-from-index", type=int, default=1, help="1-based index over accepted symbols of whitened stream")
    pg.add_argument("--take-count", type=int, default=None)
    pg.add_argument("--layout", choices=["continuous", "space", "lines"], default=None)
    pg.add_argument("--mad-k", type=float, default=4.0)
    pg.add_argument("--allow-phase-extrapolation", action="store_true")
    pg.add_argument("--out", default=None, help="output text file path")
    pg.add_argument("--report", default=None, help="JSON report path")
    pg.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a path that matches a protected historical artifact")
    pg.add_argument("--streaming", choices=["auto", "on", "off"], default="auto",
                    help="bounded-memory streaming mode for large single-source PSRFITS direct_extract (default auto)")
    pg.add_argument("--streaming-threshold-mb", type=float, default=64.0,
                    help="auto streaming threshold in MiB (default 64)")
    pg.add_argument("--stream-chunk-rows", type=int, default=32,
                    help="phase-bin rows per streamed chunk (default 32)")
    pg.add_argument("--config", default=argparse.SUPPRESS, help="optional TOML config file")
    pg.set_defaults(func=cmd_generate)

    pb = sub.add_parser("batch", help="run a TOML [[jobs]] batch queue with optional verified resume cache")
    pb.add_argument("--config", default=argparse.SUPPRESS, help="TOML batch config file (required)")
    pb.add_argument("--resume", action="store_true", help="skip jobs whose existing output/report match state+sha256")
    pb.add_argument("--json", action="store_true", help="emit batch summary JSON")
    pb.set_defaults(func=cmd_batch)

    pu = sub.add_parser(
        "purify",
        help="purify a real PSRFITS payload with selectable quantization mode and write byte stream/stats")
    pu.add_argument("--source", required=True, help="real raw PSRFITS observation file")
    pu.add_argument("--mode", choices=list(QUANTIZATION_MODES), default=DEFAULT_QUANTIZATION_MODE,
                    help="quantization mode (default legacy_int16_clip)")
    pu.add_argument("--mod16-output", choices=list(MOD16_OUTPUT_MODES), default="low8",
                    help="mod16_wrap byte selection: low8 or u16le (default low8)")
    pu.add_argument("--mad-k", type=float, default=4.0)
    pu.add_argument("--out", default=None, help="output binary byte stream path (never protected)")
    pu.add_argument("--stats-out", default=None, help="optional JSON statistics summary path")
    pu.add_argument("--json", action="store_true", help="emit full statistics summary as JSON")
    pu.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a path that matches a protected historical artifact")
    pu.set_defaults(func=cmd_purify_quantize)

    pv = sub.add_parser("validate-decimal", help="stage-3 decimal randomness validation vs independent os.urandom control")
    pv.add_argument("--pulsar-digits", default=str(OUTPUTS_DIR / "stage2_decimal_100000.txt"))
    pv.add_argument("--control-digits", default=str(OUTPUTS_DIR / "decimal_control_urandom.txt"))
    pv.add_argument("--report", default=None,
                    help="output JSON report (default: reports/decimal_validation_<UTC timestamp>.json)")
    pv.add_argument("--csv-dir", default=None,
                    help="output CSV directory (default: reports/decimal_validation_<UTC timestamp>_csv/)")
    pv.add_argument("--control-count", type=int, default=None)
    pv.add_argument("--regenerate-control", action="store_true")
    pv.add_argument("--alpha", type=float, default=0.05)
    pv.add_argument("--segments", type=int, default=10)
    pv.add_argument("--max-lag", type=int, default=10)
    pv.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a path that matches a protected historical artifact")
    pv.set_defaults(func=cmd_validate_decimal)

    pc = sub.add_parser("catalog", help="list pulsar catalog entries and local observation availability")
    pc.add_argument("--catalog", default=None, help="optional local pulsar catalog JSON/CSV instead of builtin/ATNF")
    pc.add_argument("--json", action="store_true", help="emit catalog as JSON")
    pc.set_defaults(func=cmd_catalog)

    pq = sub.add_parser("acquire", help="list, download, cache and verify registered real observation files")
    pq.add_argument("--target", choices=["primary", "extra", "all"], default="all")
    pq.add_argument("--list", action="store_true", help="list the built-in source registry and verification status")
    pq.add_argument("--cache-dir", default=None, help="download cache directory (default: .cache/lightyear-moment)")
    pq.add_argument("--install", action="store_true", help="copy verified download into the repository path if missing")
    pq.add_argument("--offline", action="store_true", help="verify local/cache copies only; never use the network")
    pq.add_argument("--url", default=None, help="explicit direct URL for a single target (overrides CSIRO lookup)")
    pq.add_argument("--search-url", default=None, help="explicit CSIRO DAP search URL for a single target")
    pq.add_argument("--retries", type=int, default=3, help="total download/checksum attempts per target (default 3)")
    pq.add_argument("--timeout", type=float, default=120.0, help="network timeout seconds")
    pq.add_argument("--no-resume", action="store_true", help="disable HTTP Range resume for partial .part files")
    pq.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pq.add_argument("--config", default=argparse.SUPPRESS, help="optional TOML config file (cache_dir)")
    pq.set_defaults(func=cmd_acquire, search_url=None)

    pa = sub.add_parser("anniversary", help="stage-3 time-anchored / anniversary mode (observed_window or explicit phase_extrapolated)")
    pa.add_argument("--anchor-time", required=True, help="ISO8601 UTC (e.g. 2024-10-17T16:08:40Z) or 'MJD <value>' / numeric MJD")
    pa.add_argument("--anchor-lat", type=float, required=True, help="observer latitude in degrees [-90, 90]")
    pa.add_argument("--anchor-lon", type=float, required=True, help="observer east-positive longitude in degrees [-180, 180]")
    pa.add_argument("--start-index", type=int, default=520, help="1-based index over accepted decimal digits")
    pa.add_argument("--take-count", type=int, default=8)
    pa.add_argument("--digit-mode", choices=["decimal"], default="decimal")
    pa.add_argument("--allow-phase-extrapolation", type=_str2bool, default=False,
                    help="true|false (default false): if anchor is outside real coverage, false is a hard error; true forcibly marks anchor_mode=phase_extrapolated")
    pa.add_argument("--catalog", default=None, help="optional local pulsar catalog JSON/CSV instead of builtin/ATNF")
    pa.add_argument("--out", default=None, help="output text file path")
    pa.add_argument("--report", default=None, help="JSON anniversary report path")
    pa.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a path that matches a protected historical artifact")
    pa.set_defaults(func=cmd_anniversary)

    pr = sub.add_parser(
        "run",
        help="one-command auto job: online lookup/download -> generate/anniversary -> output folder")
    pr.add_argument("--mode", choices=["generate", "anniversary"], default="generate")
    pr.add_argument("--pulsar", default="auto",
                    help="pulsar name from catalog, or 'auto' (default: primary registered real source)")
    pr.add_argument("--source", choices=["auto", "csiro", "nanshan", "ctpa", "fast"], default="auto",
                    help="preferred online archive: auto|csiro (Parkes/ASKAP raw PSRFITS)|"
                         "nanshan (XAO 25 m public .FTp)|ctpa (CTPA DR1 FAST polarization profiles)|"
                         "fast (ScienceDB FAST single-pulse PSRFITS for J1922+3745, one file on demand)")
    pr.add_argument("--anchor-time", "--time", dest="anchor_time", default=None,
                    help="ISO8601 time (UTC or with offset) / MJD; required for --mode anniversary")
    pr.add_argument("--count", "--digits", dest="count", type=int, default=100,
                    help="number of output symbols (default 100)")
    pr.add_argument("--format", dest="out_format", choices=["decimal", "dice", "range"], default="decimal")
    pr.add_argument("--range-min", type=int, default=None)
    pr.add_argument("--range-max", type=int, default=None)
    pr.add_argument("--start-index", type=int, default=1, help="1-based start index (default 1)")
    pr.add_argument("--allow-phase-extrapolation", action="store_true",
                    help="explicitly allow out-of-window anniversary result marked phase_extrapolated")
    pr.add_argument("--lat", type=float, default=None, help="optional observer latitude")
    pr.add_argument("--lon", type=float, default=None, help="optional observer east longitude")
    pr.add_argument("--output-dir", default=None,
                    help="base output folder (default: ~/LightyearMoment/outputs)")
    pr.add_argument("--cache-dir", default=None, help="download cache directory")
    pr.add_argument("--offline", action="store_true",
                    help="skip network lookup; only use verified local/cache copy (auxiliary mode)")
    pr.add_argument("--no-local-fallback", dest="allow_local_fallback", action="store_false", default=True,
                    help="if online lookup fails, do not fall back to local/cache copies")
    pr.add_argument("--max-download-mb", type=float, default=286.0,
                    help="max allowed size for dynamically discovered online observations (default 286 MiB)")
    pr.add_argument("--retries", type=int, default=3)
    pr.add_argument("--timeout", type=float, default=120.0)
    pr.add_argument("--json", action="store_true", help="emit machine-readable job result JSON")
    pr.add_argument("--quiet", action="store_true", help="suppress progress lines")
    pr.set_defaults(func=cmd_run)

    pm = sub.add_parser(
        "multisource",
        help="unified persistent-state multi-source generation (NMDB/GOES/Parkes/IceCube)")
    pm.add_argument("--list-sources", action="store_true",
                    help="list supported sources with real-file availability and quality stats")
    pm.add_argument("--source", default=None, help=f"source name ({', '.join(SOURCE_NAMES)})")
    pm.add_argument("--start", default=None, help="window start UTC (ISO-8601)")
    pm.add_argument("--end", default=None, help="window end UTC (ISO-8601)")
    pm.add_argument("--count", type=int, default=100, help="number of output symbols (default 100)")
    pm.add_argument("--format", dest="out_format", choices=["decimal", "dice", "range"],
                    default="dice", help="output format (default: dice)")
    pm.add_argument("--range-min", type=int, default=None)
    pm.add_argument("--range-max", type=int, default=None)
    pm.add_argument("--ingest-only", action="store_true",
                    help="ingest new observations into persistent state without producing digits")
    pm.add_argument("--state-dir", default=None,
                    help="per-source persistent state folder (default: ~/LightyearMoment/multisource_state)")
    pm.add_argument("--data-root", default=None,
                    help="repository/data root containing phase4/, data_raw/, icecube_random/")
    pm.add_argument("--nmdb-mode", default="original_plus_live",
                    choices=["original_plus_live", "original_only", "live_only", "live_new_only"])
    pm.add_argument("--icecube-max-events", type=int, default=None,
                    help="max ODF events scanned per call (default 64; scan limit is reported)")
    pm.add_argument("--online", action="store_true",
                    help="fetch the latest NMDB/GOES public snapshot online and cache it with SHA-256 provenance (archive sources reject this)")
    pm.add_argument("--online-cache-dir", default=None,
                    help="immutable online snapshot cache directory (default: ~/LightyearMoment/multisource_online_cache)")
    pm.add_argument("--online-timeout", type=float, default=20.0,
                    help="online fetch timeout in seconds (default 20)")
    pm.add_argument("--online-retries", type=int, default=2,
                    help="additional online fetch attempts after the first failure (default 2)")
    pm.add_argument("--out", default=None, help="write output values to this text file")
    pm.add_argument("--report", default=None, help="write full JSON result/provenance report")
    pm.add_argument("--json", action="store_true", help="emit full result JSON to stdout")
    pm.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a protected historical artifact")
    pm.set_defaults(func=cmd_multisource)

    pf = sub.add_parser("final-summary", help="run full unittest suite and write reports/final_summary.json")
    pf.add_argument("--validation-report", default=str(REPORTS_DIR / "decimal_validation.json"))
    pf.add_argument("--observed-report", default=str(REPORTS_DIR / "anniversary_observed.json"))
    pf.add_argument("--phase-report", default=str(REPORTS_DIR / "anniversary_phase_extrapolated.json"))
    pf.add_argument("--stage1-report", default=str(REPORTS_DIR / "stage1_sources.json"))
    pf.add_argument("--report", default=None,
                    help="output final summary report (default: reports/final_summary_<UTC timestamp>.json)")
    pf.add_argument("--skip-tests", action="store_true")
    pf.add_argument("--force", action="store_true",
                    help="allow explicitly overwriting a path that matches a protected historical artifact")
    pf.set_defaults(func=cmd_final_summary)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())