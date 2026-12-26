"""Tests for the fifth-stage unified persistent-state multi-source interface."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lightyear_moment.config import PROJECT_ROOT, STAGE2_WHITEN_DOMAIN
from lightyear_moment.core.map_digits import generate_dice
from lightyear_moment.core.whiten import sha256_counter_whiten_v2
from lightyear_moment.multisource import (
    LEGACY_WHITEN_DOMAIN, PUBLIC_REPRO_SALT, SOURCE_NAMES, SOURCE_SPECS,
    InsufficientSourceData, OutOfOrderIngestError,
    generate_from_source, load_source, load_state, preview_source_window,
    source_summary, state_summary,
)
from lightyear_moment.multisource.stateful import hash_block_with_counter

WIDE_START = "2000-01-01T00:00:00Z"
WIDE_END = "2100-01-01T00:00:00Z"


class TestMultiSourceUnified(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_source_catalog_tiers_and_real_availability(self):
        self.assertEqual(len(SOURCE_NAMES), 10)
        self.assertEqual({n for n, s in SOURCE_SPECS.items() if s.tier == "A"},
                         {"NMDB_OULU", "NMDB_APTY", "GOES18_XRSB"})
        self.assertEqual({n for n, s in SOURCE_SPECS.items() if s.tier == "B"},
                         {"PARKES_J0437_PSRFITS", "PARKES_J1022_PSRFITS",
                          "ICECUBE_ODF_QT", "ICECUBE_ODF_IC59_RUN115150",
                          "ICECUBE_ODF_RUN121585"})
        self.assertEqual({n for n, s in SOURCE_SPECS.items() if s.tier == "C"},
                         {"NMDB_NAIN", "GOES19_XRSB"})

        goes18 = source_summary("GOES18_XRSB")
        self.assertTrue(goes18["available"])
        self.assertEqual(goes18["quality"]["invalid_zero_or_negative"], 0)
        self.assertEqual(goes18["quality"]["invalid_electron_contaminated"], 0)
        self.assertEqual(goes18["observations"], 10077)

        goes19 = source_summary("GOES19_XRSB")
        self.assertTrue(goes19["available"])
        # 1434 electron-contaminated zeros + 1 unflagged zero excluded.
        self.assertEqual(goes19["quality"]["invalid_electron_contaminated"], 1434)
        self.assertEqual(goes19["quality"]["invalid_zero_or_negative"], 1)
        self.assertEqual(goes19["observations"], 8641)
        obs19 = load_source("GOES19_XRSB").observations
        self.assertTrue(all(o.payload_kind == "float64_le" for o in obs19))
        # Decode float64 payloads and verify no invalid non-positive value entered.
        import struct
        self.assertTrue(all(struct.unpack("<d", o.payload)[0] > 0 for o in obs19[:50]))

        for station in ("OULU", "APTY", "NAIN"):
            s = source_summary(f"NMDB_{station}")
            self.assertTrue(s["available"])
            self.assertEqual(s["quality"]["invalid_rows"], 0)
            self.assertGreater(s["observations"], 6000)

        p43 = source_summary("PARKES_J0437_PSRFITS")
        self.assertTrue(p43["available"])
        self.assertEqual(p43["observations"], 4)
        p10 = source_summary("PARKES_J1022_PSRFITS")
        self.assertTrue(p10["available"])
        self.assertEqual(p10["observations"], 3)

        ice = source_summary("ICECUBE_ODF_QT", icecube_max_events=4)
        self.assertTrue(ice["available"])
        self.assertEqual(ice["observations"], 4)
        self.assertTrue(ice["quality"]["scan_limit_reached"])
        self.assertGreater(ice["quality"]["physical_q_t_bytes"], 0)

    def test_phase4_reproduction_and_legacy_domain(self):
        state_dir = self.base / "state_repro"
        r = generate_from_source("NMDB_OULU", WIDE_START, WIDE_END, 1000, state_dir=state_dir)
        self.assertEqual(r["output_sha256"],
                         "851b366ee485f5592e14e46e4e77311763551cda16f3e993f49cbd66b341ea21")
        ref = (Path(PROJECT_ROOT) / "phase4" / "common" / "output" /
               "NMDB_OULU_dice_1000.txt").read_text(encoding="utf-8").strip()
        self.assertEqual(r["text"].strip(), ref)
        self.assertEqual(r["counter_start"], 0)
        self.assertEqual(r["blocks_hashed_this_call"], r["counter_end_exclusive"])
        self.assertGreater(r["blocks_hashed_this_call"], 1000)
        self.assertEqual(r["new_timestamps_count"], 10109)
        self.assertEqual(r["total_processed_identities_after"], 10109)
        self.assertGreaterEqual(r["segments_total_after"], 2)  # gap between 7d and live tail
        self.assertEqual(r["source_meta"]["data_mode"], "original_plus_live")
        self.assertEqual(r["algorithm"]["domain_sep_ascii"], LEGACY_WHITEN_DOMAIN.decode("ascii"))
        self.assertTrue(r["honesty"]["core_whitening_unchanged"])
        self.assertTrue(r["honesty"]["core_mapping_unchanged"])
        self.assertFalse(r["honesty"]["interpolation"])

        # Block function exactly equals unchanged core v2 with same domain/salt.
        block = bytes(range(64))
        direct = hashlib.sha256()
        direct.update(LEGACY_WHITEN_DOMAIN)
        direct.update(block)
        direct.update(PUBLIC_REPRO_SALT)
        direct.update((123).to_bytes(8, "big"))
        self.assertEqual(hash_block_with_counter(block, 123), direct.digest())
        w, _ = sha256_counter_whiten_v2(block, 32, salt=PUBLIC_REPRO_SALT,
                                        domain_sep=LEGACY_WHITEN_DOMAIN)
        self.assertEqual(w, hash_block_with_counter(block, 0))
        # Local pulsar pipeline's v1 label remains untouched.
        self.assertEqual(STAGE2_WHITEN_DOMAIN, b"lightyear-moment:v1:whiten:sha256-ctr")
        # Rejection mapping unchanged.
        m = generate_dice(bytes([0, 1, 2, 251, 252, 253]), None, take_count=4)
        self.assertEqual([int(v) for v in m["values"]], [1, 2, 3, 6])

    def test_batch_consistency_restart_and_cli_subprocess(self):
        one = self.base / "oneshot"
        r1 = generate_from_source("NMDB_OULU", WIDE_START, WIDE_END, 1000, state_dir=one)
        self.assertEqual(r1["total_digits_generated_after"], 1000)

        batched = self.base / "batched"
        parts = []
        new_counts = []
        for cnt in (300, 300, 400):
            r = generate_from_source("NMDB_OULU", WIDE_START, WIDE_END, cnt, state_dir=batched)
            parts.append(r["text"].strip())
            new_counts.append(r["new_timestamps_count"])
            if len(new_counts) > 1:
                self.assertEqual(r["counter_start"], r["counter_end_exclusive"])
        self.assertEqual("".join(parts), r1["text"].strip())
        self.assertEqual(new_counts, [10109, 0, 0])
        st_one = load_state("NMDB_OULU", one)
        st_batched = load_state("NMDB_OULU", batched)
        core_keys = ("next_counter", "blocks_hashed_total", "raw_values_ingested_total",
                     "segments_started_total", "current_segment_id",
                     "current_segment_last_timestamp_utc", "pending_raw_b64",
                     "processed_identities", "whitened_pending_b64",
                     "discarded_segment_tail_bytes_total", "segments",
                     "total_digits_generated")
        for key in core_keys:
            self.assertEqual(st_batched[key], st_one[key], f"core state field differs: {key}")
        summary = state_summary("NMDB_OULU", batched)
        self.assertEqual(summary["processed_identities_total"], 10109)
        self.assertEqual(summary["total_digits_generated"], 1000)
        self.assertEqual(summary["next_counter"], r1["counter_end_exclusive"])
        self.assertGreater(summary["max_dice_digits_available_now"], 0)

        # Genuine process restart via CLI: two separate Python processes.
        cli_state = self.base / "cli_state"
        out1 = self.base / "cli_1.txt"
        out2 = self.base / "cli_2.txt"
        rp1 = self.base / "cli_1.json"
        rp2 = self.base / "cli_2.json"
        for out, rep in ((out1, rp1), (out2, rp2)):
            cp = subprocess.run(
                [sys.executable, "-m", "lightyear_moment", "multisource",
                 "--source", "NMDB_OULU", "--start", WIDE_START, "--end", WIDE_END,
                 "--count", "300", "--state-dir", str(cli_state),
                 "--out", str(out), "--report", str(rep)],
                cwd=str(PROJECT_ROOT), capture_output=True, text=True, check=False,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
        rep2 = json.loads(rp2.read_text(encoding="utf-8"))
        self.assertEqual(rep2["new_timestamps_count"], 0)
        self.assertEqual(rep2["total_processed_identities_after"], 10109)
        self.assertEqual(len((out1).read_text(encoding="utf-8").strip()), 300)
        self.assertEqual(len((out2).read_text(encoding="utf-8").strip()), 300)
        r600 = generate_from_source("NMDB_OULU", WIDE_START, WIDE_END, 600,
                                    state_dir=self.base / "ref600")
        self.assertEqual((out1.read_text(encoding="utf-8").strip() +
                          out2.read_text(encoding="utf-8").strip()), r600["text"].strip())
        self.assertEqual(rep2["counter_start"], rep2["counter_end_exclusive"])

    def test_insufficient_rejected_without_repeat_or_state_commit(self):
        state_dir = self.base / "state_insufficient"
        with self.assertRaises(InsufficientSourceData) as ctx:
            generate_from_source("GOES19_XRSB", WIDE_START, WIDE_END, 1_000_000,
                                 state_dir=state_dir)
        details = ctx.exception.details
        self.assertFalse(details["state_committed"])
        self.assertTrue(details["no_repeat_input"])
        self.assertEqual(details["new_observations"], 8641)
        self.assertEqual(details["blocks_hashed_this_call"], 1078)
        self.assertEqual(details["hash_output_bytes_this_call"], 1078 * 32)
        self.assertGreater(details["digits_available_from_unprocessed_whitened_bytes"], 30000)
        self.assertFalse((state_dir / "GOES19_XRSB.json").exists())

        ok = generate_from_source("GOES19_XRSB", WIDE_START, WIDE_END, 10, state_dir=state_dir)
        self.assertEqual(len(ok["digits"]), 10)
        self.assertEqual(ok["new_timestamps_count"], 8641)
        state_file = state_dir / "GOES19_XRSB.json"
        before = sha256_file(state_file)
        counter_before = ok["counter_end_exclusive"]
        with self.assertRaises(InsufficientSourceData) as ctx2:
            generate_from_source("GOES19_XRSB", WIDE_START, WIDE_END, 1_000_000,
                                 state_dir=state_dir)
        self.assertEqual(ctx2.exception.details["new_observations"], 0)
        self.assertFalse(ctx2.exception.details["state_committed"])
        self.assertEqual(sha256_file(state_file), before)
        self.assertEqual(load_state("GOES19_XRSB", state_dir)["next_counter"], counter_before)

        dup = generate_from_source("GOES19_XRSB", WIDE_START, WIDE_END, 10, state_dir=state_dir)
        self.assertEqual(dup["new_timestamps_count"], 0)
        self.assertEqual(dup["duplicates_skipped_in_window"], 8641)
        self.assertEqual(dup["counter_start"], counter_before)
        self.assertEqual(dup["counter_end_exclusive"], counter_before)

    def test_nmdb_gap_segmentation_and_no_fill(self):
        state_dir = self.base / "state_nain"
        r = generate_from_source("NMDB_NAIN", WIDE_START, WIDE_END, 0, state_dir=state_dir)
        self.assertEqual(r["status"], "ingested_only")
        st = load_state("NMDB_NAIN", state_dir)
        obs = load_source("NMDB_NAIN").observations
        self.assertEqual(len(st["processed_identities"]), len(obs))
        self.assertGreater(len(st["segments"]), 10)
        self.assertEqual(sum(int(s["observations_ingested"]) for s in st["segments"]), len(obs))
        self.assertEqual(sum(int(s["blocks_hashed"]) for s in st["segments"]), st["blocks_hashed_total"])
        self.assertGreater(st["discarded_segment_tail_bytes_total"], 0)
        # Every segment with multiple observations must be contiguous at 60-second cadence.
        from datetime import datetime
        for seg in st["segments"]:
            a = datetime.fromisoformat(seg["start_timestamp_utc"].replace("Z", "+00:00"))
            b = datetime.fromisoformat(seg["end_timestamp_utc"].replace("Z", "+00:00"))
            self.assertEqual((b - a).total_seconds(),
                             60.0 * (int(seg["observations_ingested"]) - 1))
        preview = preview_source_window("NMDB_NAIN", WIDE_START, WIDE_END,
                                        state_dir=state_dir)
        self.assertEqual(preview["new_observations"], 0)
        self.assertEqual(preview["duplicates_skipped"], len(obs))

    def test_psrfits_identity_new_only_and_insufficient(self):
        state_dir = self.base / "state_parkes"
        r = generate_from_source("PARKES_J0437_PSRFITS", WIDE_START, WIDE_END, 20,
                                 state_dir=state_dir)
        self.assertEqual(r["new_timestamps_count"], 4)
        self.assertEqual(r["segments_total_after"], 4)
        self.assertEqual(len(r["digits"]), 20)
        sha = r["source_meta"]["psrfits_file_sha256"]
        for seg in load_state("PARKES_J0437_PSRFITS", state_dir)["segments"]:
            self.assertEqual(seg["segment_kind"], "single_subintegration")
            self.assertRegex(seg["start_identity"], rf"^psrfits:{sha}:subint:\d+$")
        self.assertGreater(r["blocks_hashed_this_call"], 100000)
        self.assertGreater(r["hash_output_bytes_this_call"], r["blocks_hashed_this_call"] * 31)
        # Only 4 new observations; second identical window ingests none and adds no counter blocks.
        r2 = generate_from_source("PARKES_J0437_PSRFITS", WIDE_START, WIDE_END, 20,
                                  state_dir=state_dir)
        self.assertEqual(r2["new_timestamps_count"], 0)
        self.assertEqual(r2["counter_start"], r2["counter_end_exclusive"])
        state_file = state_dir / "PARKES_J0437_PSRFITS.json"
        before = sha256_file(state_file)
        with self.assertRaises(InsufficientSourceData):
            generate_from_source("PARKES_J0437_PSRFITS", WIDE_START, WIDE_END, 100_000_000,
                                 state_dir=state_dir)
        self.assertEqual(sha256_file(state_file), before)
        self.assertEqual(len(load_state("PARKES_J0437_PSRFITS", state_dir)["segments"]), 4)

    def test_icecube_identity_event_segments_resume_and_no_repeat(self):
        state_dir = self.base / "state_ice"
        r = generate_from_source("ICECUBE_ODF_QT", WIDE_START, WIDE_END, 20,
                                 state_dir=state_dir, icecube_max_events=8)
        self.assertEqual(r["new_timestamps_count"], 8)
        self.assertEqual(r["segments_total_after"], 8)
        self.assertEqual(len(r["digits"]), 20)
        sha = r["source_meta"]["odf_file_sha256"]
        self.assertEqual(r["input_batch"]["framing_bytes_presented"], 8 * 56)
        self.assertGreater(r["input_batch"]["physical_bytes_presented"], 100000)
        st = load_state("ICECUBE_ODF_QT", state_dir)
        ids = set(st["processed_identities"])
        self.assertEqual(len(ids), 8)
        for seg in st["segments"]:
            self.assertEqual(seg["segment_kind"], "single_event")
            self.assertRegex(seg["start_identity"], rf"^icecube:{sha}:event:\d+:\d+$")
        self.assertEqual(len({s["start_identity"] for s in st["segments"]}), 8)

        r_same = generate_from_source("ICECUBE_ODF_QT", WIDE_START, WIDE_END, 20,
                                      state_dir=state_dir, icecube_max_events=8)
        self.assertEqual(r_same["new_timestamps_count"], 0)
        self.assertEqual(r_same["duplicates_skipped_in_window"], 8)
        self.assertEqual(r_same["counter_start"], r_same["counter_end_exclusive"])
        counter_after_8 = r_same["counter_end_exclusive"]

        # Larger scan limit sees 12 events; only the 4 never-seen tail events are ingested.
        r_more = generate_from_source("ICECUBE_ODF_QT", WIDE_START, WIDE_END, 20,
                                      state_dir=state_dir, icecube_max_events=12)
        self.assertEqual(r_more["new_timestamps_count"], 4)
        self.assertEqual(r_more["duplicates_skipped_in_window"], 8)
        self.assertEqual(r_more["counter_start"], counter_after_8)
        self.assertGreater(r_more["counter_end_exclusive"], counter_after_8)
        st2 = load_state("ICECUBE_ODF_QT", state_dir)
        self.assertEqual(len(st2["processed_identities"]), 12)
        self.assertEqual(len(set(st2["processed_identities"])), 12)
        self.assertEqual(len(st2["segments"]), 12)

        fresh = self.base / "state_ice_insufficient"
        with self.assertRaises(InsufficientSourceData) as ctx:
            generate_from_source("ICECUBE_ODF_QT", WIDE_START, WIDE_END, 100_000_000,
                                 state_dir=fresh, icecube_max_events=8)
        self.assertEqual(ctx.exception.details["new_observations"], 8)
        self.assertFalse((fresh / "ICECUBE_ODF_QT.json").exists())

    def test_icecube_additional_local_odf_sources_are_selectable(self):
        """The two extra local ODF samples are distinct real event streams."""
        expected = {
            "ICECUBE_ODF_QT": "f3886f083596e3c2cd541ff7786bd5ac8a0d6d760acec42b777ce385d3e6ba60",
            "ICECUBE_ODF_IC59_RUN115150": "a8ffca3722b2a75db23dc30466ae989d65e9a64afe2490665b3967984b02e367",
            "ICECUBE_ODF_RUN121585": "4e380dd9400a53b9d35c7f601036f7a50f0fe925d03a1b120ce1647c2d4a4966",
        }
        for source, sha in expected.items():
            summary = source_summary(source, icecube_max_events=4)
            self.assertTrue(summary["available"], summary.get("error"))
            self.assertEqual(summary["quality"]["events_loaded"], 4)
            self.assertTrue(summary["quality"]["scan_limit_reached"])
            self.assertGreater(summary["quality"]["physical_q_t_bytes"], 0)
            self.assertEqual(summary["meta"]["odf_file_sha256"], sha)
            self.assertEqual(summary["data_role"], "archive")
            self.assertFalse(summary["online_supported"])

        # Each extra sample can drive the unified persistent-state generator and
        # gets its own identity namespace bound to its ODF file SHA-256.
        for source in ("ICECUBE_ODF_IC59_RUN115150", "ICECUBE_ODF_RUN121585"):
            state_dir = self.base / f"state_{source}"
            r = generate_from_source(source, WIDE_START, WIDE_END, 20,
                                     state_dir=state_dir, icecube_max_events=4)
            self.assertEqual(r["new_timestamps_count"], 4)
            self.assertEqual(len(r["digits"]), 20)
            self.assertEqual(r["source_meta"]["odf_file_sha256"], expected[source])
            state = load_state(source, state_dir)
            self.assertEqual(len(state["processed_identities"]), 4)
            self.assertTrue(all(identity.startswith(f"icecube:{expected[source]}:event:")
                                for identity in state["processed_identities"]))
            # Repeating the same window does not re-ingest or repeat input.
            r2 = generate_from_source(source, WIDE_START, WIDE_END, 20,
                                      state_dir=state_dir, icecube_max_events=4)
            self.assertEqual(r2["new_timestamps_count"], 0)
            self.assertEqual(r2["counter_start"], r2["counter_end_exclusive"])

    def test_cloud_state_v3_migration_and_out_of_order_rejection(self):
        state_dir = self.base / "state_migrate"
        state_dir.mkdir()
        src = (Path(PROJECT_ROOT) / "phase4" / "common" / "state" / "NMDB_NAIN.json")
        shutil.copy2(src, state_dir / "NMDB_NAIN.json")
        old = json.loads(src.read_text(encoding="utf-8"))
        st = load_state("NMDB_NAIN", state_dir)
        self.assertEqual(st["state_version"], 4)
        self.assertEqual(st["next_counter"], old["next_counter"])
        self.assertEqual(len(st["processed_identities"]), len(old["processed_timestamps"]))
        self.assertNotIn("processed_timestamps", st)
        self.assertEqual(st["tier"], "C")
        # A window entirely inside already-processed history must ingest 0.
        r = generate_from_source("NMDB_NAIN", "2026-12-17T03:00:00Z",
                                 "2026-12-18T03:00:00Z", 0, state_dir=state_dir)
        self.assertEqual(r["new_timestamps_count"], 0)
        self.assertGreater(r["duplicates_skipped_in_window"], 0)
        self.assertEqual(r["counter_start"], r["counter_end_exclusive"])
        self.assertEqual(r["total_processed_identities_after"], len(old["processed_timestamps"]))

        # Ingest a later real window, then reject an older not-yet-ingested window.
        state_ooo = self.base / "state_ooo"
        generate_from_source("NMDB_OULU", "2026-12-18T00:00:00Z", "2026-12-18T01:00:00Z", 0,
                             state_dir=state_ooo)
        before = sha256_file(state_ooo / "NMDB_OULU.json")
        with self.assertRaises(OutOfOrderIngestError):
            generate_from_source("NMDB_OULU", "2026-12-17T03:00:00Z", "2026-12-17T04:00:00Z", 0,
                                 state_dir=state_ooo)
        self.assertEqual(sha256_file(state_ooo / "NMDB_OULU.json"), before)

    def test_output_formats_decimal_dice_range_and_validation(self):
        state_dir = self.base / "state_formats"
        dec = generate_from_source(
            "NMDB_OULU", WIDE_START, WIDE_END, 32, state_dir=state_dir,
            out_format="decimal")
        self.assertEqual(dec["out_format"], "decimal")
        self.assertEqual(len(dec["digits"]), 32)
        self.assertEqual(len(dec["text"].strip()), 32)
        self.assertTrue(all(0 <= int(v) <= 9 for v in dec["digits"]))
        self.assertEqual(
            dec["mapping"]["function"],
            "lightyear_moment.core.map_digits.generate_decimal_digits")
        self.assertTrue(dec["mapping"]["preserve_leading_zeros"])

        rng = generate_from_source(
            "NMDB_OULU", WIDE_START, WIDE_END, 24, state_dir=state_dir,
            out_format="range", range_min=10, range_max=25)
        self.assertEqual(rng["out_format"], "range")
        self.assertEqual(rng["range_min"], 10)
        self.assertEqual(rng["range_max"], 25)
        self.assertEqual(len(rng["digits"]), 24)
        self.assertTrue(all(10 <= int(v) <= 25 for v in rng["digits"]))
        self.assertEqual(len(rng["text"].strip().split()), 24)
        self.assertEqual(
            rng["mapping"]["function"],
            "lightyear_moment.core.map_digits.generate_range")

        dice = generate_from_source(
            "NMDB_OULU", WIDE_START, WIDE_END, 16, state_dir=state_dir,
            out_format="dice")
        self.assertEqual(dice["out_format"], "dice")
        self.assertEqual(len(dice["digits"]), 16)
        self.assertTrue(all(1 <= int(v) <= 6 for v in dice["digits"]))

        # Preview is format-aware and remains read-only.
        preview = preview_source_window(
            "NMDB_OULU", WIDE_START, WIDE_END, state_dir=state_dir,
            out_format="decimal")
        self.assertEqual(preview["out_format"], "decimal")
        self.assertIn("estimated_max_output_values_after", preview)

        bad = self.base / "state_bad_format"
        with self.assertRaises(ValueError):
            generate_from_source(
                "NMDB_OULU", WIDE_START, WIDE_END, 4, state_dir=bad,
                out_format="range", range_min=5, range_max=1)
        self.assertFalse((bad / "NMDB_OULU.json").exists())
        with self.assertRaises(ValueError):
            generate_from_source(
                "NMDB_OULU", WIDE_START, WIDE_END, 4, state_dir=bad,
                out_format="binary")
        self.assertFalse((bad / "NMDB_OULU.json").exists())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


if __name__ == "__main__":
    unittest.main()