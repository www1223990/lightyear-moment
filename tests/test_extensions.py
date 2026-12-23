"""Tests for source registry/downloader, streaming whitening, TOML config and batch queue."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lightyear_moment.cli import main as cli_main
from lightyear_moment.config import PROJECT_ROOT
from lightyear_moment.configfile import ConfigError, load_config
from lightyear_moment.core.purify import purify_payload
from lightyear_moment.core.whiten import (
    StreamingSHA256CounterWhiten, sha256_counter_whiten_v2, sha256_counter_whiten_v2_stream,
)
from lightyear_moment.pipeline import GenerateError, generate_entropy
from lightyear_moment.sources.registry import (
    SOURCE_CATALOG, SourceAccessError, download_source, get_source_spec,
    list_sources, resolve_csiro_download_url, verify_source_file,
)

PRIMARY_RF = PROJECT_ROOT / "data_raw" / "paf_241017_160822_B02.rf"
EXTRA_RF = PROJECT_ROOT / "pulsar_entropy" / "data" / "downloads" / "paf_241013_233305_B01.rf"


class _TestServer:
    """Tiny controllable HTTP server for range/resume/403/checksum tests."""

    def __init__(self, payload: bytes, *, mode: str = "ok", first_truncate: int = 0,
                 first_wrong: bool = False, status_403: bool = False):
        self.payload = payload
        self.mode = mode
        self.first_truncate = first_truncate
        self.first_wrong = first_wrong
        self.status_403 = status_403
        self.requests: list[tuple[int, dict]] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # silence
                return

            def do_GET(self):
                with outer.lock:
                    n = len(outer.requests) + 1
                    range_hdr = self.headers.get("Range")
                    outer.requests.append((n, {"range": range_hdr}))
                if outer.status_403:
                    self.send_response(403)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"forbidden")
                    return
                data = outer.payload
                if outer.first_wrong and n == 1:
                    data = bytes((b + 1) % 256 for b in data)
                start = 0
                status = 200
                if range_hdr and range_hdr.startswith("bytes="):
                    try:
                        start = int(range_hdr.split("=", 1)[1].split("-", 1)[0])
                    except Exception:
                        start = 0
                    status = 206
                body = data[start:]
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
                self.end_headers()
                if outer.first_truncate and n == 1:
                    self.wfile.write(body[: outer.first_truncate])
                    self.wfile.flush()
                    # Close early to simulate interrupted transfer.
                    try:
                        self.connection.shutdown(2)
                    except Exception:
                        pass
                    return
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/file.rf"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class TestSourceRegistryAndDownloader(unittest.TestCase):
    def test_registry_entries_and_local_verification(self):
        rows = list_sources()
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual({r["id"] for r in rows}, {"primary", "extra"})
        spec = get_source_spec("primary")
        self.assertIn("csiro:77994", spec["landing_url"])
        self.assertIn("search", spec["search_url"])
        ok, detail = verify_source_file(PRIMARY_RF, spec)
        self.assertTrue(ok, detail)
        ok2, detail2 = verify_source_file(EXTRA_RF, get_source_spec("extra"))
        self.assertTrue(ok2, detail2)

    def test_tampered_file_fails_verification(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.rf"
            p.write_bytes(b"not the real observation")
            ok, detail = verify_source_file(p, get_source_spec("primary"))
            self.assertFalse(ok)
            self.assertNotEqual(detail["sha256"], detail["expected_sha256"])

    def test_download_resume_and_install_with_local_server(self):
        payload = os.urandom(48 * 1024 + 123)
        sha = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "installed" / "obs.rf"
            spec = {
                "id": "test", "filename": "obs.rf", "target": "TEST",
                "relpath": str(target), "size_bytes": len(payload), "sha256": sha,
                "landing_url": "https://example.invalid/landing",
                "search_url": "https://example.invalid/search",
                "manual_help": "manual steps", "attribution": "test",
            }
            with _TestServer(payload, first_truncate=10_000) as srv:
                res = download_source(spec, cache_dir=Path(td) / "cache", url=srv.url,
                                      install=True, retries=3, backoff_seconds=0.0)
            self.assertEqual(res["status"], "downloaded_verified_installed")
            self.assertTrue(res["verified"])
            self.assertEqual(target.read_bytes(), payload)
            self.assertEqual(Path(res["cache_path"]).read_bytes(), payload)
            # First attempt was interrupted and left a .part; second used Range resume.
            self.assertGreaterEqual(len(srv.requests), 2)
            self.assertIsNotNone(srv.requests[1][1]["range"])
            self.assertTrue(srv.requests[1][1]["range"].startswith("bytes="))

    def test_checksum_mismatch_retries_then_succeeds(self):
        payload = os.urandom(4096)
        sha = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "installed.rf"
            spec = {
                "id": "test", "filename": "badfirst.rf", "target": "TEST",
                "relpath": str(target), "size_bytes": len(payload), "sha256": sha,
                "landing_url": "https://example.invalid/landing",
                "search_url": "https://example.invalid/search",
                "manual_help": "manual steps", "attribution": "test",
            }
            with _TestServer(payload, first_wrong=True) as srv:
                res = download_source(spec, cache_dir=Path(td) / "cache", url=srv.url,
                                      retries=2, backoff_seconds=0.0)
            self.assertTrue(res["verified"])
            self.assertEqual(res["attempts"], 2)
            self.assertEqual(len(srv.requests), 2)

    def test_403_gives_clear_fallback_and_does_not_retry(self):
        payload = b"x" * 100
        with tempfile.TemporaryDirectory() as td:
            spec = {
                "id": "test", "filename": "blocked.rf", "target": "TEST",
                "relpath": str(Path(td) / "blocked.rf"), "size_bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "landing_url": "https://example.invalid/landing",
                "search_url": "https://example.invalid/search",
                "manual_help": "Download manually from the landing page.",
                "attribution": "test",
            }
            with _TestServer(payload, status_403=True) as srv:
                with self.assertRaises(SourceAccessError) as ctx:
                    download_source(spec, cache_dir=Path(td) / "cache", url=srv.url,
                                    retries=3, backoff_seconds=0.0)
            msg = str(ctx.exception)
            self.assertIn("403", msg)
            self.assertIn("No credentials/tokens", msg)
            self.assertIn("https://example.invalid/landing", msg)
            self.assertIn("Fallback options", msg)
            self.assertEqual(len(srv.requests), 1)

    def test_cli_acquire_list_and_offline(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["acquire", "--list", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        by_id = {r["id"]: r for r in data["sources"]}
        self.assertTrue(by_id["primary"]["local_verified"])
        self.assertTrue(by_id["extra"]["local_verified"])
        buf_err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(buf_err):
            rc = cli_main(["acquire", "--target", "primary", "--offline"])
        self.assertEqual(rc, 0, buf_err.getvalue())


class TestStreaming(unittest.TestCase):
    def test_streaming_whitener_matches_batch_whitening(self):
        raw = os.urandom(64 * 7 + 11)
        salt = b"fixed-test-salt-0123456789abcdef"  # 32 bytes, test-only
        expected, info1 = sha256_counter_whiten_v2(raw, 101, salt=salt)
        w = StreamingSHA256CounterWhiten(101, salt=salt)
        pos = 0
        for n in (1, 7, 64, 13, 200, 31, 99):
            w.update(raw[pos:pos + n])
            pos += n
        got, info2 = w.finish()
        self.assertEqual(got, expected)
        self.assertEqual(info2["hash_blocks"], info1["hash_blocks"])
        self.assertEqual(info2["raw_bytes_consumed"], info1["raw_bytes_consumed"])
        self.assertTrue(info2["streaming"])
        self.assertFalse(info2["salt_persisted"])
        self.assertNotIn("salt_hex", json.dumps(info2))
        self.assertNotIn(salt.hex(), json.dumps(info2))

        got2, _ = sha256_counter_whiten_v2_stream([raw[i:i + 37] for i in range(0, len(raw), 37)], 101, salt=salt)
        self.assertEqual(got2, expected)

    def test_row_aligned_chunk_purity_matches_whole_block(self):
        # Take a real PSRFITS block slice and verify row-aligned chunk purification
        # reproduces the exact purified byte stream of the whole slice.
        from lightyear_moment.sources import open_source
        from lightyear_moment.sources.base import BlockInfo
        from lightyear_moment.timeaxis.slicer import SliceSpec, slice_source

        src = open_source(str(PRIMARY_RF))
        md = src.inspect()
        phase = int(md.phase_bins)
        res = slice_source(src, SliceSpec(start_time=md.start_utc, data_length=phase * 3 + 17,
                                          data_length_unit="samples"))
        whole = purify_payload(res.chunk.data, adapter_name="psrfits", pols=md.pols,
                               channels=md.channels, phase_bins=phase,
                               block_slices=res.chunk.block_slices, mad_k=4.0,
                               input_sample_dtype=md.sample_dtype)
        parts = []
        arr = res.chunk.data
        # align to phase rows (last partial tail is kept as its own row)
        cursor = 0
        while cursor < arr.size:
            take = min(phase * 2, arr.size - cursor)
            seg = arr[cursor:cursor + take]
            cursor += take
            p = purify_payload(seg, adapter_name="psrfits", pols=md.pols, channels=md.channels,
                               phase_bins=phase, block_slices=None, mad_k=4.0,
                               input_sample_dtype=md.sample_dtype)
            parts.append(p["raw_bytes"])
        self.assertEqual(b"".join(parts), whole["raw_bytes"])

    def test_streaming_generation_real_psrfits(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "s.txt")
            rep_path = os.path.join(td, "s.json")
            rep = generate_entropy([str(PRIMARY_RF)], out_path=out, report_path=rep_path,
                                   output_digits=24, out_format="decimal",
                                   streaming="on", stream_chunk_rows=4)
            self.assertTrue(rep["streaming"]["enabled"])
            self.assertFalse(rep["streaming"]["full_raw_payload_loaded_in_memory"])
            self.assertFalse(rep["streaming"]["full_purified_byte_stream_loaded_in_memory"])
            self.assertLess(rep["streaming"]["peak_chunk_bytes"], PRIMARY_RF.stat().st_size // 100)
            self.assertGreaterEqual(rep["streaming"]["chunks_processed"], 1)
            self.assertTrue(rep["whitening"]["info"]["streaming"])
            self.assertFalse(rep["whitening"]["info"]["salt_persisted"])
            self.assertNotIn("salt_hex", json.dumps(rep))
            self.assertTrue(rep["protected_artifacts"]["all_unchanged"])
            self.assertEqual(len(Path(out).read_text().strip()), 24)
            self.assertEqual(rep["output"]["sha256"], hashlib.sha256(Path(out).read_bytes()).hexdigest())
            # Anniv-mode-compatible core sections are present.
            for k in ("purification", "whitening", "rejection_sampling", "fusion", "output"):
                self.assertIn(k, rep)

            rep2 = generate_entropy([str(PRIMARY_RF)], out_path=os.path.join(td, "m.txt"),
                                    report_path=os.path.join(td, "m.json"),
                                    output_digits=24, streaming="off")
            self.assertFalse(rep2["streaming"]["enabled"])
            self.assertEqual(rep2["streaming"]["mode"], "off")

    def test_streaming_on_rejects_unsupported_multi_source(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(GenerateError) as ctx:
                generate_entropy([str(PRIMARY_RF), str(EXTRA_RF)],
                                 out_path=os.path.join(td, "x.txt"),
                                 report_path=os.path.join(td, "x.json"),
                                 output_digits=8, streaming="on")
            self.assertIn("not supported", str(ctx.exception).lower())


class TestConfigAndBatch(unittest.TestCase):
    def test_load_config_and_validation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.toml"
            p.write_text('[generate]\nmad_k = 5.0\nstreaming = "on"\n', encoding="utf-8")
            cfg = load_config(p)
            self.assertEqual(cfg["mad_k"], 5.0)
            self.assertEqual(cfg["streaming"], "on")
            bad = Path(td) / "bad.toml"
            bad.write_text('[generate]\nstreaming = "sometimes"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(bad)

    def test_batch_runs_jobs_and_resume_cache(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            cfg = tdp / "batch.toml"
            cfg.write_text(f'''[paths]
cache_dir = "{tdp.as_posix()}/cache"

[[jobs]]
name = "a"
sources = ["{PRIMARY_RF.as_posix()}"]
output_digits = 10
out = "{tdp.as_posix()}/a.txt"
report = "{tdp.as_posix()}/a.json"
streaming = "on"

[[jobs]]
name = "b"
sources = ["{PRIMARY_RF.as_posix()}"]
output_digits = 8
format = "dice"
out = "{tdp.as_posix()}/b.txt"
report = "{tdp.as_posix()}/b.json"
streaming = "on"
''', encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(["batch", "--config", str(cfg), "--json"])
            self.assertEqual(rc, 0)
            summary = json.loads(buf.getvalue())
            self.assertTrue(summary["all_ok"])
            self.assertEqual(summary["jobs_ok"], 2)
            self.assertEqual((tdp / "a.txt").read_text().strip(), (tdp / "a.txt").read_text().strip())
            self.assertTrue((tdp / "a.json").exists())
            state = json.loads((tdp / "cache" / "batch_state.json").read_text(encoding="utf-8"))
            self.assertEqual(set(state["jobs"]), {"a", "b"})
            self.assertNotIn("salt", json.dumps(state).lower())
            # Resume skips verified jobs.
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2), contextlib.redirect_stderr(io.StringIO()):
                rc2 = cli_main(["batch", "--config", str(cfg), "--resume", "--json"])
            self.assertEqual(rc2, 0)
            s2 = json.loads(buf2.getvalue())
            self.assertEqual([r["status"] for r in s2["results"]],
                             ["skipped_resume_verified", "skipped_resume_verified"])

    def test_cli_version_flag(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli_main(["--version"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()