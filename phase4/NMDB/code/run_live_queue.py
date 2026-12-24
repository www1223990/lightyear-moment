#!/usr/bin/env python3
"""Phase 4: feed ONLY genuinely new NMDB realtime observations into fresh per-station states.

Separate state dir common/state_live_new; PHASE4_NMDB_DATA_MODE=live_new_only makes
load_source_records read NMDB/live/new/<STA>.csv only (no baseline, no historical).
Each observed poll batch is ingested in chronological order; physical inputs,
block hashes and final digits are logged. If fewer digits than 1000/10000 are
supported, output is short and clearly marked; no repetition/back-filling.
"""
from __future__ import annotations
import base64, csv, json, os, sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

PHASE4 = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PHASE4))
from common.generator import stateful_generator as sg

OUT = PHASE4 / "NMDB" / "output"
STATE = PHASE4 / "common" / "state_live_new"
LOGS = PHASE4 / "common" / "logs"
for p in (OUT, STATE, LOGS): p.mkdir(parents=True, exist_ok=True)
STATIONS = {"NMDB_OULU": "OULU", "NMDB_NAIN": "NAIN", "NMDB_APTY": "APTY"}


def iso(dt): return sg.iso_z(dt)


def parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def accepted_count(whitened: bytes):
    return int(sum(1 for b in whitened if b < 252))


def main():
    os.environ["PHASE4_NMDB_DATA_MODE"] = "live_new_only"
    os.environ["PHASE4_STATE_DIR"] = str(STATE)
    log_path = LOGS / "live_new_generation.jsonl"
    if log_path.exists(): log_path.unlink()
    os.environ["PHASE4_GENERATION_LOG"] = str(log_path)
    for src in STATIONS:
        p = STATE / f"{src}.json"
        if p.exists(): p.unlink()
    for old in OUT.glob("NMDB_*_live_new_dice_*.txt"):
        old.unlink()
    summary = {"utc": sg.utc_now_iso(), "data_mode": "live_new_only", "note": "Only NEW NMDB observations (timestamp > run_start and unseen) enter these fresh states; baseline and repeated old downloads excluded. Insufficient observations are NOT padded.", "sources": {}}
    batch_rows = []
    for src, sta in STATIONS.items():
        p = PHASE4 / "NMDB" / "live" / "new" / f"{sta}.csv"
        rows = []
        if p.exists():
            with p.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if r.get("timestamp_utc"):
                        rows.append((parse(r["timestamp_utc"]), float(r["countrate_counts_per_s"]), int(r["first_seen_poll_index"]), r["first_seen_request_utc"]))
        rows.sort(key=lambda x: x[0])
        groups = defaultdict(list)
        for t, v, poll_i, seen in rows:
            groups[poll_i].append((t, v, seen))
        # ingest each poll batch separately; calls chronological
        for poll_i in sorted(groups):
            g = sorted(groups[poll_i], key=lambda x: x[0])
            r = sg.ingest_source_queue(src, g[0][0], g[-1][0])
            batch_rows.append({"source": src, "station": sta, "poll_index_global": poll_i,
                               "first_new_timestamp_utc": iso(g[0][0]), "last_new_timestamp_utc": iso(g[-1][0]),
                               "physical_observations_input": r["new_timestamps_count"],
                               "blocks_hashed_this_batch": r["blocks_hashed_this_call"],
                               "whitened_bytes_available": r["whitened_bytes_available"],
                               "whitened_bytes_pending_after": r["whitened_bytes_pending_after"],
                               "counter_start": r["counter_start"], "counter_end_exclusive": r["counter_end_exclusive"],
                               "pending_raw_bytes_after": r["pending_raw_bytes_after"],
                               "segments_started_this_batch": r["segments_started_this_call"]})
        st = sg.load_state(src, STATE)
        whitened = base64.b64decode(st["whitened_pending_b64"])
        max_digits = accepted_count(whitened)
        result = None; out_txt = None
        if max_digits > 0 and rows:
            result = sg.generate_from_source(src, rows[0][0], rows[-1][0], max_digits)
            out_txt = OUT / f"NMDB_{sta}_live_new_dice_{max_digits}.txt"
            out_txt.write_text(result["text"], encoding="utf-8")
            st = sg.load_state(src, STATE)
        per = {
            "source": src, "station": sta, "new_observations_total": len(rows),
            "distinct_poll_batches_with_new": len(groups),
            "first_new_observation_utc": iso(rows[0][0]) if rows else None,
            "last_new_observation_utc": iso(rows[-1][0]) if rows else None,
            "segments_started_total": len(st["segments"]),
            "blocks_hashed_total": st["blocks_hashed_total"], "next_counter": st["next_counter"],
            "pending_raw_bytes": len(base64.b64decode(st["pending_raw_b64"])),
            "whitened_bytes_total_generated": st["blocks_hashed_total"] * 32,
            "whitened_bytes_pending_after": len(base64.b64decode(st["whitened_pending_b64"])),
            "max_digits_supported_by_new_observations": max_digits,
            "digits_generated": max_digits, "requested_1000_supported": max_digits >= 1000,
            "requested_10000_supported": max_digits >= 10000,
            "output_txt_file": str(out_txt.relative_to(PHASE4)) if out_txt else None,
            "output_sha256": result["output_sha256"] if result else None,
            "note": "No padding: digits are strictly limited by actual new observations; baseline/historical/repeated downloads not used.",
        }
        summary["sources"][src] = per
        print(src, per)
    with (OUT / "live_new_batches.csv").open("w", newline="", encoding="utf-8") as f:
        if batch_rows:
            w = csv.DictWriter(f, fieldnames=list(batch_rows[0].keys())); w.writeheader(); w.writerows(batch_rows)
    (OUT / "live_new_generation_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    flat = [{"source": k, **{kk: (json.dumps(vv, ensure_ascii=False) if isinstance(vv, (dict, list)) else vv) for kk, vv in v.items() if kk != "source"}} for k, v in summary["sources"].items()]
    if flat:
        with (OUT / "live_new_generation_summary.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(flat[0].keys())); w.writeheader(); w.writerows(flat)
    os.environ.pop("PHASE4_STATE_DIR", None); os.environ.pop("PHASE4_GENERATION_LOG", None); os.environ.pop("PHASE4_NMDB_DATA_MODE", None)
    print("wrote", OUT / "live_new_generation_summary.json")


if __name__ == "__main__":
    main()