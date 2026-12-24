#!/usr/bin/env python3
"""Phase 4 GOES-18/19 XRS-B quality audit, including GOES-19 zero-value semantics."""
from __future__ import annotations
import csv, json, math
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np
from scipy.stats import ks_2samp

PHASE4 = Path(__file__).resolve().parents[2]
RAW = PHASE4 / "GOES" / "raw"
OUT = PHASE4 / "GOES" / "output"
OUT.mkdir(parents=True, exist_ok=True)
FILES = {"GOES18_XRSB": ("swpc_goes18_primary_xrays_7day.json", 18),
         "GOES19_XRSB": ("swpc_goes19_secondary_xrays_7day.json", 19)}


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lag_corr(a, b):
    a = np.asarray(a, float); b = np.asarray(b, float)
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def longest_run(vals):
    best = cur = 1
    for i in range(1, len(vals)):
        if vals[i] == vals[i - 1]:
            cur += 1; best = max(best, cur)
        else:
            cur = 1
    return int(best) if vals else 0


def segments_from_times(times):
    segs = []; cur = []
    for t in times:
        if cur and (t - cur[-1]).total_seconds() != 60:
            segs.append(cur); cur = []
        cur.append(t)
    if cur: segs.append(cur)
    return segs


def analyze(source: str, fn: str, sat: int):
    raw = json.loads((RAW / fn).read_text(encoding="utf-8"))
    rows = [r for r in raw if r.get("energy") == "0.1-0.8nm" and int(r.get("satellite", sat)) == sat]
    rows.sort(key=lambda r: parse_ts(r["time_tag"]))
    times = [parse_ts(r["time_tag"]) for r in rows]
    dup_ts = len(times) - len(set(times))
    expected_slots = int((times[-1] - times[0]).total_seconds() // 60) + 1 if times else 0
    absent_slots = expected_slots - len(times)
    zero = [r for r in rows if float(r["flux"]) == 0.0]
    neg = [r for r in rows if float(r["flux"]) < 0]
    pos = [r for r in rows if float(r["flux"]) > 0]
    flag_true = [r for r in rows if r.get("electron_contaminaton") is True]
    zero_flag_true = [r for r in zero if r.get("electron_contaminaton") is True]
    zero_flag_false = [r for r in zero if r.get("electron_contaminaton") is not True]
    pos_flag_true = [r for r in pos if r.get("electron_contaminaton") is True]
    valid = [r for r in pos if r.get("electron_contaminaton") is not True]
    valid_times = [parse_ts(r["time_tag"]) for r in valid]
    valid_vals = np.array([float(r["flux"]) for r in valid], dtype=float)
    segs = segments_from_times(valid_times)
    v_by_ts = {iso(t): float(v) for t, v in zip(valid_times, valid_vals)}
    seg_info = []
    for i, s in enumerate(segs):
        seg_info.append({"segment_id": i, "start_utc": iso(s[0]), "end_utc": iso(s[-1]), "values": len(s)})
    # gaps between consecutive valid timestamps (includes zero blocks and absent minutes)
    gaps = []
    for a, b in zip(valid_times, valid_times[1:]):
        dt_s = int((b - a).total_seconds())
        if dt_s != 60:
            gaps.append({"after_valid_utc": iso(a), "before_valid_utc": iso(b), "gap_seconds": dt_s,
                         "missing_minutes_between": dt_s // 60 - 1})
    # zero blocks
    zblocks = []
    if zero:
        zt = [parse_ts(r["time_tag"]) for r in zero]
        st = pr = zt[0]; block_rows = [zero[0]]
        for t, r in zip(zt[1:], zero[1:]):
            if (t - pr).total_seconds() != 60:
                zblocks.append((st, pr, len(block_rows), sum(1 for x in block_rows if x.get("electron_contaminaton") is True)))
                st = t; block_rows = []
            block_rows.append(r); pr = t
        zblocks.append((st, pr, len(block_rows), sum(1 for x in block_rows if x.get("electron_contaminaton") is True)))
    zblocks_out = [{"start_utc": iso(a), "end_utc": iso(b), "minutes": n, "flagged_electron_contamination": nf,
                    "unflagged_rows": n - nf} for a, b, n, nf in zblocks]
    # adjacent equality and repeated values on valid sequence
    if len(valid_vals):
        adj_eq = float(np.mean(valid_vals[:-1] == valid_vals[1:]))
        longest_same = longest_run(valid_vals.tolist())
        distinct_valid = int(len(np.unique(valid_vals)))
        repeat_excess = float(1.0 - distinct_valid / len(valid_vals))
        min_v, max_v = float(valid_vals.min()), float(valid_vals.max())
        eq_min = int((valid_vals == min_v).sum()); eq_max = int((valid_vals == max_v).sum())
        le_1e9 = int((valid_vals <= 1e-9).sum()); ge_1e3 = int((valid_vals >= 1e-3).sum())
        # lag correlations within segments
        a1, b1, a60, b60 = [], [], [], []
        v_by_ts = {iso(t): v for t, v in zip(valid_times, valid_vals)}
        for s in segs:
            vv = [v_by_ts[iso(t)] for t in s]
            if len(vv) > 2:
                a1.extend(vv[:-1]); b1.extend(vv[1:])
            if len(vv) > 61:
                a60.extend(vv[:-60]); b60.extend(vv[60:])
        lag1 = lag_corr(a1, b1); lag60 = lag_corr(a60, b60)
        # first vs second half KS on log10
        half = len(valid_vals) // 2
        ks = ks_2samp(np.log10(valid_vals[:half]), np.log10(valid_vals[half:])).statistic
        ksp = ks_2samp(np.log10(valid_vals[:half]), np.log10(valid_vals[half:])).pvalue
        q = max(1, len(valid_vals) // 10)
        top_idx = np.argsort(valid_vals)[-q:]
        top_mean = float(valid_vals[top_idx].mean()); rest_mean = float(np.delete(valid_vals, top_idx).mean())
        # quantization diagnostics
        diffs = np.diff(valid_vals)
        nz = np.abs(diffs[diffs != 0])
        min_step = float(nz.min()) if len(nz) else None
        # decimal string lengths in raw JSON
        dec_counts = Counter()
        for r in valid[:5000]:
            s = str(r["flux"])
            if "e" not in s.lower() and "." in s:
                dec_counts[min(12, len(s.split(".")[1]))] += 1
            else:
                dec_counts[-1] += 1  # scientific notation
        # flux vs observed - correction
        rels = []
        for r in rows[:5000]:
            if r.get("observed_flux") is not None and r.get("electron_correction") is not None:
                rels.append(abs(float(r["flux"]) - (float(r["observed_flux"]) - float(r["electron_correction"]))))
        max_rel = max(rels) if rels else None
    else:
        adj_eq = longest_same = distinct_valid = repeat_excess = None
        min_v = max_v = eq_min = eq_max = le_1e9 = ge_1e3 = lag1 = lag60 = ks = ksp = top_mean = rest_mean = min_step = max_rel = None
        dec_counts = Counter()
    # daily stats on valid values
    daily = []
    by_day = {}
    for t, v in zip(valid_times, valid_vals):
        by_day.setdefault(t.strftime("%Y-%m-%d"), []).append(float(v))
    for day in sorted(by_day):
        arr = np.array(by_day[day])
        daily.append({"date_utc": day, "valid_values": int(len(arr)), "mean": float(arr.mean()), "median": float(np.median(arr)),
                      "min": float(arr.min()), "max": float(arr.max()), "std": float(arr.std())})
    # 4 time windows (quantiles of valid index, respecting time)
    windows = []
    if len(valid_vals) >= 20:
        for i in range(4):
            lo = len(valid_vals) * i // 4; hi = len(valid_vals) * (i + 1) // 4
            arr = valid_vals[lo:hi]
            windows.append({"window": i + 1, "start_utc": iso(valid_times[lo]), "end_utc": iso(valid_times[hi - 1]),
                            "n": int(len(arr)), "mean": float(arr.mean()), "median": float(np.median(arr)),
                            "std": float(arr.std()), "unique": int(len(np.unique(arr)))})
    stats = {
        "source": source, "satellite": sat, "raw_file": fn, "product_class": "NOAA SWPC operational JSON 1-minute averages; NOT NCEI EXIS L2 1-second science-quality",
        "total_xrsb_rows": len(rows), "duplicate_timestamps": dup_ts,
        "first_timestamp_utc": iso(times[0]) if times else None, "last_timestamp_utc": iso(times[-1]) if times else None,
        "expected_minute_slots_first_to_last": expected_slots, "absent_timestamp_slots": absent_slots,
        "zero_flux_rows": len(zero), "negative_flux_rows": len(neg), "positive_flux_rows": len(pos),
        "electron_contaminaton_true_rows": len(flag_true), "zero_with_flag_true": len(zero_flag_true),
        "zero_with_flag_false": len(zero_flag_false), "positive_with_flag_true": len(pos_flag_true),
        "valid_rows_positive_unflagged": len(valid), "valid_fraction_of_total": len(valid) / len(rows) if rows else None,
        "zero_fraction_of_total": len(zero) / len(rows) if rows else None,
        "gaps_count": len(gaps), "segments_count": len(segs), "longest_segment_values": max((s["values"] for s in seg_info), default=0),
        "shortest_segment_values": min((s["values"] for s in seg_info), default=0),
        "distinct_valid_values": distinct_valid, "repeated_value_excess_ratio": repeat_excess,
        "adjacent_equal_ratio": adj_eq, "longest_continuous_same_value": longest_same,
        "valid_min": min_v, "valid_max": max_v, "count_equal_window_min": eq_min, "count_equal_window_max": eq_max,
        "count_le_1e-9": le_1e9, "count_ge_1e-3": ge_1e3,
        "lag1_within_segments": lag1, "lag60_within_segments": lag60,
        "first_half_vs_second_half_log10_KS": ks, "first_half_vs_second_half_log10_KS_p": ksp,
        "top10pct_mean": top_mean, "rest90pct_mean": rest_mean, "top10_to_rest_ratio": (top_mean / rest_mean) if top_mean and rest_mean else None,
        "min_positive_nonzero_abs_step": min_step, "flux_minus_observed_minus_correction_max_abs_first5000": max_rel,
        "raw_float_string_decimal_digit_counts_first5000": dict(dec_counts),
        "daily_stats": daily, "time_windows_quartiles": windows,
        "zero_blocks": zblocks_out, "gaps_first_50": gaps[:50],
        "zero_flag_false_examples": [{"time_tag": r["time_tag"], "flux": r["flux"], "observed_flux": r["observed_flux"],
                                      "electron_correction": r["electron_correction"], "electron_contaminaton": r["electron_contaminaton"]} for r in zero_flag_false[:10]],
    }
    return stats, seg_info, gaps


def main():
    all_stats = {}; seg_rows = []; gap_rows = []; zero_rows = []; daily_rows = []; window_rows = []
    for src, (fn, sat) in FILES.items():
        stats, segs, gaps = analyze(src, fn, sat)
        all_stats[src] = stats
        for s in segs: seg_rows.append({"source": src, **s})
        for g in gaps: gap_rows.append({"source": src, **g})
        for z in stats["zero_blocks"]: zero_rows.append({"source": src, **z})
        for d in stats["daily_stats"]: daily_rows.append({"source": src, **d})
        for w in stats["time_windows_quartiles"]: window_rows.append({"source": src, **w})
        print(src, "valid", stats["valid_rows_positive_unflagged"], "zero", stats["zero_flux_rows"],
              "zero_flag_true", stats["zero_with_flag_true"], "zero_flag_false", stats["zero_with_flag_false"],
              "gaps", stats["gaps_count"], "segments", stats["segments_count"], "distinct", stats["distinct_valid_values"],
              "lag1", round(stats["lag1_within_segments"], 4))
    (OUT / "goes_quality_report.json").write_text(json.dumps({"created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                               "zero_value_definition_evidence": "GOES-19 flux==0 rows are SWPC operational invalid/missing sentinels: 1434/1435 carry electron_contaminaton=true and observed_flux=0.0; the remaining 1 row (2026-12-21T04:30Z) has observ_flux=0, electron_correction=0 and flag=false. All are excluded (never interpolated) by the phase4 adapter. GOES-18 has zero such rows.",
                                                               "sources": all_stats}, ensure_ascii=False, indent=2), encoding="utf-8")
    def write_csv(path, rows):
        if not rows: return
        keys = list(rows[0].keys())
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys); w.writeheader(); w.writerows(rows)
    flat_rows = []
    for src, s in all_stats.items():
        flat_rows.append({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in s.items()})
    write_csv(OUT / "goes_xrsb_quality_stats.csv", flat_rows)
    write_csv(OUT / "goes_xrsb_segments.csv", seg_rows)
    write_csv(OUT / "goes_xrsb_gaps.csv", gap_rows)
    write_csv(OUT / "goes_xrsb_zero_blocks.csv", zero_rows)
    write_csv(OUT / "goes_xrsb_daily_stats.csv", daily_rows)
    write_csv(OUT / "goes_xrsb_time_windows.csv", window_rows)
    print("wrote", OUT)


if __name__ == "__main__":
    main()