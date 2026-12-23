"""Header-parsing tests for .fil and SigMF adapters.

All files created here live only in a temporary directory and are clearly
synthetic parser fixtures (NOT presented as real observations).
"""
import json
import os
import tempfile
import unittest

import numpy as np

from lightyear_moment.sources import open_source
from lightyear_moment.sources.fil import FILSource
from lightyear_moment.sources.sigmf import SigMFSource, _datatype_to_dtype


class TestFILAdapter(unittest.TestCase):
    def _write_fil(self, tmp, nbits=8, nchans=2, payload=b"\x01\x02\x03\x04\x05\x06\x07\x08"):
        header = (
            "HEADER_START\n"
            "source_name=TEST_FIXTURE_ONLY\n"
            "telescope_id=6\n"
            "machine_id=0\n"
            "data_type=1\n"
            f"nchans={nchans}\n"
            f"nbits={nbits}\n"
            "nifs=1\n"
            "tstart=60000.5\n"
            "tsamp=64.0\n"
            "fch1=1400.0\n"
            "foff=-0.5\n"
            "src_raj=123456.78\n"
            "src_dej=-123456.7\n"
            "HEADER_END\n"
        ).encode("ascii")
        p = os.path.join(tmp, "fixture.fil")
        with open(p, "wb") as f:
            f.write(header + payload)
        return p, len(header)

    def test_header_parse_and_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, hlen = self._write_fil(tmp)
            src = open_source(p)
            self.assertIsInstance(src, FILSource)
            md = src.inspect()
            self.assertEqual(md.adapter, "fil")
            self.assertEqual(md.target, "TEST_FIXTURE_ONLY")
            self.assertEqual(md.telescope, "Parkes")
            self.assertEqual(md.channels, 2)
            self.assertEqual(md.n_blocks, 1)
            self.assertEqual(md.samples_per_block, 8)
            self.assertEqual(md.data_column_offset_bytes, hlen)
            self.assertAlmostEqual(md.start_mjd, 60000.5, places=8)
            # 8 scalar samples / (2 chans * 1 ifs) = 4 time samples * 64 us
            self.assertAlmostEqual(md.duration_seconds, 4 * 64e-6, places=9)
            arr = src.read_block(0)
            np.testing.assert_array_equal(arr, np.arange(1, 9, dtype=np.uint8))
            np.testing.assert_array_equal(src.read_block(0, 2, 5), np.arange(3, 6, dtype=np.uint8))

    def test_packed_bits_detected_but_not_decoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, _ = self._write_fil(tmp, nbits=2, payload=b"\x00" * 16)
            src = open_source(p)
            with self.assertRaises(NotImplementedError):
                src.inspect()


class TestSigMFAdapter(unittest.TestCase):
    def _write_sigmf(self, tmp, datatype="ri16_le", samples=None, start="2024-01-01T00:00:00Z", rate=1000.0):
        samples = np.array([0, 1, -1, 2, -2, 3, -3, 4, -4, 5], dtype="<i2") if samples is None else samples
        data_path = os.path.join(tmp, "fixture.sigmf-data")
        meta_path = os.path.join(tmp, "fixture.sigmf-meta")
        samples.tofile(data_path)
        meta = {
            "global": {"core:datatype": datatype, "datatype": datatype,
                       "sample_rate": rate, "description": "SYNTHETIC PARSER FIXTURE ONLY"},
            "captures": [{"sample_start": 0, "datetime": start}],
            "annotations": [],
        }
        with open(meta_path, "w") as f:
            json.dump(meta, f)
        return data_path, meta_path, samples

    def test_meta_and_data_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path, meta_path, samples = self._write_sigmf(tmp)
            # opening via either .sigmf-data or .sigmf-meta must work
            for p in (data_path, meta_path):
                src = open_source(p)
                self.assertIsInstance(src, SigMFSource)
                md = src.inspect()
                self.assertEqual(md.adapter, "sigmf")
                self.assertEqual(md.n_blocks, 1)
                self.assertEqual(md.samples_per_block, 10)
                self.assertAlmostEqual(md.start_mjd, 60310.0, places=6)  # 2024-01-01
                self.assertAlmostEqual(md.duration_seconds, 10 / 1000.0, places=5)
                arr = src.read_block(0)
                np.testing.assert_array_equal(arr, samples)
                np.testing.assert_array_equal(src.read_block(0, 2, 6), samples[2:6])

    def test_datatype_parser(self):
        dt, cplx, size = _datatype_to_dtype("cf32_le")
        self.assertTrue(cplx)
        self.assertEqual(size, 8)
        self.assertEqual(dt, np.dtype("<c8"))
        dt, cplx, size = _datatype_to_dtype("ci16_le")
        self.assertTrue(cplx)
        self.assertEqual(size, 4)
        self.assertEqual(dt, np.dtype("<i2"))


if __name__ == "__main__":
    unittest.main()