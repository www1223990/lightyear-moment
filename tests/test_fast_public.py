import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lightyear_moment.catalog_data import fast_dataset_for, preferred_online_sources
from lightyear_moment.sources import fast_public
from lightyear_moment.sources.online import OnlineSourceError, resolve_online_observation


def _url(file_id: str, path: str, filename: str) -> str:
    return (
        "https://download.scidb.cn/download?fileId=" + file_id
        + "&path=" + path + "&fileName=" + filename
    )


FORMAL_1 = _url(
    "a" * 32,
    "/V1/J1922SPs_FAST/rmRFI_searchSP_obs20250811_20261024/plots_snr6_pazi/formal_snr6/archives/00007_20250811_SP_0001_sub007.pazi",
    "00007_20250811_SP_0001_sub007.pazi",
)
FORMAL_2 = _url(
    "b" * 32,
    "/V1/J1922SPs_FAST/rmRFI_searchSP_obs20250911_20261024/plots_snr6_pazi/formal_snr6/archives/00020_20250911_SP_0001_sub001.pazi",
    "00020_20250911_SP_0001_sub001.pazi",
)
BELOW_1 = _url(
    "c" * 32,
    "/V1/J1922SPs_FAST/rmRFI_searchSP_obs20250811_20261024/plots_snr6_pazi/below_snr6/archives/00130_20250811_SP_0017_sub002.pazi",
    "00130_20250811_SP_0017_sub002.pazi",
)
NON_PAZI = _url(
    "d" * 32,
    "/V1/J1922SPs_FAST/README.txt",
    "README.txt",
)


def _fake_found():
    files = fast_public.search_fast_singlepulse_files_from_lines(
        [BELOW_1, FORMAL_2, NON_PAZI, FORMAL_1, FORMAL_1]
    )
    return files


def _fake_inspect(path: str, target: str):
    return {
        "adapter": "psrfits",
        "target_header": target,
        "telescope": "FAST",
        "start_mjd": 60898.58353990624,
        "end_mjd": 60898.583562106556,
        "start_utc": "2025-08-11T14:00:17.847Z",
        "end_utc": "2025-08-11T14:00:19.766Z",
        "n_blocks": 1,
        "channels": 1024,
        "pols": 4,
        "phase_bins": 2048,
        "payload_bytes": 16_777_216,
    }


class TestFastSinglePulseSource(unittest.TestCase):
    def test_catalog_registers_fast_source_and_alias(self):
        self.assertEqual(preferred_online_sources("PSR J1922+37"), ["fast", "csiro"])
        ds = fast_dataset_for("J1922+37")
        self.assertIsNotNone(ds)
        self.assertEqual(ds["dataset_id"], fast_public.FAST_DATASET_ID)
        self.assertEqual(ds["target"], "J1922+3745")
        self.assertIsNone(fast_dataset_for("J0437-4715"))

    def test_file_list_filters_pazi_sorts_formal_first_and_never_lists_full_archive(self):
        with patch.object(
            fast_public,
            "_http_read",
            return_value="\n".join([
                "not a url",
                _url("e" * 32, "/V1/J1922SPs_FAST/index.html", "index.html"),
                _url("f" * 32, "/V1/J1922SPs_FAST/whx23dat.tar.gz", "whx23dat.tar.gz"),
                "https://download.scidb.cn/download?fileId=" + "1" * 32
                + "&path=/V1/../evil.pazi&fileName=evil.pazi",
                BELOW_1,
                FORMAL_2,
                NON_PAZI,
                FORMAL_1,
                FORMAL_1,
            ]).encode("utf-8"),
        ):
            found = fast_public.search_fast_singlepulse_files(retries=1)
        self.assertEqual([c["filename"] for c in found["candidates"]],
                         ["00007_20250811_SP_0001_sub007.pazi",
                          "00020_20250911_SP_0001_sub001.pazi",
                          "00130_20250811_SP_0017_sub002.pazi"])
        self.assertEqual(found["formal_snr6_count"], 2)
        self.assertEqual(found["below_snr6_count"], 1)
        self.assertEqual(found["candidates"][0]["file_id"], "a" * 32)
        self.assertTrue(all(c["url"].startswith("https://download.scidb.cn/download?")
                            for c in found["candidates"]))
        # Standard STAR archive names must not leak into the candidate list.
        self.assertFalse(any(".tar.gz" in c["filename"] or "whx23" in c["filename"]
                             for c in found["candidates"]))

    def test_auto_route_prefers_fast_and_accepts_alias_and_explicit_source(self):
        fake = {
            "source_kind": "fast", "source_status": "downloaded_online",
            "path": "fast.pazi", "paths": ["fast.pazi"], "filename": "fast.pazi",
            "sha256": "0" * 64, "size_bytes": 1, "target": "J1922+3745",
            "online_checked": True, "verified": True, "provenance": {}, "files": [],
        }
        with tempfile.TemporaryDirectory() as td, \
             patch("lightyear_moment.sources.fast_public.resolve_fast_singlepulse",
                   return_value=fake) as fast_call, \
             patch("lightyear_moment.sources.online._resolve_online_csiro_attempt") as csiro:
            res = resolve_online_observation("J1922+3745", cache_dir=td, required_raw_bytes=4352)
            self.assertEqual(res["source_kind"], "fast")
            self.assertEqual(fast_call.call_args.kwargs["required_raw_bytes"], 4352)
            self.assertTrue(fast_call.called)
            self.assertFalse(csiro.called)
            fast_call.reset_mock()
            res2 = resolve_online_observation("PSR J1922+37", cache_dir=td, source="fast",
                                               required_raw_bytes=6144)
            self.assertEqual(res2["source_kind"], "fast")
            self.assertEqual(fast_call.call_args.args[0], "J1922+3745")
            with self.assertRaises(OnlineSourceError) as ctx:
                resolve_online_observation("J0437-4715", cache_dir=td, source="bogus")
            self.assertIn("fast", str(ctx.exception))

    def test_online_single_file_download_then_online_checked_cache_hit(self):
        found = _fake_found()
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)

            def fake_download(url, local_name, expected_size, cache_dir, **kwargs):
                self.assertEqual(url, FORMAL_1)
                self.assertEqual(expected_size, 16_868_160)
                dest = Path(cache_dir) / "downloads" / local_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"FAKE-PAZI" * 100)
                return {
                    "cache_path": str(dest), "local_filename": local_name,
                    "size_bytes": dest.stat().st_size,
                    "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                    "from_cache": False,
                }

            with patch.object(fast_public, "search_fast_singlepulse_files", return_value=found), \
                 patch.object(fast_public, "_probe_remote_size", return_value=16_868_160), \
                 patch.object(fast_public, "_download_public_file", side_effect=fake_download), \
                 patch.object(fast_public, "_inspect_fast_file", side_effect=_fake_inspect):
                res = fast_public.resolve_fast_singlepulse(
                    "J1922+3745", cache_dir=cache, required_raw_bytes=4352, retries=1)
            self.assertEqual(res["source_kind"], "fast")
            self.assertEqual(res["source_status"], "downloaded_online")
            self.assertTrue(res["has_time_axis"])
            self.assertEqual(res["filename"], "00007_20250811_SP_0001_sub007.pazi")
            self.assertEqual(res["file_count"], 1)
            self.assertEqual(res["payload_bytes"], 16_777_216)
            prov = res["provenance"]
            self.assertEqual(prov["dataset_doi"], "10.57760/sciencedb.o00138.00019")
            self.assertEqual(prov["file_id"], "a" * 32)
            self.assertEqual(prov["archive_group"], "formal_snr6")
            self.assertEqual(prov["license"], fast_public.FAST_LICENSE)
            self.assertTrue((cache / "downloads" / Path(res["path"]).name).is_file())
            sidecar = fast_public._fast_sidecar_path(cache, "J1922+3745")
            self.assertTrue(sidecar.is_file())
            saved = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertEqual(saved["file_id"], "a" * 32)
            self.assertEqual(saved["sha256"], res["sha256"])

            # Online lookup succeeds again -> verified cache hit, no re-download.
            with patch.object(fast_public, "search_fast_singlepulse_files", return_value=found), \
                 patch.object(fast_public, "_inspect_fast_file", side_effect=_fake_inspect), \
                 patch.object(fast_public, "_download_public_file",
                              side_effect=AssertionError("cache hit must not re-download")), \
                 patch.object(fast_public, "_probe_remote_size",
                              side_effect=AssertionError("cache hit must not probe")):
                res2 = fast_public.resolve_fast_singlepulse(
                    "J1922+3745", cache_dir=cache, required_raw_bytes=4352, retries=1)
            self.assertEqual(res2["source_status"], "cache_hit_online_checked")
            self.assertEqual(res2["sha256"], res["sha256"])
            self.assertEqual(res2["file_count"], 1)

    def test_offline_cache_fallback_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            downloads = cache / "downloads"
            downloads.mkdir(parents=True)
            local_name = "fast__J1922+3745__00007_20250811_SP_0001_sub007.pazi"
            fp = downloads / local_name
            fp.write_bytes(b"FAKE-PAZI" * 100)
            digest = hashlib.sha256(fp.read_bytes()).hexdigest()
            prov = {
                "archive": "ScienceDB FAST single-pulse",
                "dataset_doi": fast_public.FAST_DATASET_DOI,
                "source_status": "downloaded_online",
            }
            fast_public._write_sidecar(cache, fast_public._fast_sidecar_path(cache, "J1922+3745").name, {
                "target": "J1922+3745", "local_filename": local_name,
                "filename": "00007_20250811_SP_0001_sub007.pazi",
                "file_id": "a" * 32, "url": FORMAL_1,
                "archive_path": "/V1/fake.pazi", "archive_group": "formal_snr6",
                "size_bytes": fp.stat().st_size, "sha256": digest, "provenance": prov,
            })
            with patch.object(fast_public, "_inspect_fast_file", side_effect=_fake_inspect):
                res = fast_public.resolve_fast_singlepulse(
                    "J1922+3745", cache_dir=cache, required_raw_bytes=4352,
                    online=False, allow_local_fallback=True, retries=1)
                self.assertEqual(res["source_kind"], "fast")
                self.assertEqual(res["source_status"], "cache_fallback")
                self.assertFalse(res["online_checked"])
                self.assertEqual(res["sha256"], digest)
                self.assertTrue(res["has_time_axis"])

                # Online listing failure with verified cache -> auxiliary fallback.
                with patch.object(fast_public, "search_fast_singlepulse_files",
                                  side_effect=RuntimeError("network down")):
                    res2 = fast_public.resolve_fast_singlepulse(
                        "J1922+3745", cache_dir=cache, required_raw_bytes=4352,
                        online=True, allow_local_fallback=True, retries=1)
                self.assertEqual(res2["source_status"], "cache_fallback")
                self.assertTrue(res2["online_checked"])
                self.assertIn("network down", res2["online_error"] or "")

            # Tampering with the cached bytes must invalidate it.
            raw = bytearray(fp.read_bytes())
            raw[0] ^= 0xFF
            fp.write_bytes(bytes(raw))
            with patch.object(fast_public, "_inspect_fast_file", side_effect=_fake_inspect):
                with self.assertRaises(Exception) as ctx:
                    fast_public.resolve_fast_singlepulse(
                        "J1922+3745", cache_dir=cache, required_raw_bytes=4352,
                        online=False, allow_local_fallback=True, retries=1)
            self.assertIn("no verified cache fallback", str(ctx.exception))

    def test_online_tampered_cache_is_not_reused_and_is_redownloaded(self):
        found = _fake_found()
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            downloads = cache / "downloads"
            downloads.mkdir(parents=True)
            local_name = fast_public._safe_name(
                "fast__J1922+3745__00007_20250811_SP_0001_sub007.pazi")
            fp = downloads / local_name
            fp.write_bytes(b"TAMPERED-OLD" * 100)
            sidecar_payload = {
                "target": "J1922+3745", "local_filename": local_name,
                "filename": "00007_20250811_SP_0001_sub007.pazi",
                "file_id": "a" * 32, "url": FORMAL_1,
                "archive_path": "/V1/fake.pazi", "archive_group": "formal_snr6",
                "size_bytes": fp.stat().st_size,
                "sha256": "0" * 64,  # does not match tampered bytes
                "provenance": {"archive": "fake"},
            }
            fast_public._write_sidecar(
                cache, fast_public._fast_sidecar_path(cache, "J1922+3745").name, sidecar_payload)

            def fake_download(url, name, expected_size, cache_dir, **kwargs):
                dest = Path(cache_dir) / "downloads" / name
                dest.write_bytes(b"FRESH-PAZI" * 100)
                return {
                    "cache_path": str(dest), "local_filename": name,
                    "size_bytes": dest.stat().st_size,
                    "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                    "from_cache": False,
                }

            with patch.object(fast_public, "search_fast_singlepulse_files", return_value=found), \
                 patch.object(fast_public, "_probe_remote_size", return_value=16_868_160), \
                 patch.object(fast_public, "_download_public_file", side_effect=fake_download) as dl, \
                 patch.object(fast_public, "_inspect_fast_file", side_effect=_fake_inspect):
                res = fast_public.resolve_fast_singlepulse(
                    "J1922+3745", cache_dir=cache, required_raw_bytes=4352, retries=1)
            self.assertTrue(dl.called)
            self.assertEqual(res["source_status"], "downloaded_online")
            self.assertNotEqual(res["sha256"], "0" * 64)
            self.assertEqual(fp.read_bytes(), b"FRESH-PAZI" * 100)

    def test_resolver_rejects_other_pulsars_for_fast_source(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(Exception) as ctx:
                fast_public.resolve_fast_singlepulse(
                    "J0437-4715", cache_dir=Path(td), required_raw_bytes=100,
                    online=False, retries=1)
            self.assertIn("only PSR J1922+3745", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()