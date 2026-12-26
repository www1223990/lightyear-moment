"""Tests for online latest-snapshot fetching (NMDB realtime / GOES SWPC 1-day)."""
from __future__ import annotations

import csv
import hashlib
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from lightyear_moment.multisource import (
    ONLINE_SOURCE_NAMES, SOURCE_NAMES, SourceUnavailableError,
    fetch_online_snapshot, generate_from_source, load_source,
    preview_source_window, source_summary,
)
from lightyear_moment.multisource import online as online_mod
from lightyear_moment.multisource.sources import clear_observation_cache

FIXED_FETCH = datetime(2026, 12, 24, 13, 30, tzinfo=timezone.utc)


def _nmdb_text(oulu_rows: list[tuple[str, float]], *, extra_duplicate: tuple[str, float] | None = None) -> bytes:
    lines = [
        "# experimental realtime service",
        "# conditions: http://www.nmdb.eu/nest/statements.html",
    ]
    for ts, value in oulu_rows:
        lines.append(f"{ts};OULU;{value:.3f}")
    if extra_duplicate is not None:
        lines.append(f"{extra_duplicate[0]};OULU;{extra_duplicate[1]:.3f}")
    lines.append(f"{oulu_rows[-1][0]};APTY;166.294")
    lines.append(f"{oulu_rows[0][0]};AATB;1324.9")
    lines.append("garbage line without separators")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _goes_rows(counter: int = 0) -> list[dict]:
    rows: list[dict] = []
    for i in range(12):
        minute = i + counter
        rows.append({
            "time_tag": f"2026-12-24T13:{minute:02d}:00Z",
            "satellite": 18,
            "flux": 2.5e-7 + i * 1e-8,
            "observed_flux": 2.6e-7,
            "electron_correction": 1e-9,
            "electron_contaminaton": False,
            "energy": "0.1-0.8nm",
        })
    # The following must all be filtered by the standard loader.
    rows.append({
        "time_tag": "2026-12-24T13:00:00Z", "satellite": 18, "flux": 9e-6,
        "electron_contaminaton": True, "energy": "0.1-0.8nm",
    })
    rows.append({
        "time_tag": "2026-12-24T13:01:00Z", "satellite": 18, "flux": 0.0,
        "electron_contaminaton": False, "energy": "0.1-0.8nm",
    })
    rows.append({
        "time_tag": "2026-12-24T13:02:00Z", "satellite": 18, "flux": 5e-8,
        "electron_contaminaton": False, "energy": "0.05-0.4nm",
    })
    rows.append({
        "time_tag": "2026-12-24T13:03:00Z", "satellite": 19, "flux": 5e-8,
        "electron_contaminaton": False, "energy": "0.1-0.8nm",
    })
    rows.append({
        "time_tag": "2026-12-24T13:04:00Z", "satellite": 18, "flux": 3e-7,
        "electron_contaminaton": False, "energy": "0.1-0.8nm",
    })
    return rows


class TestMultiSourceOnline(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.cache = self.base / "online_cache"
        self.state = self.base / "state"
        clear_observation_cache()

    def tearDown(self):
        clear_observation_cache()
        self.td.cleanup()

    def test_online_capability_metadata_and_archive_rejection(self):
        self.assertEqual(set(ONLINE_SOURCE_NAMES), {
            "NMDB_OULU", "NMDB_APTY", "NMDB_NAIN", "GOES18_XRSB", "GOES19_XRSB"})
        for name in SOURCE_NAMES:
            s = source_summary(name)
            if name in ONLINE_SOURCE_NAMES:
                self.assertTrue(s["online_supported"])
                self.assertEqual(s["data_role"], "near_real_time")
                self.assertTrue(s["online_url"].startswith("https://"))
            else:
                self.assertFalse(s["online_supported"])
                self.assertEqual(s["data_role"], "archive")
                self.assertIsNone(s["online_url"])
                self.assertIn("归档来源", s["online_mode_note"])
        for archive_source in ("PARKES_J0437_PSRFITS", "PARKES_J1022_PSRFITS",
                               "ICECUBE_ODF_QT", "ICECUBE_ODF_IC59_RUN115150",
                               "ICECUBE_ODF_RUN121585"):
            with self.assertRaises(SourceUnavailableError):
                fetch_online_snapshot(archive_source, cache_dir=self.cache)
            with self.assertRaises(SourceUnavailableError):
                load_source(archive_source, online=True, online_cache_dir=self.cache)

    def test_nmdb_online_snapshot_manifest_dedupe_and_generation(self):
        rows = [(f"2026-12-24 13:{i:02d}:00", 100.0 + i * 0.25) for i in range(20)]
        raw = _nmdb_text(rows, extra_duplicate=("2026-12-24 13:05:00", 222.5))

        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            snap = fetch_online_snapshot("NMDB_OULU", cache_dir=self.cache, fetched_at=FIXED_FETCH)

        self.assertEqual(snap["source_url"], "https://www.nmdb.eu/rt/realtime.txt")
        self.assertEqual(snap["raw_sha256"], hashlib.sha256(raw).hexdigest())
        raw_path, data_path = Path(snap["raw_path"]), Path(snap["data_path"])
        self.assertTrue(raw_path.is_file())
        self.assertTrue(data_path.is_file())
        self.assertEqual(hashlib.sha256(raw_path.read_bytes()).hexdigest(), snap["raw_sha256"])
        self.assertEqual(hashlib.sha256(data_path.read_bytes()).hexdigest(), snap["data_sha256"])
        self.assertEqual(snap["coverage_start_utc"], "2026-12-24T13:00:00Z")
        self.assertEqual(snap["coverage_end_utc"], "2026-12-24T13:19:00Z")
        self.assertEqual(snap["observation_age_seconds"], 660.0)
        self.assertFalse(snap["cache_reused"])
        manifest = json.loads(Path(snap["manifest_path"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["raw_sha256"], snap["raw_sha256"])
        self.assertEqual(manifest["quality"]["valid_rows"], 20)
        # APTY / AATB rows and malformed line never enter the OULU normalized CSV.
        with data_path.open("r", encoding="utf-8") as fh:
            got = list(csv.DictReader(fh))
        self.assertEqual(len(got), 20)
        self.assertEqual(float(got[5]["countrate_counts_per_s"]), 222.5)  # last duplicate wins
        self.assertEqual(got[0]["timestamp_utc"], "2026-12-24T13:00:00Z")

        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            loaded = load_source("NMDB_OULU", online=True, online_cache_dir=self.cache,
                                 fetched_at=FIXED_FETCH)
        self.assertEqual(len(loaded.observations), 20)
        self.assertEqual(loaded.meta["data_mode"], "online_latest_snapshot")
        self.assertEqual(loaded.meta["online_fetch"]["raw_sha256"], snap["raw_sha256"])
        self.assertEqual(loaded.meta["online_fetch"]["data_path"], snap["data_path"])
        self.assertEqual(loaded.observations[5].payload, __import__("struct").pack("<d", 222.5))

        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            r = generate_from_source(
                "NMDB_OULU", "2026-12-24T13:00:00Z", "2026-12-24T13:19:00Z", 40,
                state_dir=self.state, out_format="decimal", online=True,
                online_cache_dir=self.cache, fetched_at=FIXED_FETCH)
        self.assertEqual(r["data_mode"], "online_latest_snapshot")
        self.assertEqual(r["new_timestamps_count"], 20)
        self.assertEqual(len(r["text"].strip()), 40)
        self.assertEqual(r["source_meta"]["online_fetch"]["raw_sha256"], snap["raw_sha256"])
        self.assertEqual(r["source_meta"]["online_fetch"]["snapshot_id"], snap["snapshot_id"])
        self.assertTrue(r["source_meta"]["online_fetch"]["cache_reused"])

        # Same upstream bytes fetched later: cache files are reused, not duplicated.
        later = datetime(2026, 12, 24, 13, 31, tzinfo=timezone.utc)
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            snap_reused = fetch_online_snapshot("NMDB_OULU", cache_dir=self.cache, fetched_at=later)
        self.assertTrue(snap_reused["cache_reused"])
        self.assertEqual(snap_reused["raw_path"], snap["raw_path"])
        self.assertEqual(snap_reused["fetched_at_utc"], "2026-12-24T13:31:00Z")
        self.assertEqual(snap_reused["snapshot_created_utc"], "2026-12-24T13:30:00Z")
        self.assertEqual(len(list((self.cache / "NMDB_OULU").glob("*_raw.txt"))), 1)

        # New response adds 8 real minutes and revises an already-processed minute.
        # The revised 13:05 value must be skipped, and all 20 old minutes skipped.
        new_rows = rows + [(f"2026-12-24 13:{i:02d}:00", 200.0 + i) for i in range(20, 28)]
        raw2 = _nmdb_text(new_rows, extra_duplicate=("2026-12-24 13:05:00", 999.9))
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw2)):
            preview = preview_source_window(
                "NMDB_OULU", "2026-12-24T13:00:00Z", "2026-12-24T13:27:00Z",
                state_dir=self.state, online=True, online_cache_dir=self.cache,
                fetched_at=later, out_format="decimal")
        self.assertEqual(preview["data_mode"], "online_latest_snapshot")
        self.assertEqual(preview["new_observations"], 8)
        self.assertEqual(preview["duplicates_skipped"], 20)
        self.assertEqual(preview["online_fetch"]["coverage_end_utc"], "2026-12-24T13:27:00Z")

        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw2)):
            r2 = generate_from_source(
                "NMDB_OULU", "2026-12-24T13:00:00Z", "2026-12-24T13:27:00Z", 5,
                state_dir=self.state, out_format="dice", online=True,
                online_cache_dir=self.cache, fetched_at=later)
        self.assertEqual(r2["new_timestamps_count"], 8)
        self.assertEqual(r2["duplicates_skipped_in_window"], 20)
        self.assertEqual(r2["counter_start"], r["counter_end_exclusive"])
        self.assertEqual(len(list((self.cache / "NMDB_OULU").glob("*_raw.txt"))), 2)

    def test_goes_online_filters_quality_and_reuses_identical_snapshot(self):
        rows = _goes_rows()
        raw = json.dumps(rows).encode("utf-8")
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "application/json"}, raw)):
            snap = fetch_online_snapshot("GOES18_XRSB", cache_dir=self.cache, fetched_at=FIXED_FETCH)
        self.assertEqual(snap["source_url"],
                         "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json")
        self.assertEqual(snap["quality"]["valid_rows"], 12)
        self.assertEqual(snap["quality"]["invalid_electron_contaminated"], 1)
        self.assertEqual(snap["quality"]["invalid_zero_or_negative"], 1)
        self.assertEqual(snap["quality"]["skipped_other_energy"], 1)
        self.assertEqual(snap["quality"]["skipped_other_satellite"], 1)
        self.assertEqual(snap["quality"]["duplicate_timestamps"], 1)
        self.assertEqual(Path(snap["raw_path"]), Path(snap["data_path"]))

        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "application/json"}, raw)):
            loaded = load_source("GOES18_XRSB", online=True, online_cache_dir=self.cache,
                                 fetched_at=FIXED_FETCH)
        self.assertEqual(len(loaded.observations), 12)
        self.assertEqual(loaded.quality["valid_rows"], 12)
        self.assertEqual(loaded.meta["data_mode"], "online_latest_snapshot")
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "application/json"}, raw)):
            r = generate_from_source(
                "GOES18_XRSB", "2026-12-24T13:00:00Z", "2026-12-24T13:11:00Z", 12,
                state_dir=self.state, out_format="decimal", online=True,
                online_cache_dir=self.cache, fetched_at=FIXED_FETCH)
        self.assertEqual(r["new_timestamps_count"], 12)
        self.assertEqual(len(r["text"].strip()), 12)
        self.assertEqual(r["source_meta"]["online_fetch"]["raw_sha256"],
                         hashlib.sha256(raw).hexdigest())

        later = datetime(2026, 12, 24, 13, 32, tzinfo=timezone.utc)
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "application/json"}, raw)):
            reused = fetch_online_snapshot("GOES18_XRSB", cache_dir=self.cache, fetched_at=later)
        self.assertTrue(reused["cache_reused"])
        self.assertEqual(reused["snapshot_id"], snap["snapshot_id"])
        self.assertEqual(len(list((self.cache / "GOES18_XRSB").glob("*_raw.json"))), 1)

    def test_online_failure_no_local_fallback_and_no_state_commit(self):
        with mock.patch.object(online_mod, "_http_get",
                               side_effect=urllib.error.URLError("network down")), \
             mock.patch.object(online_mod, "_sleep", return_value=None):
            with self.assertRaises(SourceUnavailableError) as ctx:
                generate_from_source(
                    "NMDB_APTY", "2026-12-24T13:00:00Z", "2026-12-24T13:10:00Z", 1,
                    state_dir=self.state, out_format="decimal", online=True,
                    online_cache_dir=self.cache, online_retries=1)
        self.assertIn("No local data was substituted", str(ctx.exception))
        self.assertFalse((self.state / "NMDB_APTY.json").exists())
        self.assertFalse((self.cache / "NMDB_APTY").exists())

    def test_online_bad_payload_rejected_and_corrupt_cache_detected(self):
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"},
                                             b"# only comments\n")):
            with self.assertRaises(Exception):
                fetch_online_snapshot("NMDB_NAIN", cache_dir=self.cache, fetched_at=FIXED_FETCH)

        rows = [(f"2026-12-24 13:{i:02d}:00", 100.0 + i) for i in range(12)]
        raw = _nmdb_text(rows)
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            snap = fetch_online_snapshot("NMDB_OULU", cache_dir=self.cache, fetched_at=FIXED_FETCH)
        Path(snap["raw_path"]).write_bytes(b"tampered")
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            with self.assertRaises(Exception) as ctx:
                fetch_online_snapshot("NMDB_OULU", cache_dir=self.cache, fetched_at=FIXED_FETCH)
        self.assertIn("hash mismatch", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()