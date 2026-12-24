#!/usr/bin/env python3
"""Analyze phase4 NMDB realtime long-running capture: baseline vs new vs repeated old."""
from __future__ import annotations
import csv, json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

PHASE4 = Path(__file__).resolve().parents[2]
LIVE = PHASE4 / "NMDB" / "live"
OUT = PHASE4 / "NMDB" / "output"
OUT.mkdir(parents=True, exist_ok=True)
STATIONS = ["OULU", "NAIN", "APTY"]


def parse_ts(s):
    s = s.strip().replace(" ", "T")
    if not s: return None
    if s.endswith("Z"): s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt): return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_rows(path):
    if not path.exists(): return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main():
    state = json.loads((LIVE / "live_state.json").read_text(encoding="utf-8"))
    polls = read_rows(LIVE / "polling_log.csv")
    # polls can be mid-session (state exists without session summary yet)
    poll_times = [parse_ts(p["request_started_utc"]) for p in polls if p.get("request_started_utc")]
    req_int = [(b - a).total_seconds() for a, b in zip(poll_times, poll_times[1:])]
    lat = [float(p["latency_s"]) for p in polls if p.get("latency_s") not in ("", None)]
    status_counts = Counter(str(p.get("http_status")) for p in polls)
    n200 = status_counts.get("200", 0)
    summary = {
        "created_utc": iso(datetime.now(timezone.utc)),
        "run_start_utc": state["run_start_utc"], "baseline_captured_utc": state.get("baseline_captured_utc"),
        "state_updated_utc": state.get("updated_utc"),
        "polls_completed_total": int(state.get("polls_completed_total", len(polls))),
        "polls_in_log": len(polls), "http_status_counts": dict(status_counts), "http_200_rate": n200 / len(polls) if polls else None,
        "request_latency_s": {"min": min(lat) if lat else None, "median": float(np.median(lat)) if lat else None,
                              "max": max(lat) if lat else None, "mean": float(np.mean(lat)) if lat else None},
        "actual_monitoring_seconds_first_to_last_request": (poll_times[-1] - poll_times[0]).total_seconds() if len(poll_times) > 1 else 0.0,
        "request_interval_s": {"min": min(req_int) if req_int else None, "median": float(np.median(req_int)) if req_int else None,
                               "max": max(req_int) if req_int else None, "mean": float(np.mean(req_int)) if req_int else None},
        "baseline_definition": "complete rolling-hour snapshot at first launch; all rows origin=baseline; historical",
        "new_definition": "observation timestamp strictly > run_start_utc and never seen before (baseline or new); origin=new",
        "old_definition": "rows downloaded again that are in baseline/new or timestamp <= run_start_utc; counted, never appended",
        "sessions_recorded_in_state": state.get("sessions", []),
        "stations": {},
    }
    new_rows_all = []
    for st in STATIONS:
        base = read_rows(LIVE / "baseline" / f"{st}.csv")
        new = read_rows(LIVE / "new" / f"{st}.csv")
        bts = [parse_ts(r["timestamp_utc"]) for r in base]
        nts = [parse_ts(r["timestamp_utc"]) for r in new]
        dups_new = len(nts) - len(set(nts))
        dups_base = len(bts) - len(set(bts))
        base_gaps = [g for g in [int((b - a).total_seconds()) for a, b in zip(bts, bts[1:])] if g != 60]
        new_gaps = [g for g in [int((b - a).total_seconds()) for a, b in zip(nts, nts[1:])] if g != 60]
        # new rows per poll
        per_poll = Counter(int(r["first_seen_poll_index"]) for r in new)
        nzp = [int(p["poll_index_global"]) for p in polls if int(p.get(f"{st}_new_unique_rows") or 0) > 0]
        new_per_poll_list = [int(p.get(f"{st}_new_unique_rows") or 0) for p in polls]
        # old rows downloaded per poll
        old_per_poll = [int(p.get(f"{st}_old_rows_in_file") or 0) for p in polls]
        # latest observation age per poll
        ages = []
        for p in polls:
            latest = parse_ts(p.get(f"{st}_latest_observation_utc", ""))
            req = parse_ts(p.get("request_started_utc", ""))
            if latest and req:
                ages.append((req - latest).total_seconds())
        new_ages = [float(r["observation_age_s"]) for r in new if r.get("observation_age_s") not in ("", None)]
        station = {
            "baseline_rows": len(base), "baseline_duplicate_timestamps": dups_base,
            "baseline_first_timestamp_utc": iso(bts[0]) if bts else None, "baseline_last_timestamp_utc": iso(bts[-1]) if bts else None,
            "baseline_non_60s_gaps": len(base_gaps), "baseline_values_distinct": len(set(r["countrate_counts_per_s"] for r in base)),
            "new_rows": len(new), "new_duplicate_timestamps": dups_new,
            "new_first_timestamp_utc": iso(nts[0]) if nts else None, "new_last_timestamp_utc": iso(nts[-1]) if nts else None,
            "new_non_60s_gaps": len(new_gaps), "new_values_distinct": len(set(r["countrate_counts_per_s"] for r in new)),
            "polls_with_new": len(nzp), "max_new_rows_in_single_poll": max(new_per_poll_list) if new_per_poll_list else 0,
            "new_rows_per_poll_distribution": dict(Counter(new_per_poll_list)),
            "repeated_old_rows_downloaded_total": sum(old_per_poll),
            "repeated_old_rows_downloaded_min_max_per_poll": [min(old_per_poll), max(old_per_poll)] if old_per_poll else None,
            "latest_observation_age_s": {"min": min(ages) if ages else None, "median": float(np.median(ages)) if ages else None,
                                         "max": max(ages) if ages else None, "final": ages[-1] if ages else None},
            "new_row_first_seen_age_s": {"min": min(new_ages) if new_ages else None, "median": float(np.median(new_ages)) if new_ages else None,
                                         "max": max(new_ages) if new_ages else None},
            "estimated_minutes_covered_by_new": len(new),
            "new_per_hour_rate_observed": len(new) / (summary["actual_monitoring_seconds_first_to_last_request"] / 3600.0) if summary["actual_monitoring_seconds_first_to_last_request"] > 0 else None,
        }
        summary["stations"][st] = station
        new_rows_all.extend([{**r, "station": st} for r in new])
        print(st, "baseline", len(base), "new", len(new), "dups", dups_new, "old_downloaded", sum(old_per_poll), "new age median", station["new_row_first_seen_age_s"]["median"])
    # baseline + new coverage
    (OUT / "nmdb_live_report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if new_rows_all:
        with (OUT / "nmdb_live_new_rows.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(new_rows_all[0].keys())); w.writeheader(); w.writerows(new_rows_all)
    flat = []
    for st, s in summary["stations"].items():
        flat.append({"station": st, **{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v) for k, v in s.items()}})
    with (OUT / "nmdb_live_stats.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(flat[0].keys())); w.writeheader(); w.writerows(flat)
    print("wrote", OUT / "nmdb_live_report.json", "monitoring_s", summary["actual_monitoring_seconds_first_to_last_request"])


if __name__ == "__main__":
    main()