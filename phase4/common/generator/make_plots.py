#!/usr/bin/env python3
"""Phase 4 plots (English labels to avoid font issues): NMDB 24h/7d, live progress, GOES quality, digits, entropy."""
from __future__ import annotations
import csv, json, os, time
os.environ["TZ"] = "UTC0"
time.tzset()
from datetime import datetime, timedelta, timezone
from matplotlib.ticker import FuncFormatter
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

PHASE4 = Path(__file__).resolve().parents[2]
NM_PLOTS = PHASE4 / "NMDB" / "output" / "plots"; NM_PLOTS.mkdir(parents=True, exist_ok=True)
GO_PLOTS = PHASE4 / "GOES" / "output" / "plots"; GO_PLOTS.mkdir(parents=True, exist_ok=True)
CM_PLOTS = PHASE4 / "common" / "output" / "plots"; CM_PLOTS.mkdir(parents=True, exist_ok=True)
EN_PLOTS = PHASE4 / "entropy" / "plots"; EN_PLOTS.mkdir(parents=True, exist_ok=True)
def fmt_mdhm(x, pos=None):
    return (datetime(1970, 1, 1) + timedelta(days=float(x))).strftime("%m-%d %H:%M")


def fmt_hm(x, pos=None):
    return (datetime(1970, 1, 1) + timedelta(days=float(x))).strftime("%H:%M")


def set_short_ticks(ax, tmin, tmax, n=5):
    a = mdates.date2num(pd.Timestamp(tmin)); b = mdates.date2num(pd.Timestamp(tmax))
    ax.set_xticks(np.linspace(a, b, n))
    ax.xaxis.set_major_formatter(FuncFormatter(fmt_hm))


plt.rcParams.update({"figure.dpi": 150, "axes.grid": True, "grid.alpha": 0.25, "font.size": 9})


def ts(s): return pd.to_datetime(s, utc=True).tz_convert(None)


def nmdb_history():
    fig, axes = plt.subplots(3, 1, figsize=(11, 8.5), sharex=True)
    for ax, st, color in zip(axes, ["OULU", "NAIN", "APTY"], ["#1f77b4", "#d62728", "#2ca02c"]):
        df = pd.read_csv(PHASE4 / "NMDB" / "historical" / f"{st}_24h_original.csv"); df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
        ax.plot(df["timestamp_utc"], df["countrate_counts_per_s"], lw=0.8, color=color)
        ax.set_ylabel("counts / s")
        miss = 1441 - len(df)
        ax.set_title(f"{st} - 24h Original (NEST 1-min countrate), rows={len(df)}, missing={miss} min", loc="left", fontsize=10)
    axes[-1].xaxis.set_major_formatter(FuncFormatter(fmt_mdhm))
    axes[-1].set_xlabel("UTC (2026-12-23 03:00 to 2026-12-24 03:00)")
    fig.suptitle("NMDB NEST Original 24h window: raw observations, gaps left unfilled", fontsize=12)
    fig.tight_layout(); fig.savefig(NM_PLOTS / "nmdb_24h_original.png"); plt.close(fig)

    fig, axes = plt.subplots(3, 1, figsize=(11, 8.5), sharex=True)
    for ax, st, color in zip(axes, ["OULU", "NAIN", "APTY"], ["#1f77b4", "#d62728", "#2ca02c"]):
        df = pd.read_csv(PHASE4 / "NMDB" / "historical" / f"{st}_7d_original.csv"); df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
        ax.plot(df["timestamp_utc"], df["countrate_counts_per_s"], lw=0.45, color=color)
        ax.set_ylabel("counts / s")
        ax.set_title(f"{st} - 7d Original, rows={len(df)}, missing={10081-len(df)} min", loc="left", fontsize=10)
    axes[-1].xaxis.set_major_formatter(FuncFormatter(fmt_mdhm))
    axes[-1].set_xlabel("UTC (2026-12-17 03:00 to 2026-12-24 03:00)")
    fig.suptitle("NMDB NEST Original 7d window: 1-minute countrate (NAIN has large missing intervals)", fontsize=12)
    fig.tight_layout(); fig.savefig(NM_PLOTS / "nmdb_7d_original.png"); plt.close(fig)

    # quartile window boxes, split raw rows into 4 equal-count groups
    fig, axes = plt.subplots(2, 3, figsize=(12, 6.2))
    for row_i, label in enumerate(["24h_original", "7d_original"]):
        for col_i, st in enumerate(["OULU", "NAIN", "APTY"]):
            ax = axes[row_i, col_i]
            df = pd.read_csv(PHASE4 / "NMDB" / "historical" / f"{st}_{label}.csv")
            v = df["countrate_counts_per_s"].to_numpy()
            groups = np.array_split(v, 4)
            ax.boxplot(groups, tick_labels=["Q1", "Q2", "Q3", "Q4"], showfliers=False, patch_artist=True,
                       boxprops=dict(facecolor="#9ecae1", alpha=0.7))
            ax.set_title(f"{st} {label}", fontsize=9)
            ax.set_ylabel("counts / s")
    fig.suptitle("NMDB countrate distribution across 4 equal-count time quartiles (raw values)", fontsize=12)
    fig.tight_layout(); fig.savefig(NM_PLOTS / "nmdb_quartile_distributions.png"); plt.close(fig)


def nmdb_live():
    report = json.loads((PHASE4 / "NMDB" / "output" / "nmdb_live_report.json").read_text(encoding="utf-8"))
    polls = pd.read_csv(PHASE4 / "NMDB" / "live" / "polling_log.csv"); polls["request_started_utc"] = pd.to_datetime(polls["request_started_utc"], utc=True).dt.tz_convert(None)
    fig, axes = plt.subplots(3, 1, figsize=(11, 9), sharex=True)
    colors = {"OULU": "#1f77b4", "NAIN": "#d62728", "APTY": "#2ca02c"}
    # cumulative new observations
    t0 = ts(report["run_start_utc"])
    for st in ["OULU", "NAIN", "APTY"]:
        p = PHASE4 / "NMDB" / "live" / "new" / f"{st}.csv"
        df = pd.read_csv(p) if p.exists() else pd.DataFrame()
        if len(df): df["first_seen_request_utc"] = pd.to_datetime(df["first_seen_request_utc"], utc=True).dt.tz_convert(None)
        if len(df):
            df = df.sort_values("first_seen_request_utc")
            cum = np.arange(1, len(df) + 1)
            axes[0].step(df["first_seen_request_utc"], cum, where="post", label=f"{st} (n={len(df)})", color=colors[st])
        else:
            axes[0].plot([], [], label=f"{st} (n=0)", color=colors[st])
    axes[0].set_ylabel("cumulative NEW observations")
    axes[0].legend(loc="upper left", fontsize=8)
    axes[0].set_title(f"NMDB realtime capture: actual monitored span = {report['actual_monitoring_seconds_first_to_last_request']/60:.1f} min "
                      f"({report['polls_in_log']} polls, HTTP 200 rate={report['http_200_rate']*100:.1f}%)", loc="left", fontsize=10)
    for st in ["OULU", "NAIN", "APTY"]:
        axes[1].plot(polls["request_started_utc"], polls[f"{st}_new_unique_rows"], marker="o", ms=3, lw=0.8, label=st, color=colors[st])
        axes[2].plot(polls["request_started_utc"], polls["latency_s"], marker=".", ms=3, lw=0.8, label=st, color=colors[st])
    axes[1].set_ylabel("new rows in poll")
    axes[1].legend(fontsize=8); axes[1].set_title("New unique observations received per 30s poll (only timestamp > run_start and unseen)", loc="left", fontsize=9)
    axes[2].set_ylabel("HTTP request latency (s)")
    axes[2].set_title("Realtime request latency", loc="left", fontsize=9)
    axes[2].set_xlabel("UTC")
    set_short_ticks(axes[2], polls["request_started_utc"].min(), polls["request_started_utc"].max(), 5)
    fig.tight_layout(); fig.savefig(NM_PLOTS / "nmdb_live_progress.png"); plt.close(fig)

    # observation age per poll
    fig, ax = plt.subplots(figsize=(11, 3.8))
    for st in ["OULU", "NAIN", "APTY"]:
        col = f"{st}_latest_observation_utc"
        if col in polls:
            latest = pd.to_datetime(polls[col], utc=True).dt.tz_convert(None)
            age = (polls["request_started_utc"] - latest).dt.total_seconds() / 60
            ax.plot(polls["request_started_utc"], age, marker=".", ms=3, lw=0.8, label=st, color=colors[st])
    ax.set_ylabel("latest observation age (minutes)")
    ax.set_xlabel("UTC")
    set_short_ticks(ax, polls["request_started_utc"].min(), polls["request_started_utc"].max(), 5)
    ax.legend(fontsize=8); ax.set_title("NMDB realtime latest observation age at each poll", loc="left", fontsize=10)
    fig.tight_layout(); fig.savefig(NM_PLOTS / "nmdb_live_observation_age.png"); plt.close(fig)


def goes():
    raw18 = json.loads((PHASE4 / "GOES" / "raw" / "swpc_goes18_primary_xrays_7day.json").read_text())
    raw19 = json.loads((PHASE4 / "GOES" / "raw" / "swpc_goes19_secondary_xrays_7day.json").read_text())
    fig, axes = plt.subplots(2, 1, figsize=(11, 7.4), sharex=True)
    for ax, raw, sat, name in zip(axes, [raw18, raw19], [18, 19], ["GOES-18 XRS-B (primary)", "GOES-19 XRS-B (secondary)"]):
        valid_t, valid_v, bad_t = [], [], []
        prev_valid_t = None
        for r in raw:
            if r.get("energy") != "0.1-0.8nm" or int(r.get("satellite", sat)) != sat: continue
            t = ts(r["time_tag"]); v = float(r["flux"]); flag = r.get("electron_contaminaton") is True
            if flag or v <= 0:
                bad_t.append(t)
            else:
                if prev_valid_t is not None and (t - prev_valid_t).total_seconds() > 120:
                    valid_t.append(prev_valid_t + pd.Timedelta(minutes=1)); valid_v.append(np.nan)
                valid_t.append(t); valid_v.append(v); prev_valid_t = t
        ax.plot(valid_t, valid_v, lw=0.65, color="#1f77b4", label=f"valid positive values (n={len(valid_v) - sum(1 for z in valid_v if z != z)})")
        if bad_t:
            ax.scatter(bad_t, [1e-8] * len(bad_t), marker="x", s=9, color="red", label=f"flux<=0 / flagged (n={len(bad_t)}, excluded)")
        ax.set_yscale("log"); ax.set_ylabel("XRS-B flux (W/m^2)")
        ax.set_title(name, loc="left", fontsize=10); ax.legend(fontsize=8, loc="upper right")
    axes[-1].xaxis.set_major_formatter(FuncFormatter(fmt_mdhm))
    axes[-1].set_xlabel("UTC (SWPC 7-day JSON, operational 1-minute averages)")
    fig.suptitle("GOES XRS-B 0.1-0.8 nm operational data: invalid zeros excluded, no interpolation", fontsize=12)
    fig.tight_layout(); fig.savefig(GO_PLOTS / "goes_xrsb_flux_quality.png"); plt.close(fig)

    # GOES request monitor
    p = PHASE4 / "GOES" / "output" / "swpc_request_log.csv"
    if p.exists():
        df = pd.read_csv(p); df["request_started_utc"] = pd.to_datetime(df["request_started_utc"], utc=True).dt.tz_convert(None)
        fig, axes = plt.subplots(2, 1, figsize=(11, 6), sharex=True)
        for src, color in [("GOES18_XRSB", "#1f77b4"), ("GOES19_XRSB", "#d62728")]:
            d = df[df["source"] == src]
            axes[0].plot(d["request_started_utc"], d["latency_s"], marker=".", ms=3, lw=0.8, label=src, color=color)
            axes[1].plot(d["request_started_utc"], d["latest_observation_age_s"] / 60, marker=".", ms=3, lw=0.8, label=src, color=color)
        axes[0].set_ylabel("HTTP latency (s)"); axes[0].legend(fontsize=8); axes[0].set_title("SWPC XRS-B request latency", loc="left", fontsize=9)
        axes[1].set_ylabel("latest observation age (min)"); axes[1].set_title("SWPC latest time_tag age at each poll", loc="left", fontsize=9)
        axes[1].set_xlabel("UTC")
        set_short_ticks(axes[1], df["request_started_utc"].min(), df["request_started_utc"].max(), 5)
        fig.suptitle(f"GOES SWPC 30s request monitor: HTTP 200 rate={100*(df['http_status']==200).mean():.1f}%, polls={df['poll_index'].nunique()}", fontsize=11)
        fig.tight_layout(); fig.savefig(GO_PLOTS / "swpc_request_monitor.png"); plt.close(fig)


def digits():
    df = pd.read_csv(PHASE4 / "common" / "output" / "digit_statistics_phase4.csv")
    d = df[df["count"] == 10000].copy()
    labels = [s.replace("_", "\n") for s in d["source"]]
    x = np.arange(len(d)); width = 0.12
    fig, ax = plt.subplots(figsize=(11, 5))
    for i in range(1, 7):
        ax.bar(x + (i - 3.5) * width, d[f"count_{i}"], width=width * 0.9, label=str(i))
    ax.axhline(10000 / 6, ls="--", lw=1, color="black", label="expected 1666.7")
    ax.set_xticks(x); ax.set_xticklabels(labels, fontsize=8); ax.set_ylabel("digit count in 10000 digits")
    ax.set_title("Phase 4 digit counts (10000 digits per source, generated from real observations)", fontsize=11)
    ax.legend(ncol=7, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.14))
    fig.tight_layout(); fig.savefig(CM_PLOTS / "digits_10000_distribution.png"); plt.close(fig)


def entropy():
    p = PHASE4 / "entropy" / "entropy_initial_assessment.csv"
    if not p.exists(): return
    df = pd.read_csv(p)
    df["label"] = df["source"].str.replace("NMDB_", "").str.replace("_XRSB", "") + "\n" + df["dataset"].str.replace("NMDB ", "").str.replace("GOES SWPC 1-minute operational XRS-B", "GOES 7d")
    x = np.arange(len(df))
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8))
    axes[0].bar(x - 0.2, df["distinct_valid_values"] / df["valid_observations"], width=0.4, label="distinct / valid N", color="#4c72b0")
    axes[0].bar(x + 0.2, df["effective_independent_ratio_heuristic"], width=0.4, label="N_eff(AR1) / valid N", color="#dd8452")
    axes[0].set_xticks(x); axes[0].set_xticklabels(df["label"], fontsize=7); axes[0].set_ylabel("ratio"); axes[0].set_ylim(0, 1.05)
    axes[0].legend(fontsize=8); axes[0].set_title("Distinct-value fraction vs heuristic AR(1) effective fraction", fontsize=9)
    axes[1].bar(x, df["lag1_within_segments"], color="#55a868")
    axes[1].set_xticks(x); axes[1].set_xticklabels(df["label"], fontsize=7); axes[1].set_ylabel("lag-1 autocorrelation")
    axes[1].set_ylim(0, 1.05); axes[1].set_title("Within-segment lag-1 autocorrelation (raw observations)", fontsize=9)
    fig.suptitle("Initial descriptive entropy-relevant assessment — NOT entropy bits, NOT unpredictability proof", fontsize=11)
    fig.tight_layout(); fig.savefig(EN_PLOTS / "entropy_overview.png"); plt.close(fig)


if __name__ == "__main__":
    nmdb_history(); nmdb_live(); goes(); digits(); entropy()
    print("plots written")