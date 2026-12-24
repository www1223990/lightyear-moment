#!/usr/bin/env python3
"""Phase 4 SWPC GOES XRS-B availability / latency monitor (small metadata log)."""
from __future__ import annotations
import argparse, csv, hashlib, json, time
from datetime import datetime, timezone
from pathlib import Path
import requests

PHASE4 = Path(__file__).resolve().parents[2]
RAW = PHASE4 / "GOES" / "raw"
OUT = PHASE4 / "GOES" / "output"
for p in (RAW, OUT): p.mkdir(parents=True, exist_ok=True)
SATS = {
    "GOES18_XRSB": ("https://services.swpc.noaa.gov/json/goes/primary/xrays-7-day.json", 18),
    "GOES19_XRSB": ("https://services.swpc.noaa.gov/json/goes/secondary/xrays-7-day.json", 19),
}
FIELDS = ["poll_index", "source", "request_started_utc", "request_finished_utc", "http_status", "latency_s",
          "bytes", "sha256", "total_rows", "xrsb_rows", "xrsb_positive", "xrsb_zero_or_neg",
          "xrsb_contaminated_flag", "latest_time_tag_utc", "latest_observation_age_s", "error"]


def iso_z(dt): return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration-minutes", type=float, default=15.0)
    ap.add_argument("--interval-seconds", type=int, default=30)
    args = ap.parse_args()
    log_path = OUT / "swpc_request_log.csv"
    exists = log_path.exists()
    log_f = log_path.open("a", newline="", encoding="utf-8")
    w = csv.DictWriter(log_f, fieldnames=FIELDS)
    if not exists: w.writeheader(); log_f.flush()
    sess = requests.Session(); sess.headers["User-Agent"] = "Mozilla/5.0 phase4-goes-monitor"
    start = time.monotonic(); deadline = start + args.duration_minutes * 60
    poll = 0
    while time.monotonic() < deadline:
        for src, (url, sat) in SATS.items():
            req_start = datetime.now(timezone.utc)
            rec = {k: "" for k in FIELDS}; rec.update({"poll_index": poll, "source": src, "request_started_utc": iso_z(req_start)})
            try:
                r = sess.get(url, timeout=30)
                finish = datetime.now(timezone.utc)
                rec.update({"http_status": r.status_code, "latency_s": round((finish - req_start).total_seconds(), 3),
                            "bytes": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest()})
                if r.status_code == 200:
                    data = r.json()
                    rows = [x for x in data if x.get("energy") == "0.1-0.8nm" and int(x.get("satellite", sat)) == sat]
                    pos = [x for x in rows if float(x.get("flux", 0)) > 0]
                    zero = [x for x in rows if float(x.get("flux", 0)) <= 0]
                    latest = max((x["time_tag"] for x in rows), default=None)
                    rec.update({"total_rows": len(data), "xrsb_rows": len(rows), "xrsb_positive": len(pos),
                                "xrsb_zero_or_neg": len(zero),
                                "xrsb_contaminated_flag": sum(1 for x in rows if x.get("electron_contaminaton") is True),
                                "latest_time_tag_utc": latest})
                    if latest:
                        t = datetime.fromisoformat(latest.replace("Z", "+00:00"))
                        rec["latest_observation_age_s"] = round((finish - t).total_seconds(), 3)
                else:
                    rec["error"] = f"HTTP {r.status_code}"
            except Exception as e:
                rec.update({"http_status": "ERROR", "error": f"{type(e).__name__}: {e}",
                            "latency_s": round((datetime.now(timezone.utc) - req_start).total_seconds(), 3)})
            rec["request_finished_utc"] = iso_z(datetime.now(timezone.utc))
            w.writerow(rec); log_f.flush()
            print(json.dumps({k: rec[k] for k in ["poll_index", "source", "http_status", "latency_s", "latest_time_tag_utc", "latest_observation_age_s", "error"]}), flush=True)
        poll += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0: break
        time.sleep(min(args.interval_seconds, remaining))
    log_f.close()
    print("SWPC_MONITOR_DONE", poll, "rounds", flush=True)


if __name__ == "__main__":
    main()