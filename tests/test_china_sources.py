import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from lightyear_moment.anchor import load_catalog
from lightyear_moment.automation import JobError, run_job
from lightyear_moment.catalog_data import preferred_online_sources
from lightyear_moment.sources import china
from lightyear_moment.sources.ctpa import CTPAProfileSource
from lightyear_moment.sources.online import OnlineSourceError, resolve_online_observation
from lightyear_moment.sources import open_source


PROFILE_NAME = "J1946+3417_CPTADR1_polprof.npz"


def _make_profile(path: Path) -> None:
    """Create a synthetic CTPA-schema .npz fixture (not real observation data)."""
    rng = np.random.default_rng(20261224)
    bins = np.arange(2048, dtype=np.float64)
    pulse = 1000.0 * np.exp(-0.5 * ((bins - 700.0) / 35.0) ** 2)
    I = pulse + rng.normal(0.0, 0.5, 2048)
    L = 0.6 * pulse + rng.normal(0.0, 0.4, 2048)
    V = 0.2 * pulse + rng.normal(0.0, 0.3, 2048)
    psi = rng.uniform(-np.pi, np.pi, 2048)
    psi_err = rng.uniform(0.02, 0.2, 2048)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, I=I, L=L, V=V, psi=psi, psi_err=psi_err)


def _install_ctpa_cache(cache: Path) -> tuple[Path, str]:
    local_name = china._safe_name(PROFILE_NAME)
    fp = cache / "profiles" / local_name
    _make_profile(fp)
    digest = hashlib.sha256(fp.read_bytes()).hexdigest()
    sidecar = china._ctpa_sidecar_path(cache, "J1946+3417")
    china._write_sidecar(cache, sidecar.name, {
        "target": "J1946+3417",
        "path": str(fp.resolve()),
        "size_bytes": fp.stat().st_size,
        "sha256": digest,
        "provenance": {
            "archive": "test fixture for CTPA DR1 schema",
            "data_level": "processed integrated polarization profile (NOT raw time series)",
            "has_time_axis": False,
            "profile_arrays": ["I", "L", "V", "psi", "psi_err"],
            "phase_bins": 2048,
        },
    })
    return fp, digest


class TestCTPAProfileAdapter(unittest.TestCase):
    def test_adapter_inspects_five_profile_arrays_without_time_axis(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / PROFILE_NAME
            _make_profile(fp)
            self.assertTrue(CTPAProfileSource.can_parse(str(fp)))
            src = open_source(str(fp))
            self.assertIsInstance(src, CTPAProfileSource)
            md = src.inspect()
            self.assertEqual(md.adapter, "ctpa")
            self.assertEqual(md.telescope, "FAST")
            self.assertEqual(md.target, "J1946+3417")
            self.assertEqual(md.n_blocks, 5)
            self.assertEqual(md.phase_bins, 2048)
            self.assertEqual(md.sample_dtype, "float64")
            self.assertEqual(md.start_utc, "unknown")
            self.assertEqual(md.end_utc, "unknown")
            self.assertEqual(md.start_mjd, 0.0)
            self.assertEqual(md.end_mjd, 0.0)
            self.assertFalse(md.extra["has_time_axis"])
            self.assertIn("NOT raw time series", md.extra["data_level"])
            self.assertEqual([b.extra["profile_array"] for b in md.blocks],
                             ["I", "L", "V", "psi", "psi_err"])
            self.assertTrue(all(b.start_mjd is None and b.end_mjd is None for b in md.blocks))
            with np.load(fp, allow_pickle=False) as data:
                np.testing.assert_array_equal(src.read_block(0, 10, 25), data["I"][10:25])
                np.testing.assert_array_equal(src.read_block(3, 0, 5), data["psi"][:5])

    def test_missing_array_is_not_recognised_as_ctpa(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / PROFILE_NAME
            np.savez(fp, I=np.arange(2048, dtype=np.float64))
            self.assertFalse(CTPAProfileSource.can_parse(str(fp)))
            with self.assertRaises(Exception):
                open_source(str(fp))


class TestChinaSourceRouting(unittest.TestCase):
    def test_extended_catalog_contains_previous_missing_and_china_stars(self):
        entries, _ = load_catalog()
        by_name = {e["name"]: e for e in entries}
        for name in ("J2145-0750", "J2124-3358", "J0534+2200",
                     "J0332+5434", "J1012+5307", "J1946+3417", "J0636+5129"):
            self.assertIn(name, by_name)
            self.assertFalse(by_name[name]["observation_available"])
            self.assertTrue(by_name[name]["catalog_only"])
        self.assertIn("nanshan", preferred_online_sources("J0534+2200"))
        self.assertEqual(by_name["J0534+2200"]["nanshan_object"], "0534+2200")
        self.assertIn("ctpa", preferred_online_sources("J2145-0750"))
        self.assertEqual(by_name["J2145-0750"]["ctpa_profile"], "J2145-0750")
        self.assertEqual(by_name["J2124-3358"]["online_sources"], ["csiro"])
        self.assertEqual(by_name["J1012+5307"]["online_sources"], ["ctpa", "csiro"])
        self.assertIn("J1922+3745", by_name)
        self.assertEqual(by_name["J1922+3745"]["online_sources"], ["fast", "csiro"])
        self.assertEqual(by_name["J1922+3745"]["fast_dataset_id"],
                         "d2e2ae5b66574223b8e7d70cdc4b0bc8")
        self.assertFalse(by_name["J1922+3745"]["observation_available"])

    def test_auto_routing_uses_nanshan_and_ctpa_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            fake_nanshan = {"source_kind": "nanshan", "source_status": "downloaded_online",
                            "path": "nanshan", "paths": ["nanshan"], "filename": "n.FTp",
                            "sha256": "0" * 64, "size_bytes": 1, "target": "J0332+5434",
                            "online_checked": True, "verified": True, "provenance": {}, "files": []}
            fake_ctpa = {"source_kind": "ctpa", "source_status": "downloaded_online",
                         "path": "ctpa", "paths": ["ctpa"], "filename": PROFILE_NAME,
                         "sha256": "1" * 64, "size_bytes": 1, "target": "J1012+5307",
                         "online_checked": True, "verified": True, "provenance": {}, "files": []}
            with patch("lightyear_moment.sources.online._resolve_online_csiro_attempt") as csiro, \
                 patch("lightyear_moment.sources.china.resolve_nanshan_observation", return_value=fake_nanshan) as nanshan, \
                 patch("lightyear_moment.sources.china.resolve_ctpa_profile", return_value=fake_ctpa) as ctpa:
                res = resolve_online_observation("J0332+5434", cache_dir=td, required_raw_bytes=4352)
                self.assertEqual(res["source_kind"], "nanshan")
                self.assertTrue(nanshan.called)
                self.assertFalse(csiro.called)
                nanshan.reset_mock()
                csiro.reset_mock()
                res2 = resolve_online_observation("J1012+5307", cache_dir=td, required_raw_bytes=4352)
                self.assertEqual(res2["source_kind"], "ctpa")
                self.assertTrue(ctpa.called)
                self.assertFalse(csiro.called)
                # Explicit CSIRO test hook must bypass auto source routing.
                with patch("lightyear_moment.sources.online._resolve_online_csiro_attempt",
                           return_value={"source_kind": "csiro", "source_status": "downloaded_online",
                                         "path": "csiro", "filename": "c.rf"}) as forced:
                    res3 = resolve_online_observation(
                        "J0332+5434", cache_dir=td, search_url="http://127.0.0.1:1", required_raw_bytes=4352)
                    self.assertEqual(res3["source_kind"], "csiro")
                    self.assertTrue(forced.called)
                    self.assertFalse(nanshan.called)

    def test_nanshan_filters_tap_rows_and_requires_https_public_ftp(self):
        rows = [
            {"object": "0332+5434", "id": "a",
             "accref": "http://data.xao.ac.cn/getproduct/data/pulsar/public/aa/0332%2B5434/u0001.FTp",
             "accsize": "40320", "date_obs": "51547.46"},
            {"object": "0332+5434", "id": "b",
             "accref": "https://data.xao.ac.cn/getproduct/data/pulsar/public/aa/0332%2B5434/u0002.FTp",
             "accsize": "25920", "date_obs": "51548.00"},
            {"object": "0332+5434", "id": "c",
             "accref": "https://data.xao.ac.cn/getproduct/data/pulsar/private/0332+5434/u0003.FTp",
             "accsize": "40320", "date_obs": "51549.00"},
            {"object": "0833-4510", "id": "d",
             "accref": "https://data.xao.ac.cn/getproduct/data/pulsar/public/bb/0833-4510/u0004.FTp",
             "accsize": "40320", "date_obs": "51550.00"},
            {"object": "0332+5434", "id": "a",
             "accref": "http://data.xao.ac.cn/getproduct/data/pulsar/public/aa/0332%2B5434/u0001.FTp",
             "accsize": "40320", "date_obs": "51547.46"},
        ]
        with patch.object(china, "_tap_query", return_value=rows) as tap:
            out = china.search_nanshan_observations("0332+5434")
        self.assertEqual(out["candidate_count"], 1)
        cand = out["candidates"][0]
        self.assertEqual(cand["filename"], "u0001.FTp")
        self.assertTrue(cand["url"].startswith("https://data.xao.ac.cn/getproduct/data/pulsar/public/"))
        self.assertEqual(out["skipped_reasons"]["too_small"], 1)
        self.assertEqual(out["skipped_reasons"]["wrong_object"], 1)
        self.assertGreaterEqual(out["skipped_reasons"]["not_public_ftp"], 1)
        self.assertEqual(out["skipped_reasons"]["duplicate"], 1)
        self.assertIn("object = '0332+5434'", tap.call_args.args[0])
        self.assertIn("accref LIKE '%/public/%.FTp'", tap.call_args.args[0])
        with self.assertRaises(china.ChinaSourceError):
            china.search_nanshan_observations("J0332+5434")

    def test_nanshan_offline_cache_requires_matching_hashes_and_payload(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            downloads = cache / "downloads"
            downloads.mkdir(parents=True)
            fp = downloads / "nanshan__0332+5434__u1.FTp"
            payload = b"SYNTHETIC-NOT-REAL-PSRFITS" * 1600
            fp.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            sidecar = china._nanshan_sidecar_path(cache, "0332+5434")
            china._write_sidecar(cache, sidecar.name, {
                "target": "J0332+5434",
                "filename": "NANSHAN_0332+5434_1x.FTp",
                "query_time_utc": "2026-12-24T00:00:00Z",
                "selection_policy": "test",
                "selected_files": [{
                    "filename": "u1.FTp", "local_filename": fp.name,
                    "size_bytes": len(payload), "sha256": digest,
                    "payload_bytes": 512, "object": "0332+5434",
                }],
            })
            res = china.resolve_nanshan_observation(
                "J0332+5434", "0332+5434", cache_dir=cache,
                required_raw_bytes=400, online=False)
            self.assertEqual(res["source_status"], "cache_fallback")
            self.assertEqual(res["source_kind"], "nanshan")
            self.assertTrue(res["has_time_axis"])
            self.assertEqual(res["file_count"], 1)
            self.assertEqual(Path(res["paths"][0]), fp.resolve())
            self.assertEqual(res["sha256"], hashlib.sha256((digest + "\n").encode("ascii")).hexdigest())
            # Too-large requested budget is not silently satisfied by cached payload.
            with self.assertRaises(china.ChinaSourceError):
                china.resolve_nanshan_observation(
                    "J0332+5434", "0332+5434", cache_dir=cache,
                    required_raw_bytes=1000, online=False)
            # Hash mismatch invalidates the cache fallback.
            fp.write_bytes(b"X" + payload[1:])
            with self.assertRaises(china.ChinaSourceError):
                china.resolve_nanshan_observation(
                    "J0332+5434", "0332+5434", cache_dir=cache,
                    required_raw_bytes=400, online=False)


class TestCTPACacheAndAutomation(unittest.TestCase):
    def test_offline_ctpa_cache_and_generate_job(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            fp, digest = _install_ctpa_cache(cache)
            res = resolve_online_observation(
                "J1946+3417", cache_dir=cache, online=False, source="ctpa",
                required_raw_bytes=4352)
            self.assertEqual(res["source_status"], "cache_fallback")
            self.assertEqual(res["source_kind"], "ctpa")
            self.assertFalse(res["has_time_axis"])
            self.assertEqual(Path(res["path"]), fp.resolve())
            self.assertEqual(res["sha256"], digest)
            self.assertEqual(res["file_count"], 1)
            self.assertEqual(res["payload_bytes"], china.CTPA_PROFILE_MAX_RAW_BYTES)
            out_dir = Path(td) / "out"
            job = run_job(
                mode="generate", pulsar="J1946+3417", source="ctpa", count=64,
                out_format="decimal", output_dir=str(out_dir), cache_dir=str(cache),
                online=False, progress=lambda ev: None)
            text = Path(job["files"]["result"]).read_text(encoding="utf-8").strip()
            self.assertEqual(len(text), 64)
            self.assertTrue(text.isdigit())
            prov = json.loads(Path(job["files"]["provenance"]).read_text(encoding="utf-8"))
            self.assertEqual(prov["job"]["source_requested"], "ctpa")
            self.assertEqual(prov["source"]["source_kind"], "ctpa")
            self.assertFalse(prov["source"]["has_time_axis"])
            rep = json.loads(Path(job["files"]["report"]).read_text(encoding="utf-8"))
            self.assertEqual(rep["input_sources"][0]["adapter"], "ctpa")
            self.assertFalse(rep["input_sources"][0]["coverage"]["start_mjd"])

    def test_ctpa_rejects_oversized_request_and_anniversary_mode(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            _install_ctpa_cache(cache)
            with self.assertRaises(china.ChinaSourceError) as ctx:
                china.resolve_ctpa_profile(
                    "J1946+3417", "J1946+3417", cache_dir=cache,
                    required_raw_bytes=china.CTPA_PROFILE_MAX_RAW_BYTES + 1,
                    online=False)
            self.assertIn("too large", str(ctx.exception))
            with self.assertRaises(JobError) as jctx:
                run_job(
                    mode="anniversary", pulsar="J1946+3417",
                    anchor_time="2026-01-01T00:00:00Z", count=8,
                    source="ctpa", output_dir=str(Path(td) / "out"),
                    cache_dir=str(cache), online=False)
            self.assertIn("time axis", str(jctx.exception))

    def test_tampered_ctpa_cache_is_not_used(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            fp, _ = _install_ctpa_cache(cache)
            raw = bytearray(fp.read_bytes())
            raw[-1] ^= 0x01
            fp.write_bytes(bytes(raw))
            with self.assertRaises(OnlineSourceError):
                resolve_online_observation(
                    "J1946+3417", cache_dir=cache, online=False, source="ctpa",
                    required_raw_bytes=4352)


if __name__ == "__main__":
    unittest.main()