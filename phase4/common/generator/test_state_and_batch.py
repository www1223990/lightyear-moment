#!/usr/bin/env python3
"""Phase 4 verification: original-algorithm equivalence, batch consistency, state restore, dedupe."""
from __future__ import annotations
import hashlib, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
from datetime import datetime, timezone

PHASE4 = Path(__file__).resolve().parents[2]
CHAT_ROOT = PHASE4.parent
if str(CHAT_ROOT) not in sys.path:
    sys.path.insert(0, str(CHAT_ROOT))
if str(PHASE4) not in sys.path:
    sys.path.insert(0, str(PHASE4))
from common.generator import stateful_generator as sg
from pulsar_entropy.config import STAGE2_WHITEN_DOMAIN
from pulsar_entropy.core.whiten import sha256_counter_whiten_v2
from pulsar_entropy.core.map_digits import generate_dice

OUT = PHASE4 / "common" / "logs"
OUT.mkdir(parents=True, exist_ok=True)


def iso(dt): return sg.iso_z(dt)

HIST_CUTOFF = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)


def load_test_records(source):
    records, meta = sg.load_source_records(source)
    if source.startswith("NMDB_"):
        records = [(t, v) for t, v in records if t <= HIST_CUTOFF]
    return records, meta


def reset_dir(p: Path):
    if p.exists(): shutil.rmtree(p)
    p.mkdir(parents=True, exist_ok=True)


def test_original_equivalence():
    records, meta = load_test_records("NMDB_OULU")
    vals = [v for _, v in records[:800]]  # exactly 100 blocks
    raw = b"".join(sg.encode_float64_le(v) for v in vals)
    nbytes = 100 * 32
    w_orig, info = sha256_counter_whiten_v2(raw, nbytes, salt=sg.PUBLIC_REPRO_SALT, domain_sep=STAGE2_WHITEN_DOMAIN)
    w_new, info_new = sg.sha256_counter_whiten_v2_with_start_counter(raw, nbytes, start_counter=0)
    whitened_equal = w_orig == w_new
    # stateful adapter over first 800 values -> first 1000 digits must equal generate_dice on original whitened bytes
    orig_dice = generate_dice(w_orig, None, take_from_index=1, take_count=1000)
    orig_digits = "".join(map(str, [int(v) for v in orig_dice["values"]]))
    td = PHASE4 / "common" / "state" / "_test_original_equiv"
    reset_dir(td); os.environ["PHASE4_STATE_DIR"] = str(td)
    os.environ["PHASE4_GENERATION_LOG"] = str(OUT / "test_original_equiv_generation.jsonl")
    r = sg.generate_from_source("NMDB_OULU", records[0][0], records[799][0], 1000)
    digits_equal = r["text"].strip() == orig_digits
    return {"test": "original_function_equivalence", "whitened_bytes_equal_to_pulsar_entropy_v2": whitened_equal,
            "digits_1000_equal_to_generate_dice_on_original_whitened": digits_equal,
            "original_whitened_sha256": hashlib.sha256(w_orig).hexdigest(),
            "new_whitened_sha256": hashlib.sha256(w_new).hexdigest(),
            "original_digits_sha256": hashlib.sha256((orig_digits + "\n").encode()).hexdigest(),
            "stateful_digits_sha256": r["output_sha256"],
            "counter_start": r["counter_start"], "counter_end_exclusive": r["counter_end_exclusive"],
            "blocks_hashed": r["blocks_hashed_this_call"], "new_values": r["new_timestamps_count"]}


def core_state(s):
    keys = ["next_counter", "blocks_hashed_total", "raw_values_ingested_total", "segments_started_total",
            "current_segment_id", "current_segment_last_timestamp_utc", "discarded_segment_tail_bytes_total",
            "pending_raw_b64", "processed_timestamps", "whitened_pending_b64", "total_digits_generated", "segments"]
    return {k: s.get(k) for k in keys}


def run_oneshot_vs_batch(source: str, total_count: int, counts: list[int], base: Path):
    records, _ = load_test_records(source)
    n = len(records); cuts = [0, n // 3, 2 * n // 3, n]
    assert len(counts) == 3 and sum(counts) == total_count
    # one-shot
    sd_a = base / f"{source}_{total_count}_oneshot"; reset_dir(sd_a)
    os.environ["PHASE4_STATE_DIR"] = str(sd_a); os.environ["PHASE4_GENERATION_LOG"] = str(OUT / "test_batch_oneshot_generation.jsonl")
    a = sg.generate_from_source(source, records[0][0], records[-1][0], total_count)
    state_a = json.loads((sd_a / f"{source}.json").read_text())
    # batches
    sd_b = base / f"{source}_{total_count}_batched"; reset_dir(sd_b)
    os.environ["PHASE4_STATE_DIR"] = str(sd_b); os.environ["PHASE4_GENERATION_LOG"] = str(OUT / "test_batch_batched_generation.jsonl")
    parts = []; combined = ""; counters = []
    for k in range(3):
        rows = records[cuts[k]:cuts[k + 1]]
        r = sg.generate_from_source(source, rows[0][0], rows[-1][0], counts[k])
        parts.append({"batch": k + 1, "start_utc": iso(rows[0][0]), "end_utc": iso(rows[-1][0]),
                      "count": counts[k], "new_timestamps": r["new_timestamps_count"],
                      "counter_start": r["counter_start"], "counter_end_exclusive": r["counter_end_exclusive"],
                      "output_sha256": r["output_sha256"], "digits_preview": r["text"][:20]})
        combined += r["text"].strip(); counters.append((r["counter_start"], r["counter_end_exclusive"]))
    state_b = json.loads((sd_b / f"{source}.json").read_text())
    exact_digits = (a["text"].strip() == combined)
    state_equal = core_state(state_a) == core_state(state_b)
    # counter intervals across batches must be non-overlapping and increasing
    monotonic = all(counters[i][1] <= counters[i + 1][0] for i in range(len(counters) - 1))
    return {"source": source, "count": total_count, "batch_counts": counts,
            "oneshot_digits_sha256": a["output_sha256"], "batched_digits_sha256": hashlib.sha256((combined + "\n").encode()).hexdigest(),
            "digits_exactly_equal": exact_digits, "state_core_equal": state_equal,
            "batch_counters_monotonic_nonoverlapping": monotonic,
            "batch_counters": [{"batch": i + 1, "counter_start": c[0], "counter_end_exclusive": c[1]} for i, c in enumerate(counters)],
            "oneshot_counter_end": state_a["next_counter"], "batched_counter_end": state_b["next_counter"],
            "oneshot_blocks": state_a["blocks_hashed_total"], "batched_blocks": state_b["blocks_hashed_total"],
            "oneshot_segments": state_a["segments_started_total"], "batched_segments": state_b["segments_started_total"],
            "oneshot_discarded_tail": state_a["discarded_segment_tail_bytes_total"],
            "batched_discarded_tail": state_b["discarded_segment_tail_bytes_total"],
            "oneshot_processed_timestamps": len(state_a["processed_timestamps"]),
            "batched_processed_timestamps": len(state_b["processed_timestamps"]),
            "partial_batches": parts}


def test_state_restore(base: Path):
    source = "NMDB_OULU"; records, _ = load_test_records(source); n = len(records)
    rows = records
    # one-shot 2000 digits over 3 thirds
    sd_ref = base / "restore_ref"; reset_dir(sd_ref)
    os.environ["PHASE4_STATE_DIR"] = str(sd_ref); os.environ["PHASE4_GENERATION_LOG"] = str(OUT / "test_restore_ref_generation.jsonl")
    ref = sg.generate_from_source(source, rows[0][0], rows[-1][0], 2000)
    sd = base / "restore_proc"; reset_dir(sd)
    log = OUT / "test_restore_generation.jsonl"
    code = (
        "import sys, json, os; sys.path.insert(0, %r); sys.path.insert(0, %r); "
        "from common.generator import stateful_generator as sg; "
        "r = sg.generate_from_source(%r, %r, %r, 1000); "
        "print(json.dumps({'digits': r['text'].strip(), 'counter_start': r['counter_start'], 'counter_end_exclusive': r['counter_end_exclusive'], 'new_timestamps': r['new_timestamps_count'], 'state': %r and None}))"
    )
    # two separate subprocesses to really exit and reload state from disk
    def call_sub(start, end):
        script = ("import sys, json; sys.path.insert(0, %r); sys.path.insert(0, %r); "
                  "from common.generator import stateful_generator as sg; "
                  "r = sg.generate_from_source('NMDB_OULU', %r, %r, 1000); "
                  "print(json.dumps({'digits': r['text'].strip(), 'counter_start': r['counter_start'], "
                  "'counter_end_exclusive': r['counter_end_exclusive'], 'new_timestamps': r['new_timestamps_count'], "
                  "'state_file': r['state_file'], 'pending_raw': r['pending_raw_bytes_after'], 'whitened_pending': r['whitened_bytes_pending_after']}))"
                  ) % (str(CHAT_ROOT), str(PHASE4), start, end)
        env = os.environ.copy(); env["PHASE4_STATE_DIR"] = str(sd); env["PHASE4_GENERATION_LOG"] = str(log)
        out = subprocess.check_output([sys.executable, "-c", script], env=env, text=True)
        return json.loads(out.strip().splitlines()[-1])
    # first process: ingest first third with enough blocks (1000 digits needs ~768 values; n/3 > 2000)
    p1 = call_sub(iso(rows[0][0]), iso(rows[n // 3][0]))
    st_mid = json.loads((sd / f"{source}.json").read_text())
    # second process must have enough new values: use remainder (n//3+1..end)
    p2 = call_sub(iso(rows[n // 3 + 1][0]), iso(rows[-1][0]))
    combined = p1["digits"] + p2["digits"]
    st_end = json.loads((sd / f"{source}.json").read_text())
    return {"test": "state_restore_two_separate_processes", "reference_digits_sha256": ref["output_sha256"],
            "restored_combined_digits_sha256": hashlib.sha256((combined + "\n").encode()).hexdigest(),
            "digits_exactly_equal": combined == ref["text"].strip(),
            "counter_after_process1": st_mid["next_counter"], "counter_after_process2": st_end["next_counter"],
            "reference_counter_end": sg.load_state(source, sd_ref)["next_counter"],
            "counter_restored_and_continuous": st_mid["next_counter"] == p1["counter_end_exclusive"] and p2["counter_start"] == st_mid["next_counter"],
            "process1": p1, "process2": p2,
            "state_file_path": str(sd / f"{source}.json"),
            "processed_timestamps": len(st_end["processed_timestamps"])}


def test_dedupe(base: Path):
    sd = base / "dedupe"; reset_dir(sd)
    os.environ["PHASE4_STATE_DIR"] = str(sd); os.environ["PHASE4_GENERATION_LOG"] = str(OUT / "test_dedupe_generation.jsonl")
    records, _ = load_test_records("NMDB_OULU")
    first = sg.ingest_source_queue("NMDB_OULU", records[0][0], records[79][0])  # 80 values -> 10 blocks
    st1 = json.loads((sd / "NMDB_OULU.json").read_text())
    second = sg.ingest_source_queue("NMDB_OULU", records[0][0], records[79][0])  # same range again
    st2 = json.loads((sd / "NMDB_OULU.json").read_text())
    # also querying an overlapping range with only a few new timestamps
    third = sg.ingest_source_queue("NMDB_OULU", records[40][0], records[119][0])
    st3 = json.loads((sd / "NMDB_OULU.json").read_text())
    return {"test": "timestamp_dedupe", "first_ingest_new": first["new_timestamps_count"],
            "second_ingest_same_range_new": second["new_timestamps_count"],
            "processed_count_unchanged": len(st1["processed_timestamps"]) == len(st2["processed_timestamps"]),
            "next_counter_unchanged_on_duplicate": st1["next_counter"] == st2["next_counter"],
            "processed_count_after_overlap": len(st3["processed_timestamps"]),
            "overlap_only_new": third["new_timestamps_count"],
            "expected_overlap_only_new": 40,
            "overlap_new_equals_expected": third["new_timestamps_count"] == 40,
            "total_ingested_after": st3["raw_values_ingested_total"]}


def main():
    base = PHASE4 / "common" / "state" / "_tests"
    reset_dir(base)
    results = {"utc": sg.utc_now_iso(), "algorithm_equivalence": test_original_equivalence(), "batch_consistency": [], "state_restore": None, "dedupe": None}
    for source in sg.SOURCES:
        results["batch_consistency"].append(run_oneshot_vs_batch(source, 1000, [300, 300, 400], base))
        results["batch_consistency"].append(run_oneshot_vs_batch(source, 10000, [3000, 3000, 4000], base))
    results["state_restore"] = test_state_restore(base)
    results["dedupe"] = test_dedupe(base)
    # cleanup test state dirs but keep summary; reset env
    import shutil
    shutil.rmtree(base, ignore_errors=True)
    shutil.rmtree(PHASE4 / "common" / "state" / "_test_original_equiv", ignore_errors=True)
    os.environ.pop("PHASE4_STATE_DIR", None); os.environ.pop("PHASE4_GENERATION_LOG", None)
    all_ok = (results["algorithm_equivalence"]["whitened_bytes_equal_to_pulsar_entropy_v2"] and
              results["algorithm_equivalence"]["digits_1000_equal_to_generate_dice_on_original_whitened"] and
              all(x["digits_exactly_equal"] and x["state_core_equal"] and x["batch_counters_monotonic_nonoverlapping"] for x in results["batch_consistency"]) and
              results["state_restore"]["digits_exactly_equal"] and results["state_restore"]["counter_restored_and_continuous"] and
              results["dedupe"]["second_ingest_same_range_new"] == 0 and results["dedupe"]["processed_count_unchanged"] and results["dedupe"]["next_counter_unchanged_on_duplicate"])
    results["all_pass"] = bool(all_ok)
    (OUT / "consistency_and_state_tests.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    rows = []
    for x in results["batch_consistency"]:
        rows.append({"source": x["source"], "count": x["count"], "batch_counts": "/".join(map(str, x["batch_counts"])),
                     "digits_exactly_equal": x["digits_exactly_equal"], "state_core_equal": x["state_core_equal"],
                     "counter_end": x["batched_counter_end"], "oneshot_sha256": x["oneshot_digits_sha256"],
                     "batched_sha256": x["batched_digits_sha256"], "monotonic": x["batch_counters_monotonic_nonoverlapping"]})
    import csv
    with (OUT / "batch_consistency_results.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    print(json.dumps({"all_pass": all_ok, "algorithm": results["algorithm_equivalence"], "batch": rows,
                      "restore_equal": results["state_restore"]["digits_exactly_equal"],
                      "restore_counter": results["state_restore"]["counter_restored_and_continuous"],
                      "dedupe": results["dedupe"]}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
