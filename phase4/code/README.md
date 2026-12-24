# Phase 4 code map

All scripts are Python 3.12 and use only public data already downloaded under `phase4/`.
Run from the `phase4/` directory unless noted.

## Core generator (unchanged cryptographic core)
- `common/generator/stateful_generator.py` — unified `generate_from_source(source, start_time, end_time, count)` and `ingest_source_queue(...)`; per-source persistent state, monotonic counter, timestamp dedupe, `<f8` little-endian encoding, 60s segmentation, `sha256_counter_whiten_v2` block function, public reproducible salt.
- `common/generator/run_production.py` — five-source 1000 then 10000 digit production from fresh states.
- `common/generator/test_state_and_batch.py` — algorithm equivalence, one-shot vs multi-batch consistency, subprocess state restore, dedupe tests. Uses temporary state files and does not touch production state.
- `common/generator/analysis.py` — digit sequence statistics helpers.
- `common/generator/make_plots.py` — writes all phase4 PNG plots.

## NMDB
- `NMDB/code/fetch_history.py` — NEST 7d/24h Original + 24h Revised Original downloads and raw HTML/meta.
- `NMDB/code/analyze_history.py` — 24h/7d quality metrics, gaps, quartiles, Original vs Revised comparison.
- `NMDB/code/live_collect.py` — resumable 30s realtime collector; baseline rolling hour marked historical; only `timestamp > run_start` and unseen timestamps written to `live/new/`; repeats counted; state in `live/live_state.json`.
- `NMDB/code/analyze_live.py` — baseline/new/repeated-old and latency summary.
- `NMDB/code/run_live_queue.py` — separate `common/state_live_new/` experiment; only live/new observations; each poll batch ingested with counter continuity; outputs only as many digits as whitened pool supports (no padding).

## GOES
- `GOES/code/check_quality.py` — SWPC GOES-18/19 XRS-B quality checks; excludes `flux<=0` / `electron_contaminaton=true`; writes quality JSON/CSV.
- `GOES/code/monitor_swpc.py` — 30s SWPC request monitor log.
- `GOES/code/analyze_requests.py` — request success, latency and latest-observation-age summary.
- `GOES/code/raw_metadata.py` — raw JSON size/sha256/mtime/latest-time_tag lag.

## Entropy initial assessment
- `entropy/assess_entropy.py` — descriptive table (distinct, repeats, autocorrelation, quantization, window shifts, heuristic N_eff). Not a min-entropy or predictability proof.

## Report
- `reports/build_report.py` — builds `reports/phase4_final_report.md` from the verified outputs.
- `common/generator/build_manifest.py` (see below) — creates `MANIFEST.json` and `phase4_deliverables.zip`.

## Re-running analysis only (does not re-run production states)
```bash
python3 NMDB/code/analyze_history.py
python3 NMDB/code/analyze_live.py
python3 NMDB/code/run_live_queue.py
python3 GOES/code/check_quality.py
python3 GOES/code/analyze_requests.py
python3 GOES/code/raw_metadata.py
python3 entropy/assess_entropy.py
python3 common/generator/make_plots.py
python3 reports/build_report.py
```
Do NOT rerun `run_production.py` on the delivered production state: it continues the same stream and would change the 1000/10000 snapshot. To reproduce production from scratch, archive/delete `common/state/` first (only in a copy).
