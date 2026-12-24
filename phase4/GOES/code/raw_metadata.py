#!/usr/bin/env python3
"""Record raw SWPC GOES JSON provenance: sizes, sha256, mtime-UTC, last time_tag lag."""
from __future__ import annotations
import hashlib, json
from datetime import datetime, timezone
from pathlib import Path

PHASE4 = Path(__file__).resolve().parents[2]
RAW = PHASE4 / "GOES" / "raw"
OUT = PHASE4 / "GOES" / "output"
FILES = ["swpc_goes18_primary_xrays_7day.json", "swpc_goes19_secondary_xrays_7day.json"]


def iso(dt): return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


out = {"created_utc": iso(datetime.now(timezone.utc)), "files": {}}
for fn in FILES:
    p = RAW / fn
    b = p.read_bytes()
    raw = json.loads(b)
    times = sorted(r["time_tag"] for r in raw if r.get("energy") == "0.1-0.8nm")
    mtime = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
    last = datetime.fromisoformat(times[-1].replace("Z", "+00:00"))
    d = {"path": f"GOES/raw/{fn}", "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(),
         "mtime_utc": iso(mtime), "xfactor_rows": len(raw), "xrsb_rows": len(times),
         "first_time_tag_utc": times[0], "last_time_tag_utc": times[-1],
         "file_mtime_minus_last_observation_s": (mtime - last).total_seconds()}
    out["files"][fn] = d
    print(fn, len(b), times[-1], iso(mtime), d["file_mtime_minus_last_observation_s"])
(OUT / "goes_raw_file_meta.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")