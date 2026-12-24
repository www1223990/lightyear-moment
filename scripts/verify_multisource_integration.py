#!/usr/bin/env python3
"""Run and record a real-data smoke verification of the unified multi-source interface.

This script does not synthesize observations or modify source files.  It opens a
fresh temporary state directory per source, generates a short dice sequence from
real observations, checks phase4 output reproduction, verifies insufficient-data
rejection, and writes a JSON report under ``reports/``.
"""
from __future__ import annotations

import hashlib
import json
import platform
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lightyear_moment import __version__
from lightyear_moment.config import PROJECT_ROOT
from lightyear_moment.multisource import (
    SOURCE_NAMES, SOURCE_SPECS, InsufficientSourceData,
    generate_from_source, load_source, preview_source_window, source_summary,
)
from lightyear_moment.multisource.stateful import state_summary


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    out_path = Path(PROJECT_ROOT) / "reports" / "phase5_multisource_verification.json"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results: list[dict[str, Any]] = []
    for name in SOURCE_NAMES:
        spec = SOURCE_SPECS[name]
        kwargs: dict[str, Any] = {}
        if spec.source_class == "event_stream":
            kwargs["icecube_max_events"] = 8
        with tempfile.TemporaryDirectory(prefix=f"phase5_{name}_") as td:
            loaded = load_source(name, **kwargs)
            if not loaded.observations:
                raise RuntimeError(f"no real observations loaded for {name}")
            start = loaded.observations[0].timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            end = loaded.observations[-1].timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            if spec.source_class != "time_series":
                start = "2000-01-01T00:00:00Z"
                end = "2100-01-01T00:00:00Z"
            t0 = time.time()
            preview = preview_source_window(name, start, end, state_dir=td, **kwargs)
            r = generate_from_source(name, start, end, 100, state_dir=td, **kwargs)
            elapsed = round(time.time() - t0, 3)
            summary = state_summary(name, td)
            state_path = Path(r["state_file"])
            results.append({
                "source": name,
                "tier": spec.tier,
                "source_class": spec.source_class,
                "label": spec.label,
                "window_start_utc": start,
                "window_end_utc": end,
                "preview_new_observations": preview["new_observations"],
                "preview_estimated_max_dice_digits_after": preview["estimated_max_dice_digits_after"],
                "new_observations": r["new_timestamps_count"],
                "new_physical_units": r["input_batch"]["new_physical_units"],
                "input_unit_label": r["input_batch"]["input_unit_label"],
                "payload_bytes_ingested": r["input_batch"]["payload_bytes_ingested"],
                "physical_bytes_presented": r["input_batch"]["physical_bytes_presented"],
                "framing_bytes_presented": r["input_batch"]["framing_bytes_presented"],
                "blocks_hashed_this_call": r["blocks_hashed_this_call"],
                "hash_output_bytes_this_call": r["hash_output_bytes_this_call"],
                "digits_generated": r["digits_generated"],
                "digits": r["text"].strip(),
                "output_sha256": r["output_sha256"],
                "counter_start": r["counter_start"],
                "counter_end_exclusive": r["counter_end_exclusive"],
                "segments_total_after": r["segments_total_after"],
                "discarded_tail_bytes_this_call": r["discarded_segment_tail_bytes_this_call"],
                "whitened_bytes_pending_after": r["whitened_bytes_pending_after"],
                "state_file_bytes": state_path.stat().st_size,
                "state_file_sha256": sha256_file(state_path),
                "source_quality": r["source_quality"],
                "source_meta": r["source_meta"],
                "honesty": r["honesty"],
                "elapsed_seconds": elapsed,
                "state_summary": summary,
            })

    # Phase4 exact reproduction.
    with tempfile.TemporaryDirectory(prefix="phase5_repro_") as td:
        repro = generate_from_source("NMDB_OULU", "2000-01-01T00:00:00Z",
                                     "2100-01-01T00:00:00Z", 1000, state_dir=td)
        ref_text = (Path(PROJECT_ROOT) / "phase4" / "common" / "output" /
                    "NMDB_OULU_dice_1000.txt").read_text(encoding="utf-8").strip()
        repro_result = {
            "source": "NMDB_OULU",
            "digits": 1000,
            "output_sha256": repro["output_sha256"],
            "matches_phase4_output_exactly": repro["text"].strip() == ref_text,
            "blocks_hashed_this_call": repro["blocks_hashed_this_call"],
            "counter_end_exclusive": repro["counter_end_exclusive"],
            "new_observations": repro["new_timestamps_count"],
            "segments_total_after": repro["segments_total_after"],
            "reference_file": "phase4/common/output/NMDB_OULU_dice_1000.txt",
        }

    # Insufficient-data guard: no repeated input, no state commit.
    with tempfile.TemporaryDirectory(prefix="phase5_insufficient_") as td:
        try:
            generate_from_source("GOES19_XRSB", "2000-01-01T00:00:00Z",
                                 "2100-01-01T00:00:00Z", 1_000_000, state_dir=td)
            guard = {"rejected": False}
        except InsufficientSourceData as exc:
            guard = {
                "rejected": True,
                "details": exc.details,
                "state_file_created": (Path(td) / "GOES19_XRSB.json").exists(),
            }

    # State recovery: 300+300 in two calls equals one 600 call.
    with tempfile.TemporaryDirectory(prefix="phase5_recover_") as td:
        a = generate_from_source("NMDB_OULU", "2000-01-01T00:00:00Z",
                                 "2100-01-01T00:00:00Z", 300, state_dir=Path(td) / "a")
        b = generate_from_source("NMDB_OULU", "2000-01-01T00:00:00Z",
                                 "2100-01-01T00:00:00Z", 300, state_dir=Path(td) / "a")
        c = generate_from_source("NMDB_OULU", "2000-01-01T00:00:00Z",
                                 "2100-01-01T00:00:00Z", 600, state_dir=Path(td) / "b")
        recovery = {
            "source": "NMDB_OULU",
            "batch_counts": [300, 300],
            "batched_text_equals_oneshot_600": (a["text"].strip() + b["text"].strip()) == c["text"].strip(),
            "first_call_new_observations": a["new_timestamps_count"],
            "second_call_new_observations": b["new_timestamps_count"],
            "second_call_counter_start": b["counter_start"],
            "second_call_counter_end_exclusive": b["counter_end_exclusive"],
            "oneshot_counter_end_exclusive": c["counter_end_exclusive"],
            "counter_continuous_and_nonoverlapping": b["counter_start"] == b["counter_end_exclusive"] == c["counter_end_exclusive"],
            "batched_processed_identities_total": b["total_processed_identities_after"],
            "oneshot_processed_identities_total": c["total_processed_identities_after"],
        }

    report = {
        "schema": "lightyear-moment.phase5.multisource-verification/v1",
        "generated_at_utc": now,
        "package_version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "project_root": str(PROJECT_ROOT),
        "interface": {
            "function": "lightyear_moment.multisource.generate_from_source",
            "state_version": 4,
            "cloud_state_v3_migration_supported": True,
            "whitening_formula": "SHA256(domain_sep || raw_chunk_64B || salt || counter_be64) unchanged",
            "domain_sep_ascii": "pulsar-entropy:v2:whiten:sha256-ctr (legacy cloud label for state/output continuity)",
            "mapping": "lightyear_moment.core.map_digits.generate_dice unchanged",
            "no_repeat_input": True,
            "no_gap_fill": True,
            "interpolation": False,
            "physical_entropy_claim": "not established by this report; counts and hash outputs are not entropy measurements",
        },
        "source_catalog": [source_summary(n, icecube_max_events=8 if SOURCE_SPECS[n].source_class == "event_stream" else None)
                           for n in SOURCE_NAMES],
        "sources_generated": results,
        "phase4_reproduction": repro_result,
        "insufficient_data_guard": guard,
        "state_recovery": recovery,
        "honesty_boundaries": [
            "NMDB Original and SWPC operational GOES JSON are processed data products, not raw detector voltages.",
            "Parkes SUBINT payloads are purified with the existing pipeline before whitening; SUBINT tails are discarded, not filled.",
            "IceCube ODF is triggered/calibrated DOM hit data; frame markers are metadata and never claimed as physical entropy.",
            "Fixed public salt gives deterministic reproducibility; it does not add physical entropy.",
            "Output sequences and state are separate artifacts; these generated sequences are reproducible demonstrations, not proof of unpredictability.",
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"wrote {out_path}")
    print("sources:", len(results), "phase4_repro:", repro_result["matches_phase4_output_exactly"],
          "guard_rejected:", guard.get("rejected"), "recovery_equal:", recovery["batched_text_equals_oneshot_600"])
    for r in results:
        print(f"  {r['source']:24s} tier={r['tier']} obs={r['new_observations']:5d} "
              f"blocks={r['blocks_hashed_this_call']:6d} digits={r['digits_generated']} "
              f"elapsed={r['elapsed_seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())