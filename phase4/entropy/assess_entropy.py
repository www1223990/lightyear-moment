#!/usr/bin/env python3
"""Phase 4 initial descriptive entropy-relevant assessment (NOT a entropy proof).

Compiles: distinct values, repeat ratio, time correlation, quantization/fixed values,
window distribution change, and heuristic independent-observation estimates.
Explicitly: float64 length and SHA-256 output length are NOT physical entropy counts.
"""
from __future__ import annotations
import csv, json
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

PHASE4 = Path(__file__).resolve().parents[1]
OUT = PHASE4 / "entropy"
OUT.mkdir(parents=True, exist_ok=True)
NM = json.loads((PHASE4 / "NMDB" / "output" / "nmdb_quality_report.json").read_text(encoding="utf-8"))["stats"]
GO = json.loads((PHASE4 / "GOES" / "output" / "goes_quality_report.json").read_text(encoding="utf-8"))["sources"]


def hours_present(csv_path: Path):
    if not csv_path.exists(): return None
    hrs = set()
    with csv_path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("timestamp_utc"):
                hrs.add(r["timestamp_utc"][:13])
    return len(hrs)


def go_extra(src: str):
    # load valid times from raw JSON for hourly bins
    fn, sat = (("swpc_goes18_primary_xrays_7day.json", 18) if src == "GOES18_XRSB" else ("swpc_goes19_secondary_xrays_7day.json", 19))
    raw = json.loads((PHASE4 / "GOES" / "raw" / fn).read_text(encoding="utf-8"))
    hrs = set()
    for r in raw:
        if r.get("energy") == "0.1-0.8nm" and int(r.get("satellite", sat)) == sat and r.get("electron_contaminaton") is not True and float(r.get("flux", 0)) > 0:
            hrs.add(r["time_tag"][:13])
    return len(hrs)


rows = []
def add(source, dataset, n, distinct, repeat_excess, adj_eq, longest_same, lag1, lag60, neff, hourly, min_step, decimals, ks, ks_p, quartiles, notes):
    rows.append({
        "source": source, "dataset": dataset, "valid_observations": n, "distinct_valid_values": distinct,
        "repeated_value_excess_ratio": repeat_excess, "adjacent_equal_ratio": adj_eq,
        "longest_continuous_same_value": longest_same, "lag1_within_segments": lag1, "lag60_within_segments": lag60,
        "effective_independent_n_ar1_heuristic": neff,
        "effective_independent_ratio_heuristic": (neff / n) if (neff is not None and n) else None,
        "nonoverlapping_hour_bins_with_data_approx": hourly,
        "min_positive_step": min_step, "raw_decimal_digits_or_precision": decimals,
        "first_half_vs_second_half_KS": ks, "first_half_vs_second_half_KS_p": ks_p,
        "window_means_quartiles": json.dumps([round(w["mean"], 6) for w in quartiles], ensure_ascii=False),
        "window_medians_quartiles": json.dumps([round(w["median"], 6) for w in quartiles], ensure_ascii=False),
        "notes": notes,
    })

for st in ["OULU", "NAIN", "APTY"]:
    for label, ds in [("24h_original", "NMDB 24h Original"), ("7d_original", "NMDB 7d Original")]:
        s = NM[f"{st}_{label}"]
        hp = hours_present(PHASE4 / "NMDB" / "historical" / f"{st}_{label}.csv")
        add(f"NMDB_{st}", ds, s["rows_in_window"], s["distinct_values"], s["repeated_value_excess_ratio"],
            s["adjacent_equal_ratio"], s["longest_continuous_same_value"], s["lag1_within_segments_pooled"],
            None, s["effective_independent_n_ar1_sum"], hp, s["min_positive_nonzero_abs_step"],
            "all countrate strings 3 decimals; repeated values reflect rounding/quantization",
            s["first_half_vs_second_half_KS"], s["first_half_vs_second_half_KS_p"], s["time_windows_quartiles"],
            "Original NEST 1-minute countrate; missing minutes excluded (NAIN 24h missing 10, 7d missing 3982); AR1 N_eff is a rough heuristic, not entropy bits")

for src, s in GO.items():
    add(src, "GOES SWPC 1-minute operational XRS-B", s["valid_rows_positive_unflagged"], s["distinct_valid_values"],
        s["repeated_value_excess_ratio"], s["adjacent_equal_ratio"], s["longest_continuous_same_value"],
        s["lag1_within_segments"], s["lag60_within_segments"], None,
        go_extra(src), s["min_positive_nonzero_abs_step"], "full float64 values from SWPC JSON; no adjacent exact repeats; 1-min operational product",
        s["first_half_vs_second_half_log10_KS"], s["first_half_vs_second_half_log10_KS_p"],
        s["time_windows_quartiles"],
        "GOES19 zero/electron-contaminated rows (1435) excluded; not interpolated; strong smooth solar variation")

# GOES AR1 heuristic (N*(1-r)/(1+r)) on valid N; reported as heuristic only
for r in rows:
    if r["source"].startswith("GOES"):
        n = r["valid_observations"]; r1 = r["lag1_within_segments"]
        r["effective_independent_n_ar1_heuristic"] = n * (1 - r1) / (1 + r1) if (r1 is not None and r1 > -1) else None
        r["effective_independent_ratio_heuristic"] = (r["effective_independent_n_ar1_heuristic"] / n) if n else None

with (OUT / "entropy_initial_assessment.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
payload = {
    "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "scope": "descriptive initial assessment only; no min-entropy or entropy-rate proof",
    "warnings": [
        "IEEE-754 float64 is 8 bytes/value = 64 bits of representation, NOT 64 bits of physical entropy.",
        "SHA-256 digest is 256 bits of output per 64-byte block, NOT 256 bits of entropy supplied by the source.",
        "N_eff_AR1 = sum within segment n*(1-r1)/(1+r1) is a rough linear-autocorrelation heuristic; nonstationarity, trends and quantization make it non-authoritative.",
        "Distinct value count and statistical tests only diagnose gross anomalies; they do not establish unpredictability.",
        "Actual min-entropy / entropy-rate estimation was NOT performed.",
    ],
    "rows": rows,
}
(OUT / "entropy_initial_assessment.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
print("wrote", OUT)
for r in rows:
    print(r["source"], r["dataset"], "N", r["valid_observations"], "distinct", r["distinct_valid_values"],
          "lag1", round(r["lag1_within_segments"], 3) if r["lag1_within_segments"] is not None else None,
          "neff", round(r["effective_independent_n_ar1_heuristic"], 1) if r["effective_independent_n_ar1_heuristic"] else None,
          "hourbins", r["nonoverlapping_hour_bins_with_data_approx"])