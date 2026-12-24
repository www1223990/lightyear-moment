#!/usr/bin/env python3
"""Phase 4 NMDB historical audit: 24h Original, 24h Revised control and refreshed 7d Original."""
from __future__ import annotations
import csv, json, math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from scipy.stats import ks_2samp

PHASE4 = Path(__file__).resolve().parents[2]
HIST = PHASE4 / "NMDB" / "historical"
OUT = PHASE4 / "NMDB" / "output"
OUT.mkdir(parents=True, exist_ok=True)
STATIONS = ["OULU", "NAIN", "APTY"]
WINDOWS = {
    "24h_original": ("2026-12-23T03:00:00Z", "2026-12-24T03:00:00Z", 1441),
    "24h_revised_original": ("2026-12-23T03:00:00Z", "2026-12-24T03:00:00Z", 1441),
    "7d_original": ("2026-12-17T03:00:00Z", "2026-12-24T03:00:00Z", 10081),
}


def parse_ts(s):
    s = s.strip().replace(" ", "T")
    if s.endswith("Z"): s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt): return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lag_corr(a, b):
    a = np.asarray(a, float); b = np.asarray(b, float)
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0: return None
    return float(np.corrcoef(a, b)[0, 1])


def longest_run(vals):
    if not vals: return 0
    best = cur = 1
    for i in range(1, len(vals)):
        if vals[i] == vals[i - 1]: cur += 1; best = max(best, cur)
        else: cur = 1
    return int(best)


def read_station(path: Path):
    rows, raw_strings = [], []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append((parse_ts(r["timestamp_utc"]), float(r["countrate_counts_per_s"]), r["countrate_counts_per_s"]))
    rows.sort(key=lambda x: x[0])
    return rows


def analyze_csv(station: str, label: str):
    start_s, end_s, slots = WINDOWS[label]
    start, end = parse_ts(start_s), parse_ts(end_s)
    path = HIST / f"{station}_{label}.csv"
    rows = read_station(path)
    times = [r[0] for r in rows]; vals = np.array([r[1] for r in rows], float); raw_s = [r[2] for r in rows]
    in_window = [(t, v) for t, v in zip(times, vals) if start <= t <= end]
    times_w = [x[0] for x in in_window]; vals_w = np.array([x[1] for x in in_window], float)
    # segments & gaps
    segs = []; cur = []
    for t in times_w:
        if cur and (t - cur[-1]).total_seconds() != 60:
            segs.append(cur); cur = []
        cur.append(t)
    if cur: segs.append(cur)
    val_by_ts = {t: v for t, v in in_window}
    gaps = []
    for a, b in zip(times_w, times_w[1:]):
        d = int((b - a).total_seconds())
        if d != 60:
            gaps.append({"after_utc": iso(a), "before_utc": iso(b), "gap_seconds": d, "missing_minutes": d // 60 - 1})
    # time coverage missing also before first/after last within requested window
    head_missing = int((times_w[0] - start).total_seconds() // 60) if times_w else None
    tail_missing = int((end - times_w[-1]).total_seconds() // 60) if times_w else None
    # valid metrics
    if len(vals_w):
        distinct = int(len(np.unique(vals_w)))
        repeat_excess = float(1 - distinct / len(vals_w))
        adj_eq = float(np.mean(vals_w[:-1] == vals_w[1:])) if len(vals_w) > 1 else None
        longest_same = longest_run(vals_w.tolist())
        a1, b1, a2, b2, neff, neff_vals = [], [], [], [], 0.0, []
        for s in segs:
            sv = np.array([val_by_ts[t] for t in s], float)
            if len(sv) > 3:
                a1.extend(sv[:-1]); b1.extend(sv[1:])
                a2.extend(np.diff(sv)[:-1]); b2.extend(np.diff(sv)[1:])
                r = lag_corr(sv[:-1], sv[1:])
                if r is not None:
                    ne = len(sv) * (1 - r) / (1 + r) if r > -1 else 0.0
                    neff += max(0.0, ne); neff_vals.append({"n": len(sv), "lag1": r, "neff_ar1": max(0.0, ne)})
        lag1 = lag_corr(a1, b1); diff_lag1 = lag_corr(a2, b2) if len(a2) > 3 else None
        # AR1 eff independent total across segments
        neff_total = float(neff)
        # 4 equal-count windows
        qwin = []
        if len(vals_w) >= 20:
            for i in range(4):
                lo = len(vals_w) * i // 4; hi = len(vals_w) * (i + 1) // 4
                arr = vals_w[lo:hi]
                qwin.append({"window": i + 1, "start_utc": iso(times_w[lo]), "end_utc": iso(times_w[hi - 1]),
                             "n": int(len(arr)), "mean": float(arr.mean()), "median": float(np.median(arr)),
                             "std": float(arr.std()), "unique": int(len(np.unique(arr)))})
        # 6h windows for 24h / 24h windows for 7d via first/last half KS
        half = len(vals_w) // 2
        ks = ks_2samp(vals_w[:half], vals_w[half:])
        # decimal digits in raw strings
        dec = Counter()
        for s in raw_s:
            if "." in s:
                dec[len(s.split(".")[1])] += 1
            else:
                dec[0] += 1
        diffs = np.abs(np.diff(vals_w)); diffs = diffs[diffs > 0]
        min_step = float(diffs.min()) if len(diffs) else None
        # fixed value stats
        most_common = Counter(vals_w.tolist()).most_common(3)
        min_v, max_v = float(vals_w.min()), float(vals_w.max())
        eq_min = int((vals_w == min_v).sum()); eq_max = int((vals_w == max_v).sum())
        # daily stats
        by_day = {}
        for t, v in zip(times_w, vals_w):
            by_day.setdefault(t.strftime("%Y-%m-%d"), []).append(float(v))
        daily = [{"date_utc": d, "n": len(a), "mean": float(np.mean(a)), "median": float(np.median(a)),
                  "std": float(np.std(a)), "min": float(np.min(a)), "max": float(np.max(a))} for d, a in sorted(by_day.items())]
    else:
        distinct = repeat_excess = adj_eq = longest_same = lag1 = diff_lag1 = neff_total = None
        qwin = []; ks = None; dec = Counter(); min_step = min_v = max_v = eq_min = eq_max = None; daily = []; neff_vals = []
    stats = {
        "station": station, "table": label, "window_utc": [start_s, end_s], "requested_minute_slots": slots,
        "rows": len(rows), "rows_in_window": len(vals_w),
        "first_timestamp_utc": iso(times[0]) if times else None, "last_timestamp_utc": iso(times[-1]) if times else None,
        "first_timestamp_in_window_utc": iso(times_w[0]) if times_w else None,
        "last_timestamp_in_window_utc": iso(times_w[-1]) if times_w else None,
        "missing_minutes_vs_requested_window": slots - len(vals_w),
        "missing_before_first_min": head_missing, "missing_after_last_min": tail_missing,
        "gaps_count": len(gaps), "segments_count": len(segs),
        "longest_segment_values": max((len(s) for s in segs), default=0),
        "shortest_segment_values": min((len(s) for s in segs), default=0),
        "distinct_values": distinct, "repeated_value_excess_ratio": repeat_excess,
        "adjacent_equal_ratio": adj_eq, "longest_continuous_same_value": longest_same,
        "lag1_within_segments_pooled": lag1, "first_difference_lag1_pooled": diff_lag1,
        "effective_independent_n_ar1_sum": neff_total,
        "effective_independent_ratio": (neff_total / len(vals_w)) if (neff_total is not None and len(vals_w)) else None,
        "effective_independent_per_segment": neff_vals,
        "min_value": min_v, "max_value": max_v, "count_equal_window_min": eq_min, "count_equal_window_max": eq_max,
        "most_common_values": [{"value": v, "count": c} for v, c in most_common],
        "min_positive_nonzero_abs_step": min_step, "raw_decimal_digits_distribution": dict(dec),
        "first_half_vs_second_half_KS": float(ks.statistic) if ks is not None else None,
        "first_half_vs_second_half_KS_p": float(ks.pvalue) if ks is not None else None,
        "time_windows_quartiles": qwin, "daily_stats": daily, "gaps": gaps,
    }
    return stats, segs, gaps


def main():
    all_stats = {}; seg_rows = []; gap_rows = []; daily_rows = []; window_rows = []; comparison = []
    for st in STATIONS:
        for label in ["24h_original", "24h_revised_original", "7d_original"]:
            stats, segs, gaps = analyze_csv(st, label)
            all_stats[f"{st}_{label}"] = stats
            for i, s in enumerate(segs):
                a = [v for v in stats["gaps"] if v["before_utc"] == iso(s[0])]
                seg_rows.append({"station": st, "table": label, "segment_id": i, "start_utc": iso(s[0]), "end_utc": iso(s[-1]), "values": len(s)})
            for g in gaps:
                gap_rows.append({"station": st, "table": label, **g})
            for d in stats["daily_stats"]:
                daily_rows.append({"station": st, "table": label, **d})
            for w in stats["time_windows_quartiles"]:
                window_rows.append({"station": st, "table": label, **w})
            print(st, label, "rows", stats["rows_in_window"], "missing", stats["missing_minutes_vs_requested_window"],
                  "gaps", stats["gaps_count"], "segments", stats["segments_count"], "distinct", stats["distinct_values"],
                  "lag1", round(stats["lag1_within_segments_pooled"], 4) if stats["lag1_within_segments_pooled"] is not None else None,
                  "neff", round(stats["effective_independent_n_ar1_sum"], 1) if stats["effective_independent_n_ar1_sum"] is not None else None)
    # Original vs Revised 24h comparison
    for st in STATIONS:
        a = read_station(HIST / f"{st}_24h_original.csv")
        b = read_station(HIST / f"{st}_24h_revised_original.csv")
        da = {t: v for t, v, _ in a}; db = {t: v for t, v, _ in b}
        common = sorted(set(da) & set(db))
        diff = [abs(da[t] - db[t]) for t in common if da[t] != db[t]]
        comparison.append({"station": st, "window": "24h", "original_rows": len(a), "revised_rows": len(b),
                           "common_timestamps": len(common), "only_original": len(set(da) - set(db)),
                           "only_revised": len(set(db) - set(da)), "differing_values": len(diff),
                           "max_abs_diff": float(max(diff)) if diff else 0.0,
                           "values_identical": len(diff) == 0 and set(da) == set(db)})
        print("compare", st, comparison[-1])
    # meta update delays
    meta_index = []
    for st in STATIONS:
        for label in ["24h_original", "24h_revised_original", "7d_original"]:
            mp = HIST / f"{st}_{label}.meta.json"
            if mp.exists():
                m = json.loads(mp.read_text(encoding="utf-8"))
                meta_index.append({"station": st, "table": label, "fetched_utc": m["fetched_utc"],
                                   "last_timestamp_utc": m["last_timestamp_utc"],
                                   "fetch_latency_after_latest_observation_s": m["fetch_latency_after_latest_observation_s"],
                                   "source_url": m["source_url"], "raw_sha256": m["raw_sha256"], "provider": m.get("provider")})
    payload = {"created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "note": "All statistics from real downloaded NMDB NEST data; missing minutes never interpolated; AR(1) effective N is a heuristic summary, not an entropy measure.",
               "original_vs_revised_24h": comparison, "download_meta": meta_index, "stats": all_stats}
    (OUT / "nmdb_quality_report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    def write_csv(name, rows):
        if not rows: return
        with (OUT / name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    flat = []
    for k, s in all_stats.items():
        flat.append({kk: (json.dumps(vv, ensure_ascii=False) if isinstance(vv, (list, dict)) else vv) for kk, vv in s.items()})
    write_csv("nmdb_history_stats.csv", flat)
    write_csv("nmdb_history_original_vs_revised.csv", comparison)
    write_csv("nmdb_history_segments.csv", seg_rows)
    write_csv("nmdb_history_gaps.csv", gap_rows)
    write_csv("nmdb_history_daily_stats.csv", daily_rows)
    write_csv("nmdb_history_time_windows.csv", window_rows)
    print("wrote", OUT)


if __name__ == "__main__":
    main()