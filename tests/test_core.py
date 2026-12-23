import hashlib
import struct
import unittest

import numpy as np

from lightyear_moment.core import (
    purify, remove_dc, detrend_linear, first_difference, to_raw_bytes,
    sha256_counter_whiten, hkdf_whiten, generate_dice, generate_decimal_digits,
    generate_range, rejection_map,
)


class TestPurify(unittest.TestCase):
    def test_dc_and_linear_detrend(self):
        t = np.arange(100, dtype=np.float64)
        x = (3.0 + 0.5 * t)[None, :] + np.zeros((4, 100))
        out = detrend_linear(remove_dc(x), axis=-1)
        self.assertLess(np.max(np.abs(out)), 1e-9)

    def test_first_difference(self):
        np.testing.assert_array_equal(first_difference(np.array([[1, 4, 9, 16]])), np.array([[3, 5, 7]]))

    def test_purify_removes_injected_spike(self):
        rng = np.random.default_rng(123)
        x = rng.normal(0, 1, size=(3, 5, 200))
        x[1, 2, 100] = 5000.0
        res = purify(x, detrend=False, difference=True, mad_k=4.0, per_series=True)
        self.assertEqual(res["stats"]["mad_clip"]["series_count"], 15)
        self.assertGreaterEqual(res["stats"]["mad_clip"]["outliers_removed"], 1)
        self.assertEqual(res["values"].ndim, 1)
        self.assertEqual(res["stats"]["final_samples"], res["values"].size)
        self.assertEqual(res["stats"]["after_prep_samples"], 15 * 199)

    def test_to_raw_bytes(self):
        vals = np.array([-1.4, 0.0, 2.6, 40000.0])
        raw = to_raw_bytes(vals, "<i2")
        self.assertEqual(len(raw), 8)
        arr = np.frombuffer(raw, dtype="<i2")
        np.testing.assert_array_equal(arr, np.array([-1, 0, 3, 32767], dtype="<i2"))


class TestWhiten(unittest.TestCase):
    def test_sha256_counter_mode_exact_and_deterministic(self):
        raw = bytes(range(256)) * 4  # 1024 bytes
        salt = b"\x11" * 32
        out, info = sha256_counter_whiten(raw, 64, salt=salt)
        self.assertEqual(len(out), 64)
        exp0 = hashlib.sha256(salt + struct.pack(">Q", 0) + raw[:64]).digest()
        exp1 = hashlib.sha256(salt + struct.pack(">Q", 1) + raw[64:128]).digest()
        self.assertEqual(out, exp0 + exp1)
        self.assertEqual(info["hash_blocks"], 2)
        self.assertEqual(info["raw_bytes_consumed"], 128)
        self.assertFalse(info["salt_persisted"])
        out2, _ = sha256_counter_whiten(raw, 64, salt=salt)
        self.assertEqual(out, out2)
        out3, _ = sha256_counter_whiten(raw, 64, salt=b"\x22" * 32)
        self.assertNotEqual(out, out3)

    def test_sha256_counter_insufficient_raw_raises(self):
        with self.assertRaises(ValueError):
            sha256_counter_whiten(b"\x00" * 63, 32, salt=b"\x01" * 32)

    def test_hkdf_whiten(self):
        raw = bytes(range(256)) * 4
        out, info = hkdf_whiten(raw, 100)
        self.assertEqual(len(out), 100)
        self.assertFalse(info["salt_persisted"])
        out2, _ = hkdf_whiten(raw, 100, salt=b"\x02" * 32)
        self.assertEqual(len(out2), 100)


class TestDigitMapping(unittest.TestCase):
    def test_rejection_boundary_and_mapping(self):
        # 252..255 discarded; 0..5 -> dice 1..6
        stream = bytes([252, 253, 254, 255, 0, 1, 2, 3, 4, 5])
        res = generate_dice(stream, 6)
        np.testing.assert_array_equal(res["values"], np.array([1, 2, 3, 4, 5, 6]))
        self.assertEqual(res["bytes_discarded"], 4)
        self.assertEqual(res["bytes_consumed"], 10)
        self.assertEqual(res["accept_limit"], 252)

    def test_decimal_digits(self):
        stream = bytes([250, 255, 0, 9, 10, 249])
        res = generate_decimal_digits(stream, 4)
        np.testing.assert_array_equal(res["values"], np.array([0, 9, 0, 9]))
        self.assertEqual(res["bytes_discarded"], 2)

    def test_generic_range_and_insufficient(self):
        res = generate_range(bytes([0, 1, 2, 3]), 4, 10, 13)
        np.testing.assert_array_equal(res["values"], np.array([10, 11, 12, 13]))
        with self.assertRaises(ValueError):
            rejection_map(bytes([255, 254]), 1, 1, 6)

    def test_dice_from_random_bytes(self):
        rng = np.random.default_rng(7)
        stream = rng.integers(0, 256, size=5000, dtype=np.uint8).tobytes()
        res = generate_dice(stream, 1000)
        self.assertEqual(res["values"].size, 1000)
        self.assertTrue(set(np.unique(res["values"])) <= set(range(1, 7)))


if __name__ == "__main__":
    unittest.main()