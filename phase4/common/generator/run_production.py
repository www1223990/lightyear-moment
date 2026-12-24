#!/usr/bin/env python3
"""Generate phase4 1000- and 10000-digit outputs for all five sources via the unified interface.

Fresh phase4 per-source state; algorithm/bytes/rejection unchanged from phase3.
First call ingests the fixed 7-day real window and hashes complete 64B blocks;
second call continues consuming the same state's leftover whitened stream.
"""
from __future__ import annotations
import base64, csv, hashlib, json, os, sys
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

PHASE4 = Path(__file__).resolve().parents[2]
CHAT_ROOT = PHASE4.parent
sys.path.insert(0, str(PHASE4))
from common.generator import stateful_generator as sg
from common.generator.analysis import sequence_statistics, raw_physical_statistics

OUT = PHASE4 / "common" / "output"
STATE = PHASE4 / "common" / "state"
LOGS = PHASE4 / "common" / "logs"
for p in (OUT, STATE, LOGS): p.mkdir(parents=True, exist_ok=True)
NMDB_CUTOFF = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)


def raw_segments_for_source(source):
    records, meta = sg.load_source_records(source)
    if source.startswith("NMDB_"):
        records = [(t, v) for t, v in records if t <= NMDB_CUTOFF]
    slices, vals, cur = [], [], []
    for dt, v in records:
        if cur and (dt - cur[-1][0]).total_seconds() != 60:
            slices.append((start_idx := len(vals) - len(cur), len(vals)))
            cur = []
        if not cur:
            start_idx = len(vals)
        cur.append((dt, v)); vals.append(v)
    if cur:
        slices.append((start_idx, len(vals)))
    return records, vals, slices, meta


def main():
    for src in sg.SOURCES:
        p = STATE / f"{src}.json"
        if p.exists(): p.unlink()
    logp = LOGS / "generation_log.jsonl"
    if logp.exists(): logp.unlink()
    os.environ["PHASE4_STATE_DIR"] = str(STATE)
    os.environ["PHASE4_GENERATION_LOG"] = str(logp)
    summary = {"utc": sg.utc_now_iso(), "unified_interface": "generate_from_source(source, start_time, end_time, count)",
               "salt_derivation": sg.SALT_DERIVATION, "public_repro_salt_hex": sg.PUBLIC_REPRO_SALT.hex(),
               "domain_sep_ascii": sg.STAGE2_WHITEN_DOMAIN.decode("ascii"), "input_encoding": sg.ENCODING,
               "note": "Phase4 fresh states; NMDB window fixed to freshly downloaded 7-day Original ending 2026-12-24T03:00Z; GOES window ending 2026-12-24T03:36Z; 1000 and 10000 are successive segments of one per-source stream.",
               "sources": {}}
    rows = []
    for src in sg.SOURCES:
        records, vals, slices, meta = raw_segments_for_source(src)
        first_ts, last_ts = records[0][0], records[-1][0]
        r1000 = sg.generate_from_source(src, first_ts, last_ts, 1000)
        f1000 = OUT / f"{src}_dice_1000.txt"; f1000.write_text(r1000["text"], encoding="utf-8")
        r10000 = sg.generate_from_source(src, first_ts, last_ts, 10000)
        f10000 = OUT / f"{src}_dice_10000.txt"; f10000.write_text(r10000["text"], encoding="utf-8")
        st = sg.load_state(src, STATE)
        rawstats = raw_physical_statistics(vals, slices)
        a, b = [], []
        for s, e in slices:
            v = vals[s:e]
            if len(v) > 2:
                a.extend(v[:-1]); b.extend(v[1:])
        rawstats["raw_segment_lag1_autocorr_pooled_within_segments"] = float(np.corrcoef(a, b)[0, 1]) if len(a) > 2 else None
        per = {"source": src, "source_meta": meta, "time_range_utc": [sg.iso_z(first_ts), sg.iso_z(last_ts)],
               "outputs": {}, "state_final_summary": {
                   "next_counter": st["next_counter"], "blocks_hashed_total": st["blocks_hashed_total"],
                   "raw_values_ingested_total": st["raw_values_ingested_total"], "segments_total": len(st["segments"]),
                   "processed_timestamps_total": len(st["processed_timestamps"]), "total_digits_generated": st["total_digits_generated"],
                   "pending_raw_bytes": len(base64.b64decode(st["pending_raw_b64"])),
                   "whitened_pending_bytes": len(base64.b64decode(st["whitened_pending_b64"])),
                   "discarded_segment_tail_bytes_total": st["discarded_segment_tail_bytes_total"],
                   "segment_boundaries": [{"segment_id": x["segment_id"], "start_timestamp_utc": x["start_timestamp_utc"],
                                           "end_timestamp_utc": x["end_timestamp_utc"], "values_ingested": x["values_ingested"],
                                           "blocks_hashed": x["blocks_hashed"], "counter_start": x["counter_start"],
                                           "counter_end_exclusive": x["counter_end_exclusive"],
                                           "discarded_tail_bytes": x["discarded_tail_bytes"]} for x in st["segments"]]},
               "raw_physical_statistics": rawstats}
        for n, r, f in [(1000, r1000, f1000), (10000, r10000, f10000)]:
            digits = [int(c) for c in f.read_text().strip()]
            assert len(digits) == n and set(digits) <= set(range(1, 7))
            s = sequence_statistics(digits)
            row = {"source": src, "count": n, "txt_file": str(f.relative_to(PHASE4)),
                   "txt_sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "digits_len": len(digits),
                   "all_in_1_to_6": s["all_in_1_to_6"],
                   "count_1": s["counts"]["1"], "count_2": s["counts"]["2"], "count_3": s["counts"]["3"],
                   "count_4": s["counts"]["4"], "count_5": s["counts"]["5"], "count_6": s["counts"]["6"],
                   "proportion_1": s["proportions"]["1"], "proportion_2": s["proportions"]["2"], "proportion_3": s["proportions"]["3"],
                   "proportion_4": s["proportions"]["4"], "proportion_5": s["proportions"]["5"], "proportion_6": s["proportions"]["6"],
                   "chi2_uniform": s["chi2_uniform"], "chi2_uniform_pvalue": s["chi2_uniform_pvalue"],
                   "longest_continuous_run_value": s["max_continuous_run"]["value"],
                   "longest_continuous_run_length": s["max_continuous_run"]["length"],
                   "longest_repeated_substring_length": s["longest_repeated_substring_length"],
                   "repeated_12gram_types": s["repeated_12gram_types"], "lag1_autocorr": s["lag1_autocorr"],
                   "max_abs_autocorr_lag_1_to_10": json.dumps(s["max_abs_autocorr_lag_1_to_10"], ensure_ascii=False),
                   "half_tvd": s["first_half_vs_second_half"].get("total_variation_distance_between_halves"),
                   "half_chi2_p": s["first_half_vs_second_half"].get("p_value"),
                   "raw_values_available": len(vals), "raw_segments": len(slices),
                   "raw_segment_lag1_mean": rawstats.get("raw_segment_lag1_autocorr_mean"),
                   "raw_segment_lag1_pooled_within_segments": rawstats.get("raw_segment_lag1_autocorr_pooled_within_segments"),
                   "counter_start": r["counter_start"], "counter_end_exclusive": r["counter_end_exclusive"],
                   "blocks_hashed_this_call": r["blocks_hashed_this_call"], "new_timestamps_this_call": r["new_timestamps_count"],
                   "whitened_bytes_available": r["whitened_bytes_available"], "whitened_bytes_consumed": r["whitened_bytes_consumed"],
                   "whitened_bytes_pending_after": r["whitened_bytes_pending_after"], "output_sha256": r["output_sha256"]}
            rows.append(row)
            per["outputs"][str(n)] = {"file": row["txt_file"], "sha256_file": row["txt_sha256"], "output_sha256_from_generator": r["output_sha256"],
                                      "count": n, "counter_start": r["counter_start"], "counter_end_exclusive": r["counter_end_exclusive"],
                                      "blocks_hashed_this_call": r["blocks_hashed_this_call"], "new_timestamps_this_call": r["new_timestamps_count"],
                                      "whitened_bytes_available": r["whitened_bytes_available"], "whitened_bytes_consumed": r["whitened_bytes_consumed"],
                                      "whitened_bytes_pending_after": r["whitened_bytes_pending_after"], "sequence_statistics": s}
        summary["sources"][src] = per
        print(src, "1000 counter", r1000["counter_start"], r1000["counter_end_exclusive"], "new", r1000["new_timestamps_count"],
              "| 10000 counter", r10000["counter_start"], r10000["counter_end_exclusive"], "final", st["next_counter"], "processed", len(st["processed_timestamps"]))
    with (OUT / "digit_statistics_phase4.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    (OUT / "phase4_generation_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT / "digit_statistics_phase4.csv")

if __name__ == "__main__":
    main()
