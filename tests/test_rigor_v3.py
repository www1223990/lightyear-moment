import unittest

import numpy as np

from lightyear_moment.entropy_rigor_v3 import (
    _health_thresholds,
    adversarial_checks,
    extractor_analysis,
    health_tests,
)


class TestRigorV3Helpers(unittest.TestCase):
    def test_health_thresholds_rct_formula(self):
        th = _health_thresholds(7.294468713639780)
        # 1 + ceil(20 / 7.294...)
        self.assertEqual(th["rct_cutoff_runs"], 4)
        self.assertGreaterEqual(th["apt_cutoff_bonferroni_256_alpha_2^-28"], th["apt_cutoff_alpha_2^-20"])

    def test_health_tests_constant_stream_fails(self):
        data = b"\x00" * 20000
        res = health_tests(data, 7.294468713639780)
        self.assertFalse(res["rct"]["pass"])
        self.assertEqual(res["rct"]["max_identical_run"], 20000)
        self.assertGreater(res["apt_non_overlapping_windows"]["windows_exceeding_bonferroni_cutoff"], 0)

    def test_health_tests_uniform_random_passes(self):
        rng = np.random.default_rng(123)
        data = rng.integers(0, 256, size=200000, dtype=np.uint8).tobytes()
        res = health_tests(data, 7.294468713639780)
        self.assertTrue(res["rct"]["pass"])
        self.assertEqual(res["apt_non_overlapping_windows"]["windows_exceeding_bonferroni_cutoff"], 0)

    def test_adversarial_flags_replay_and_periodic(self):
        rng = np.random.default_rng(7)
        base = rng.integers(0, 256, size=200000, dtype=np.uint8).tobytes()
        profile = rng.integers(0, 256, size=1024, dtype=np.uint8).tobytes()
        out = adversarial_checks(base, profile, 7.294468713639780)
        self.assertTrue(out["cases"]["replay_1024_byte_chunk"]["detected_by_either_health_test_or_compression"])
        self.assertTrue(out["cases"]["periodic_profile_1024"]["detected_by_either_health_test_or_compression"])
        self.assertTrue(out["cases"]["replay_1024_byte_chunk"]["detected_by_compression_ratio_below_0_99"])
        self.assertFalse(out["cases"]["shuffled_histogram_control"]["detected_by_either_health_test_or_compression"])
        self.assertLess(out["cases"]["replay_1024_byte_chunk"]["compression"]["zlib_ratio"], 0.2)

    def test_extractor_analysis_warns_on_assumptions(self):
        out = extractor_analysis(7.294468713639780)
        self.assertIn("rigor_findings", out)
        self.assertTrue(any("2-universal" in x for x in out["rigor_findings"]))
        self.assertTrue(any("joint" in x for x in out["rigor_findings"]))
        rows = out["parameter_table_assumption_warning"]
        self.assertTrue(all("STRONG AND UNPROVEN" in r["iid_bytes_assumption"] for r in rows))


if __name__ == "__main__":
    unittest.main()