"""Basic sanity checks and figures for IceCube-generated dice outputs.

Checks are intentionally simple statistical sanity checks, NOT a proof of
randomness or physical entropy quality.  No signal is modified based on them.
"""
from __future__ import annotations

import csv
import json
import math
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy.stats import chi2 as chi2_dist

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHAT_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "code"))
if str(CHAT_ROOT) not in sys.path:
    sys.path.insert(0, str(CHAT_ROOT))

from odf_parser import iter_events  # noqa: E402
from icecube_generator import (  # noqa: E402
    FRAME_END, FRAME_LEN, FRAME_START, PUBLIC_REPRO_SALT, DEFAULT_SOURCE,
)
from pulsar_entropy.config import STAGE2_WHITEN_DOMAIN  # noqa: E402
from pulsar_entropy.core.map_digits import generate_dice  # noqa: E402
from pulsar_entropy.core.whiten import sha256_counter_whiten_v2  # noqa: E402
from pulsar_entropy.pipeline import _required_whitened_bytes  # noqa: E402

OUT = ROOT / "output"
FIG = ROOT / "figures"
OUT.mkdir(parents=True, exist_ok=True)
FIG.mkdir(parents=True, exist_ok=True)


def load_digits(n: int) -> np.ndarray:
    text = (OUT / f"icecube_dice_{n}.txt").read_text(encoding="utf-8").strip()
    if len(text) != n:
        raise RuntimeError(f"expected {n} digits in icecube_dice_{n}.txt, got {len(text)}")
    arr = np.array([int(c) for c in text], dtype=np.int8)
    return arr


def longest_run(vals: np.ndarray) -> tuple[int, int | None]:
    best = 1 if len(vals) else 0
    best_val = int(vals[0]) if len(vals) else None
    cur = 1
    for i in range(1, len(vals)):
        if vals[i] == vals[i - 1]:
            cur += 1
            if cur > best:
                best = cur
                best_val = int(vals[i])
        else:
            cur = 1
    return best, best_val


def autocorr_series(vals: np.ndarray, max_lag: int) -> list[float]:
    x = vals.astype(np.float64)
    x = x - x.mean()
    denom = float(np.dot(x, x))
    if denom == 0:
        return [0.0] * max_lag
    out = []
    for lag in range(1, max_lag + 1):
        out.append(float(np.dot(x[:-lag], x[lag:]) / denom))
    return out


def face_stats(vals: np.ndarray) -> dict[str, Any]:
    counts = np.bincount(vals.astype(np.int64), minlength=7)[1:7]
    n = len(vals)
    exp = n / 6.0
    stat = float(np.sum((counts - exp) ** 2 / exp))
    p = float(chi2_dist.sf(stat, 5))
    max_run, max_run_val = longest_run(vals)
    ac = autocorr_series(vals, 50)
    threshold = 1.96 / math.sqrt(n)
    ac_sig = [i + 1 for i, v in enumerate(ac) if abs(v) > threshold]
    # periodic repetition sanity scan for periods 1..20
    period_checks = []
    for period in range(1, 21):
        match = float(np.mean(vals[period:] == vals[:-period])) if n > period else 0.0
        streak = 0
        max_streak = 0
        for i in range(period, n):
            if vals[i] == vals[i - period]:
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0
        period_checks.append({"period": period, "match_fraction": round(match, 4),
                              "max_consecutive_match": max_streak})
    best_period = max(period_checks, key=lambda r: r["match_fraction"])
    half = n // 2
    c1 = np.bincount(vals[:half].astype(np.int64), minlength=7)[1:7]
    c2 = np.bincount(vals[half:].astype(np.int64), minlength=7)[1:7]
    # chi-square for homogeneity between first and second half (5 df)
    table = np.vstack([c1, c2]).astype(float)
    row_sums = table.sum(axis=1, keepdims=True)
    col_sums = table.sum(axis=0, keepdims=True)
    expected = row_sums * col_sums / table.sum()
    half_stat = float(np.sum((table - expected) ** 2 / expected))
    half_p = float(chi2_dist.sf(half_stat, 5))
    idx = np.arange(n, dtype=np.float64)
    pos_corr = float(np.corrcoef(idx, vals.astype(np.float64))[0, 1]) if n > 2 else 0.0
    return {
        "n": int(n),
        "all_in_1_to_6": bool(np.all((vals >= 1) & (vals <= 6))),
        "face_counts": {str(i + 1): int(counts[i]) for i in range(6)},
        "expected_per_face": exp,
        "chi2_uniformity": stat,
        "chi2_uniformity_df": 5,
        "chi2_uniformity_p": p,
        "longest_same_value_run": max_run,
        "longest_same_value_run_face": max_run_val,
        "autocorr_lag1": ac[0],
        "autocorr_lag2": ac[1],
        "autocorr_max_abs_lag1_50": max(abs(v) for v in ac),
        "autocorr_lag_of_max_abs": int(np.argmax(np.abs(ac)) + 1),
        "autocorr_95_threshold": threshold,
        "autocorr_lags_exceeding_95_band_lag1_50": ac_sig,
        "periodicity_1_20_best": best_period,
        "periodicity_note": (
            "For random uniform 1..6, match_fraction for any period is ~1/6=0.1667; "
            "exact periodicity would show match_fraction ~1.0 and long consecutive match streaks."),
        "first_second_half_chi2": half_stat,
        "first_second_half_p": half_p,
        "digit_vs_position_pearson_r": pos_corr,
        "mean": float(vals.mean()),
        "std": float(vals.std()),
    }


def per_dom_dice_checks(n_symbols: int = 1000, top_k: int = 5) -> dict[str, Any]:
    # top DOMs by hit count from LargeNChSample
    rows = [r for r in csv.DictReader(open(OUT / "per_dom_stats.csv", encoding="utf-8"))
            if r["file_label"] == "LargeNChSample_122252"]
    rows.sort(key=lambda r: -int(r["hits"]))
    targets = []
    for r in rows[:top_k]:
        key = (round(float(r["x_m"]), 2), round(float(r["y_m"]), 2), round(float(r["z_m"]), 2))
        targets.append({"key": key, "total_hits_in_file": int(r["hits"]),
                        "q_mean_pe": float(r["q_mean_pe"]), "q_std_pe": float(r["q_std_pe"])})
    target_set = {t["key"] for t in targets}
    needed = _required_whitened_bytes(n_symbols, 1, 6)
    needed_raw = int(needed["merged_raw_bytes_needed"])
    streams = {t["key"]: bytearray() for t in targets}
    events_seen = {t["key"]: 0 for t in targets}
    hits_seen = {t["key"]: 0 for t in targets}
    for ev in iter_events(DEFAULT_SOURCE):
        buckets: dict[tuple[float, float, float], list[bytes]] = {}
        raw = ev.hit_raw_q_t
        for j, (q, tt, x, y, z) in enumerate(ev.hits):
            ck = (round(x, 2), round(y, 2), round(z, 2))
            if ck in target_set:
                buckets.setdefault(ck, []).append(raw[j * 16:(j + 1) * 16])
        for ck, chunks in buckets.items():
            s = streams[ck]
            s.extend(FRAME_START)
            s.extend(FRAME_LEN.pack(len(chunks)))
            for c in chunks:
                s.extend(c)
            s.extend(FRAME_END)
            events_seen[ck] += 1
            hits_seen[ck] += len(chunks)
        if all(len(s) >= needed_raw for s in streams.values()):
            break
    out = []
    for t in targets:
        ck = t["key"]
        s = bytes(streams[ck])
        entry = {
            "dom_x_m": ck[0], "dom_y_m": ck[1], "dom_z_m": ck[2],
            "total_hits_in_file": t["total_hits_in_file"],
            "q_mean_pe_in_file": t["q_mean_pe"],
            "q_std_pe_in_file": t["q_std_pe"],
            "events_touched_for_1000_dice": events_seen[ck],
            "hits_touched_for_1000_dice": hits_seen[ck],
            "stream_bytes_built": len(s),
            "sufficient_for_1000": len(s) >= needed_raw,
        }
        if len(s) >= needed_raw:
            whitened, _ = sha256_counter_whiten_v2(
                s[:needed_raw], int(needed["whiten_output_bytes"]),
                salt=PUBLIC_REPRO_SALT, domain_sep=STAGE2_WHITEN_DOMAIN)
            mapped = generate_dice(whitened, None, take_from_index=1, take_count=n_symbols)
            vals = np.array([int(v) for v in mapped["values"]], dtype=np.int8)
            fs = face_stats(vals)
            entry.update({
                "status": "generated",
                "face_counts": fs["face_counts"],
                "chi2_uniformity": fs["chi2_uniformity"],
                "chi2_uniformity_p": fs["chi2_uniformity_p"],
                "longest_same_value_run": fs["longest_same_value_run"],
                "autocorr_lag1": fs["autocorr_lag1"],
                "first_20_digits": "".join(map(str, vals[:20])),
            })
        else:
            entry["status"] = "insufficient_hits_for_1000"
        out.append(entry)
    return {
        "source": "raw/LargeNChSample_122252.odf.gz",
        "n_symbols_per_dom": n_symbols,
        "dom_selection": f"top {top_k} DOMs by hit count in LargeNChSample_122252",
        "note": ("Each DOM stream preserves event boundaries and uses only that DOM's q/t hit "
                 "payloads from real events; same whitening + rejection mapping as main run."),
        "doms": out,
    }


def raw_signal_autocorr() -> dict[str, Any]:
    qs: list[float] = []
    ts: list[float] = []
    for ev in iter_events(DEFAULT_SOURCE):
        for q, t, *_ in ev.hits:
            qs.append(q)
            ts.append(t)
        if len(qs) >= 5000:
            break
    q = np.array(qs[:5000], dtype=float)
    t = np.array(ts[:5000], dtype=float)
    return {
        "source": "raw/LargeNChSample_122252.odf.gz",
        "first_n_hits": len(q),
        "q_lag1_autocorr": float(np.corrcoef(q[:-1], q[1:])[0, 1]),
        "t_lag1_autocorr": float(np.corrcoef(t[:-1], t[1:])[0, 1]),
        "note": ("Raw detector q/t stream is non-stationary/correlated (events and bursty hits); "
                 "this is why existing whitening/mapping is applied unchanged."),
    }


def save_figures(checks: dict[str, Any]) -> None:
    labels = ["test_data_IC59_run_115150", "LargeNChSample_122252", "neutrinos_run_121585"]
    q_data = {}
    t_data = {}
    dom_hits = {}
    summary = json.load(open(OUT / "parsed_summary.json", encoding="utf-8"))
    # Re-read raw for histograms; fast enough (only q/t arrays)
    for item, label in zip(summary["files"], labels):
        path = ROOT / item["file"]
        qs, ts = [], []
        for ev in iter_events(path):
            for q, t, *_ in ev.hits:
                qs.append(q)
                ts.append(t)
        q_data[label] = np.asarray(qs)
        t_data[label] = np.asarray(ts)
    rows = [r for r in csv.DictReader(open(OUT / "per_dom_stats.csv", encoding="utf-8"))
            if r["file_label"] == "LargeNChSample_122252"]
    dom_hits = np.array([int(r["hits"]) for r in rows])

    plt.figure(figsize=(8, 4.5))
    for label in labels:
        q = q_data[label]
        plt.hist(q[(q >= 0) & (q <= 30)], bins=120, histtype="step", density=True,
                 label=f"{label} (n={len(q)})", linewidth=1.2)
    plt.yscale("log"); plt.xlabel("photo-electron charge q (pe; display clipped to 0..30)")
    plt.ylabel("density (log)"); plt.title("IceCube real DOM hit charge distribution (display clip; outliers not removed)")
    plt.legend(fontsize=7); plt.tight_layout(); plt.savefig(FIG / "q_distribution.png", dpi=160); plt.close()

    plt.figure(figsize=(8, 4.5))
    for label in labels:
        t = t_data[label]
        plt.hist(t[(t >= 0) & (t <= 50000)], bins=120, histtype="step", density=True,
                 label=f"{label} (n={len(t)})", linewidth=1.2)
    plt.yscale("log"); plt.xlabel("hit arrival time t (ns; display clipped to 0..50,000 ns)")
    plt.ylabel("density (log)"); plt.title("IceCube real DOM hit arrival-time distribution (display clip)")
    plt.legend(fontsize=7); plt.tight_layout(); plt.savefig(FIG / "t_distribution.png", dpi=160); plt.close()

    plt.figure(figsize=(7, 4.5))
    bins = np.logspace(0, np.log10(max(2, dom_hits.max() + 1)), 40)
    plt.hist(dom_hits, bins=bins, color="#4472c4", alpha=0.85)
    plt.xscale("log"); plt.yscale("log")
    plt.xlabel("hits per observed DOM (log)"); plt.ylabel("number of DOMs (log)")
    plt.title("LargeNChSample_122252: hits per DOM (log-log)")
    plt.tight_layout(); plt.savefig(FIG / "dom_hit_counts.png", dpi=160); plt.close()

    # Dice face counts
    fig, axes = plt.subplots(1, 2, figsize=(9, 4))
    for ax, n in zip(axes, [1000, 10000]):
        fc = checks["outputs"][str(n)]["face_counts"]
        counts = [fc[str(i)] for i in range(1, 7)]
        exp = n / 6.0
        ax.bar(range(1, 7), counts, color="#70ad47", alpha=0.85)
        ax.axhline(exp, color="red", linestyle="--", linewidth=1, label=f"expected {exp:.1f}")
        ax.set_title(f"dice 1..6 face counts (n={n})")
        ax.set_xlabel("face"); ax.set_ylabel("count"); ax.set_xticks(range(1, 7)); ax.legend(fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "dice_face_counts.png", dpi=160); plt.close(fig)

    # Autocorrelation 10000
    vals = load_digits(10000)
    ac = autocorr_series(vals, 50)
    threshold = 1.96 / math.sqrt(len(vals))
    plt.figure(figsize=(8, 4))
    plt.bar(range(1, 51), ac, color="#5b9bd5")
    plt.axhline(threshold, color="red", linestyle="--", linewidth=1, label="±1.96/sqrt(n)")
    plt.axhline(-threshold, color="red", linestyle="--", linewidth=1)
    plt.xlabel("lag"); plt.ylabel("Pearson autocorrelation")
    plt.title("IceCube dice (n=10000): autocorrelation lags 1..50")
    plt.legend(fontsize=8); plt.tight_layout(); plt.savefig(FIG / "dice_autocorr.png", dpi=160); plt.close()

    # Per-DOM face count heatmap-ish grouped bars
    doms = checks["per_dom"]["doms"]
    plt.figure(figsize=(9, 4.5))
    width = 0.12
    xs = np.arange(6)
    for i, d in enumerate(doms):
        if d.get("status") != "generated":
            continue
        counts = [d["face_counts"][str(f)] for f in range(1, 7)]
        plt.bar(xs + (i - 2.0) * width, counts, width=width, label=f"DOM{i+1} ({d['dom_x_m']},{d['dom_y_m']},{d['dom_z_m']})")
    plt.axhline(1000 / 6.0, color="black", linestyle="--", linewidth=1)
    plt.xticks(xs, [str(i) for i in range(1, 7)])
    plt.xlabel("face"); plt.ylabel("count (n=1000 per DOM)")
    plt.title("Dice face counts generated separately from top 5 DOMs (LargeNChSample)")
    plt.legend(fontsize=6, ncol=2); plt.tight_layout(); plt.savefig(FIG / "dom_dice_face_counts.png", dpi=160); plt.close()


def main() -> int:
    outputs = {}
    for n in (1000, 10000):
        vals = load_digits(n)
        outputs[str(n)] = face_stats(vals)
    prefix_consistent = (
        (OUT / "icecube_dice_1000.txt").read_text().strip()
        == (OUT / "icecube_dice_10000.txt").read_text().strip()[:1000])
    per_dom = per_dom_dice_checks(1000, 5)
    raw_ac = raw_signal_autocorr()
    checks = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope": "basic sanity checks only; not a proof of randomness or physical entropy",
        "outputs": outputs,
        "cross_output": {
            "first_1000_of_10000_equals_1000_file": prefix_consistent,
            "note": ("1000 and 10000 outputs share the same raw prefix and fixed salt, so the "
                     "1000-digit output is a prefix of the 10000-digit output; they are not two "
                     "independent physical datasets."),
        },
        "raw_signal": raw_ac,
        "per_dom": per_dom,
    }
    (OUT / "basic_checks.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")

    with open(OUT / "face_counts.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["n_symbols", "face", "count", "expected", "difference"])
        for n in (1000, 10000):
            fc = outputs[str(n)]["face_counts"]
            exp = n / 6.0
            for face in range(1, 7):
                w.writerow([n, face, fc[str(face)], round(exp, 3), round(fc[str(face)] - exp, 3)])

    with open(OUT / "autocorr.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["lag", "autocorr_n10000"])
        vals = load_digits(10000)
        for i, v in enumerate(autocorr_series(vals, 50), start=1):
            w.writerow([i, round(v, 6)])

    with open(OUT / "dom_dice_stats.csv", "w", newline="", encoding="utf-8") as f:
        fields = ["dom_x_m", "dom_y_m", "dom_z_m", "total_hits_in_file", "hits_touched_for_1000_dice",
                  "events_touched_for_1000_dice", "status", "chi2_uniformity", "chi2_uniformity_p",
                  "longest_same_value_run", "autocorr_lag1", "first_20_digits",
                  "face_1", "face_2", "face_3", "face_4", "face_5", "face_6"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for d in per_dom["doms"]:
            row = {k: d.get(k) for k in fields if k not in [f"face_{i}" for i in range(1, 7)]}
            if d.get("status") == "generated":
                for i in range(1, 7):
                    row[f"face_{i}"] = d["face_counts"][str(i)]
            w.writerow(row)

    save_figures(checks)
    print("face counts 1000:", outputs["1000"]["face_counts"],
          "chi2_p=", round(outputs["1000"]["chi2_uniformity_p"], 4))
    print("face counts 10000:", outputs["10000"]["face_counts"],
          "chi2_p=", round(outputs["10000"]["chi2_uniformity_p"], 4))
    print("longest runs:", outputs["1000"]["longest_same_value_run"],
          outputs["10000"]["longest_same_value_run"])
    print("autocorr lag1 10000:", round(outputs["10000"]["autocorr_lag1"], 4),
          "max|lags1-50|", round(outputs["10000"]["autocorr_max_abs_lag1_50"], 4),
          "threshold", round(outputs["10000"]["autocorr_95_threshold"], 4))
    print("raw q/t lag1 autocorr:", round(raw_ac["q_lag1_autocorr"], 4),
          round(raw_ac["t_lag1_autocorr"], 4))
    print("per-DOM status:", [(d["dom_x_m"], d["dom_y_m"], d["status"],
                              d.get("chi2_uniformity_p")) for d in per_dom["doms"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())