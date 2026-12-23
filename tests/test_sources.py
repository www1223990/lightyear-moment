import unittest

import numpy as np

from lightyear_moment.config import DOWNLOADS_DIR, LEGACY_RAW_RF
from lightyear_moment.sources import open_source, detect_adapter_class
from lightyear_moment.sources.psrfits import PSRFITSSource

EXTRA_RF = DOWNLOADS_DIR / "paf_241013_233305_B01.rf"


class TestPSRFITS(unittest.TestCase):
    def test_main_real_file_metadata(self):
        self.assertTrue(LEGACY_RAW_RF.exists())
        src = open_source(str(LEGACY_RAW_RF))
        self.assertIsInstance(src, PSRFITSSource)
        md = src.inspect()
        self.assertEqual(md.adapter, "psrfits")
        self.assertEqual(md.telescope, "Parkes")
        self.assertEqual(md.target, "J0437-4715")
        self.assertEqual(md.project, "P737")
        self.assertEqual(md.backend, "Boreas")
        self.assertEqual(md.obs_mode, "PSR")
        self.assertEqual(md.n_blocks, 4)
        self.assertEqual(md.channels, 288)
        self.assertEqual(md.pols, 4)
        self.assertEqual(md.phase_bins, 1024)
        self.assertEqual(md.samples_per_block, 1024 * 288 * 4)
        self.assertEqual(md.payload_bytes_per_block, 1024 * 288 * 4 * 2)
        self.assertEqual(md.data_column_offset_bytes, 12780)
        self.assertEqual(md.byte_order, "big-endian")
        self.assertEqual(md.sha256, "5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d")
        self.assertEqual(md.extra["subint_extensions"][0]["tdim"], "(1024,288,4)")
        self.assertEqual(md.extra["subint_extensions"][0]["naxis1_bytes"], 2372076)
        self.assertEqual(md.extra["subint_extensions"][0]["header_offset"], 31680)
        self.assertEqual(md.extra["subint_extensions"][0]["header_end_offset"], 40320)
        # coverage & timing
        self.assertAlmostEqual(md.start_mjd, 60600.67247697, places=6)
        self.assertAlmostEqual(md.duration_seconds, 80.1358, delta=0.02)
        self.assertTrue(md.start_utc.startswith("2024-10-17T16:08:22"))
        self.assertTrue(md.end_utc.startswith("2024-10-17T16:09:42"))
        # contiguous-ish subints
        self.assertEqual([b.index for b in md.blocks], [0, 1, 2, 3])
        self.assertAlmostEqual(md.blocks[0].nominal_duration_seconds, 7.979505, places=4)
        self.assertAlmostEqual(md.blocks[1].nominal_duration_seconds, 30.0, places=4)
        for b in md.blocks:
            self.assertLess(b.start_mjd, b.end_mjd)

    def test_read_block_matches_raw_bytes(self):
        src = open_source(str(LEGACY_RAW_RF))
        md = src.inspect()
        blk0 = src.read_block(0)
        self.assertEqual(blk0.size, md.samples_per_block)
        self.assertEqual(str(blk0.dtype), "int16")
        # direct raw file offset check (first 8 values)
        import numpy as np
        raw = np.fromfile(str(LEGACY_RAW_RF), dtype=">i2", count=8, offset=40320 + 12780)
        np.testing.assert_array_equal(blk0[:8], raw.astype(np.int16))
        self.assertLess(int(blk0.min()), -30000)
        self.assertGreater(int(blk0.max()), 30000)
        # partial read equals slice of full block
        part = src.read_block(1, 100, 110)
        full = src.read_block(1, 0, 200)
        np.testing.assert_array_equal(part, full[100:110])

    def test_extra_independent_real_source(self):
        if not EXTRA_RF.exists():
            self.skipTest("extra downloaded J1022+1001 file not present")
        src = open_source(str(EXTRA_RF))
        md = src.inspect()
        self.assertEqual(md.target, "J1022+1001")
        self.assertEqual(md.telescope, "Parkes")
        self.assertEqual(md.project, "P737")
        self.assertEqual(md.n_blocks, 3)
        self.assertEqual(md.sha256, "99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239")
        self.assertTrue(md.start_utc.startswith("2024-10-13T23:33:05"))
        self.assertEqual(md.channels, 288)
        self.assertEqual(md.pols, 4)
        self.assertEqual(md.phase_bins, 1024)

    def test_registry_detects_psrfits(self):
        self.assertIs(detect_adapter_class(str(LEGACY_RAW_RF)), PSRFITSSource)


if __name__ == "__main__":
    unittest.main()