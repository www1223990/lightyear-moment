"""Tests for online-first source resolution and the high-level auto job runner."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lightyear_moment.automation import JobError, run_job
from lightyear_moment.config import PROJECT_ROOT
from lightyear_moment.sources.online import (
    resolve_online_observation, search_csiro_observations,
)

PRIMARY_RF = PROJECT_ROOT / "data_raw" / "paf_241017_160822_B02.rf"


class _FakeCSIRO:
    """Local server mimicking CSIRO DAP search + presigned payload download."""

    def __init__(self, payload: bytes, *, filename: str = "fake_obs_001.rf",
                 collection: str = "csiro:99999", data_object_id: str = "9999999v001"):
        self.payload = payload
        self.filename = filename
        self.collection = collection
        self.data_object_id = data_object_id
        self.requests: list[str] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                with outer.lock:
                    outer.requests.append(self.path)
                if self.path.startswith("/search"):
                    host, port = self.server.server_address[:2]
                    body = json.dumps({
                        "totalResults": 2,
                        "files": [
                            {"filename": "huge_other.rf", "fileSize": 999999999999.0,
                             "collection": "csiro:1", "dataObjectId": "1v001",
                             "obsType": "raw", "obsMode": "PSR",
                             "presignedLink": {"href": f"http://{host}:{port}/huge.rf"}},
                            {"filename": outer.filename, "fileSize": len(outer.payload),
                             "collection": outer.collection, "dataObjectId": outer.data_object_id,
                             "projectId": "P737", "obsDate": "2024-10-17T16:08:22",
                             "obsType": "raw", "obsMode": "PSR",
                             "presignedLink": {"href": f"http://{host}:{port}/payload.rf"}},
                        ],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/payload.rf"):
                    data = outer.payload
                    range_hdr = self.headers.get("Range")
                    start = 0
                    status = 200
                    if range_hdr and range_hdr.startswith("bytes="):
                        start = int(range_hdr.split("=", 1)[1].split("-", 1)[0])
                        status = 206
                    body = data[start:]
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    @property
    def search_url(self) -> str:
        return f"{self.base_url}/search?pulsarName=test"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class _PagedFakeCSIRO:
    """Two-page CSIRO search fixture with a duplicate record across pages."""

    def __init__(self):
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                outer.requests.append(self.path)
                parsed = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                page = int((query.get("p") or ["1"])[0])
                host, port = self.server.server_address[:2]

                def record(filename: str, size: int):
                    return {
                        "filename": filename,
                        "fileSize": float(size),
                        "collection": "csiro:88888",
                        "dataObjectId": f"{filename}-v001",
                        "projectId": "P737",
                        "obsDate": "2024-11-17T23:46:52",
                        "obsType": "raw",
                        "obsMode": "PSR",
                        "presignedLink": {"href": f"http://{host}:{port}/{filename}"},
                    }

                files = (
                    [record("big.rf", 5_000_000), record("duplicate.rf", 1_500_000)]
                    if page == 1 else
                    [record("small.rf", 500_000), record("duplicate.rf", 1_500_000)]
                )
                body = json.dumps({
                    "totalResults": 4,
                    "resultsPerPage": 2,
                    "page": page,
                    "files": files,
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    @property
    def search_url(self) -> str:
        return f"{self.base_url}/search?pulsarName=test"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class TestOnlineSourceResolver(unittest.TestCase):
    def test_search_filters_and_public_metadata_has_no_presigned_url(self):
        payload = os.urandom(4096)
        with _FakeCSIRO(payload) as srv:
            found = search_csiro_observations("J0835-4510", search_url=srv.search_url,
                                              max_size_bytes=1_000_000)
        self.assertEqual(len(found["candidates"]), 1)
        c = found["candidates"][0]
        self.assertEqual(c["filename"], "fake_obs_001.rf")
        self.assertEqual(c["collection"], "csiro:99999")
        self.assertEqual(c["dataObjectId"], "9999999v001")
        public = json.dumps([{k: v for k, v in x.items() if not k.startswith("_")}
                             for x in found["candidates"]])
        self.assertNotIn("presigned", public.lower())
        self.assertNotIn("payload.rf", public)
        self.assertNotIn("_presigned", public)

    def test_search_paginates_deduplicates_and_chooses_smallest_global(self):
        with _PagedFakeCSIRO() as srv:
            found = search_csiro_observations(
                "J0835-4510", search_url=srv.search_url, page_size=2,
                max_pages=5, page_delay_seconds=0.0, max_size_bytes=10_000_000)
        self.assertEqual(found["pages_scanned"], 2)
        self.assertEqual(found["results_per_page"], 2)
        self.assertEqual(found["total_results"], 4)
        self.assertEqual(found["response_file_count"], 3)
        self.assertEqual([c["filename"] for c in found["candidates"]],
                         ["small.rf", "duplicate.rf", "big.rf"])
        self.assertTrue(any("p=2" in req for req in srv.requests))

    def test_colon_filename_is_sanitized_and_cache_roundtrips_offline(self):
        payload = os.urandom(8192)
        original = "n2003-02-07-21:06:48.rf"
        with tempfile.TemporaryDirectory() as td, _FakeCSIRO(payload, filename=original) as srv:
            cache = Path(td) / "cache"
            res = resolve_online_observation(
                "J1713+0747", cache_dir=cache, max_size_bytes=1_000_000,
                search_url=srv.search_url, retries=1, backoff_seconds=0.0)
            self.assertEqual(res["filename"], original)
            local = Path(res["path"])
            self.assertNotIn(":", local.name)
            self.assertRegex(local.name, r"^n2003-02-07-21_06_48__[0-9a-f]{8}\.rf$")
            self.assertEqual(local.read_bytes(), payload)
            self.assertEqual(res["provenance"]["filename"], original)
            self.assertEqual(res["provenance"]["local_filename"], local.name)
            sidecars = list((cache / "provenance").glob("*.online-provenance.json"))
            self.assertEqual(len(sidecars), 1)
            self.assertNotIn(":", sidecars[0].name)
            res2 = resolve_online_observation(
                "J1713+0747", cache_dir=cache, max_size_bytes=1_000_000,
                search_url=srv.search_url, retries=1, backoff_seconds=0.0)
            self.assertEqual(res2["source_status"], "cache_hit_online_checked")
            self.assertEqual(Path(res2["path"]), local)
            res3 = resolve_online_observation("J1713+0747", cache_dir=cache, online=False)
            self.assertEqual(res3["source_status"], "cache_fallback")
            self.assertEqual(Path(res3["path"]), local)

    def test_online_download_cache_hit_and_provenance_no_signed_url(self):
        payload = os.urandom(8192)
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td, _FakeCSIRO(payload) as srv:
            cache = Path(td) / "cache"
            res = resolve_online_observation(
                "J0835-4510", cache_dir=cache, max_size_bytes=1_000_000,
                search_url=srv.search_url, retries=2, backoff_seconds=0.0)
            self.assertEqual(res["source_status"], "downloaded_online")
            self.assertTrue(res["online_checked"])
            self.assertEqual(res["sha256"], digest)
            self.assertEqual(Path(res["path"]).read_bytes(), payload)
            prov_text = json.dumps(res["provenance"])
            self.assertNotIn(srv.base_url + "/payload.rf", prov_text)
            self.assertIn("computed locally after full download", prov_text)
            self.assertEqual(res["provenance"]["collection"], "csiro:99999")
            # Second call: online query succeeds again, but verified cache is reused.
            res2 = resolve_online_observation(
                "J0835-4510", cache_dir=cache, max_size_bytes=1_000_000,
                search_url=srv.search_url, retries=2, backoff_seconds=0.0)
            self.assertEqual(res2["source_status"], "cache_hit_online_checked")
            self.assertEqual(res2["sha256"], digest)
            self.assertLess(sum(1 for p in srv.requests if p.startswith("/payload")), 2)

    def test_known_source_offline_is_explicit_auxiliary_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            res = resolve_online_observation("J0437-4715", cache_dir=td, online=False)
            self.assertEqual(res["source_status"], "local_repository_fallback")
            self.assertFalse(res["online_checked"])
            self.assertEqual(Path(res["path"]).resolve(), PRIMARY_RF.resolve())
            self.assertEqual(
                res["provenance"]["collection"],
                "csiro:77994",
            )


class TestAutomationJob(unittest.TestCase):
    def test_generate_job_writes_self_contained_folder(self):
        with tempfile.TemporaryDirectory() as td:
            events = []
            res = run_job(
                mode="generate", pulsar="auto", count=24, out_format="decimal",
                output_dir=td, online=False, progress=events.append)
            job_dir = Path(res["job_dir"])
            self.assertTrue((job_dir / "result.txt").is_file())
            self.assertTrue((job_dir / "report.json").is_file())
            self.assertTrue((job_dir / "provenance.json").is_file())
            text = (job_dir / "result.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len(text), 24)
            prov = json.loads((job_dir / "provenance.json").read_text(encoding="utf-8"))
            self.assertEqual(prov["job"]["mode"], "generate")
            self.assertEqual(prov["source"]["source_status"], "local_repository_fallback")
            self.assertFalse(prov["honesty"]["salt_persisted"])
            self.assertFalse(prov["private_salt_present"])
            # Report/provenance must not contain a persisted salt value field.
            self.assertNotIn("salt_hex", json.dumps(prov))
            self.assertTrue(events and events[-1]["stage"] == "completed")
            self.assertEqual(events[-1]["percent"], 100)

    def test_anniversary_job_observed_window(self):
        with tempfile.TemporaryDirectory() as td:
            res = run_job(
                mode="anniversary", pulsar="J0437-4715",
                anchor_time="2024-10-17T16:08:40Z", count=8, start_index=1,
                output_dir=td, online=False)
            self.assertEqual(res["honesty"]["anchor_mode"], "observed_window")
            self.assertFalse(res["honesty"]["phase_extrapolated"])
            self.assertTrue(res["honesty"]["observed_waveform_at_anchor"])
            rep = json.loads(Path(res["files"]["report"]).read_text(encoding="utf-8"))
            self.assertEqual(rep["anchor_mode"], "observed_window")
            self.assertEqual(rep["selected_pulsar"]["name"], "J0437-4715")
            self.assertFalse(rep["selected_pulsar"]["highest_altitude_selected"])

    def test_anniversary_outside_window_requires_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(JobError) as ctx:
                run_job(
                    mode="anniversary", pulsar="J0437-4715",
                    anchor_time="2035-01-01T00:00:00Z", count=8,
                    output_dir=td, online=False)
            self.assertIn("allow_phase_extrapolation", str(ctx.exception))
            # Empty job folder is cleaned up on failure.
            self.assertEqual(list(Path(td).iterdir()), [])
            res = run_job(
                mode="anniversary", pulsar="J0437-4715",
                anchor_time="2035-01-01T00:00:00Z", count=8,
                start_index=1, allow_phase_extrapolation=True,
                output_dir=td, online=False)
            self.assertEqual(res["honesty"]["anchor_mode"], "phase_extrapolated")
            self.assertTrue(res["honesty"]["phase_extrapolated"])
            self.assertFalse(res["honesty"]["observed_waveform_at_anchor"])

    def test_range_and_dice_formats(self):
        with tempfile.TemporaryDirectory() as td:
            res = run_job(mode="generate", pulsar="auto", count=16, out_format="dice",
                          output_dir=td, online=False)
            s = Path(res["files"]["result"]).read_text(encoding="utf-8").strip()
            self.assertEqual(len(s), 16)
            self.assertTrue(all(ch in "123456" for ch in s))
            res2 = run_job(mode="generate", pulsar="auto", count=10, out_format="range",
                           range_min=1, range_max=100, output_dir=td, online=False)
            vals = Path(res2["files"]["result"]).read_text(encoding="utf-8").split()
            self.assertEqual(len(vals), 10)
            self.assertTrue(all(1 <= int(v) <= 100 for v in vals))


if __name__ == "__main__":
    unittest.main()