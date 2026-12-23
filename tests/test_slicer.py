import unittest

from lightyear_moment.config import LEGACY_RAW_RF
from lightyear_moment.sources import open_source
from lightyear_moment.timeaxis.slicer import (
    SliceError, SliceSpec, estimate_raw_samples_for_digits, parse_time_to_mjd, slice_source,
)


class TestSlicer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = open_source(str(LEGACY_RAW_RF))
        cls.md = cls.src.inspect()

    def test_parse_time_forms(self):
        a = parse_time_to_mjd("2024-10-17T16:08:22Z")
        b = parse_time_to_mjd("MJD 60600.67247685185")
        c = parse_time_to_mjd(60600.67247685185)
        self.assertAlmostEqual(a, b, places=7)
        self.assertAlmostEqual(a, c, places=7)

    def test_time_window(self):
        res = slice_source(self.src, SliceSpec(
            start_time="2024-10-17T16:08:30Z", end_time="2024-10-17T16:09:15Z"))
        s = res.summary
        self.assertEqual(s["block_indices"], [1, 2])
        self.assertEqual(s["n_raw_samples"], 2 * self.md.samples_per_block)
        self.assertEqual(s["n_raw_bytes"], 2 * self.md.payload_bytes_per_block)
        self.assertFalse(s["phase_extrapolated"])
        self.assertLessEqual(s["actual_start_mjd"], s["requested_start_mjd"])
        self.assertGreaterEqual(s["actual_end_mjd"], s["requested_end_mjd"])
        self.assertEqual(res.chunk.data.size, s["n_raw_samples"])

    def test_data_length_samples_and_bytes(self):
        res = slice_source(self.src, SliceSpec(data_length=131072, data_length_unit="samples"))
        self.assertEqual(res.summary["n_raw_samples"], 131072)
        self.assertEqual(res.summary["n_raw_bytes"], 262144)
        self.assertEqual(res.summary["block_indices"], [0])
        self.assertTrue(res.summary["block_slices"][0]["truncated"])
        self.assertTrue(res.summary["time_end_approximate"])
        res_b = slice_source(self.src, SliceSpec(data_length=262144, data_length_unit="bytes"))
        self.assertEqual(res_b.summary["n_raw_bytes"], 262144)
        self.assertEqual(res_b.summary["n_raw_samples"], 131072)

    def test_data_length_subints(self):
        res = slice_source(self.src, SliceSpec(data_length=2, data_length_unit="subints"))
        self.assertEqual(res.summary["block_indices"], [0, 1])
        self.assertEqual(res.summary["n_raw_samples"], 2 * self.md.samples_per_block)

    def test_duration_seconds(self):
        res = slice_source(self.src, SliceSpec(
            start_time="2024-10-17T16:08:30Z", duration_seconds=35.0))
        s = res.summary
        self.assertEqual(s["block_indices"], [1, 2])
        self.assertAlmostEqual(s["requested_end_mjd"] - s["requested_start_mjd"], 35.0 / 86400.0, places=10)
        self.assertFalse(s["phase_extrapolated"])

    def test_output_digits_reverse_estimate(self):
        est = estimate_raw_samples_for_digits(100000, bytes_per_sample=2)
        self.assertGreaterEqual(est["raw_samples_needed"], 101588)
        res = slice_source(self.src, SliceSpec(output_digits=100000))
        s = res.summary
        self.assertEqual(s["n_raw_samples"], est["raw_samples_needed"])
        self.assertGreaterEqual(s["n_raw_bytes"], est["hash_blocks"] * 64)
        self.assertEqual(s["requested_digits"], 100000)

    def test_out_of_coverage_raises_with_range(self):
        with self.assertRaises(SliceError) as cm:
            slice_source(self.src, SliceSpec(start_time="2035-01-01T00:00:00Z", duration_seconds=10))
        msg = str(cm.exception)
        self.assertIn("outside", msg)
        self.assertIn(self.md.start_utc[:19], msg)
        self.assertIn(self.md.end_utc[:19], msg)

    def test_partial_overrun_raises(self):
        with self.assertRaises(SliceError):
            slice_source(self.src, SliceSpec(start_time="2024-10-17T16:08:30Z",
                                             end_time="2024-10-17T16:10:30Z"))

    def test_allow_phase_extrapolation_flags_and_clips(self):
        res = slice_source(self.src, SliceSpec(
            start_time="2035-01-01T00:00:00Z", duration_seconds=10.0, allow_phase_extrapolation=True))
        s = res.summary
        self.assertTrue(s["phase_extrapolated"])
        self.assertTrue(bool(s["extrapolation_note"]))
        self.assertAlmostEqual(s["actual_start_mjd"], self.md.start_mjd, places=6)
        # block-granular selection: whole overlapping SUBINTs are included
        self.assertGreaterEqual(s["actual_duration_seconds"], 10.0)
        self.assertLess(s["actual_duration_seconds"], 40.0)

    def test_mutually_exclusive_end_conditions(self):
        with self.assertRaises(SliceError):
            SliceSpec(end_time="2024-10-17T16:08:30Z", duration_seconds=5)
        with self.assertRaises(SliceError):
            SliceSpec(data_length=10, output_digits=10)

    def test_insufficient_data_raises(self):
        with self.assertRaises(SliceError) as cm:
            slice_source(self.src, SliceSpec(data_length=100_000_000, data_length_unit="samples"))
        self.assertIn("insufficient raw data", str(cm.exception))


if __name__ == "__main__":
    unittest.main()