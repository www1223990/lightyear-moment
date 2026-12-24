#!/usr/bin/env python3
"""Summarize SWPC 30s request monitor log for GOES-18/19 XRS-B."""
from __future__ import annotations
import csv, json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

PHASE4 = Path(__file__).resolve().parents[2]
LOG = PHASE4 / "GOES" / "output" / "swpc_request_log.csv"
OUT = PHASE4 / "GOES" / "output"


def parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def main():
    with LOG.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    times = [parse(r["request_started_utc"]) for r in rows if r.get("request_started_utc")]
    summary = {"created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "monitor_span_seconds_first_to_last_request": (times[-1] - times[0]).total_seconds() if len(times) > 1 else 0.0,
               "rows": len(rows), "sources": {}}
    out_rows = []
    for src in ["GOES18_XRSB", "GOES19_XRSB"]:
        rs = [r for r in rows if r["source"] == src]
        ts = [parse(r["request_started_utc"]) for r in rs if r.get("request_started_utc")]
        lat = [float(r["latency_s"]) for r in rs if r.get("latency_s") not in ("", None)]
        age = [float(r["latest_observation_age_s"]) for r in rs if r.get("latest_observation_age_s") not in ("", None)]
        status = Counter(str(r.get("http_status")) for r in rs)
        ints = [(b - a).total_seconds() for a, b in zip(ts, ts[1:])]
        d = {"source": src, "polls": len(rs), "http_status_counts": dict(status),
             "http_200_rate": status.get("200", 0) / len(rs) if rs else None,
             "failed_polls": len(rs) - status.get("200", 0),
             "request_latency_s": {"min": min(lat) if lat else None, "median": float(np.median(lat)) if lat else None,
                                   "max": max(lat) if lat else None, "mean": float(np.mean(lat)) if lat else None},
             "poll_interval_s": {"min": min(ints) if ints else None, "median": float(np.median(ints)) if ints else None,
                                 "max": max(ints) if ints else None},
             "latest_observation_age_s": {"min": min(age) if age else None, "median": float(np.median(age)) if age else None,
                                          "max": max(age) if age else None, "final": age[-1] if age else None},
             "first_latest_time_tag_utc": rs[0].get("latest_time_tag_utc") if rs else None,
             "final_latest_time_tag_utc": rs[-1].get("latest_time_tag_utc") if rs else None,
             "errors": [r.get("error") for r in rs if r.get("error")]}
        summary["sources"][src] = d
        out_rows.append({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v) for k, v in d.items()})
        print(src, "polls", d["polls"], "200", d["http_200_rate"], "lat median", round(d["request_latency_s"]["median"], 3) if lat else None,
              "age min/med/max", [round(x, 1) for x in (min(age), float(np.median(age)), max(age))] if age else None,
              "final_latest", d["final_latest_time_tag_utc"])
    (OUT / "goes_request_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "goes_request_summary.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys())); w.writeheader(); w.writerows(out_rows)
    print("monitor span s", summary["monitor_span_seconds_first_to_last_request"])


if __name__ == "__main__":
    main()