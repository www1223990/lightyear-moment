"""Tests for opt-in lossless quantization modes in core.purify."""
import unittest

import numpy as np

from lightyear_moment.core.purify import (
    INT32_LOW8_QUANTIZATION_MODE,
    LEGACY_QUANTIZATION_MODE,
    MOD16_WRAP_QUANTIZATION_MODE,
    purify_payload,
    quantize_entropy_residuals,
)


class TestQuantizeEntropyResiduals(unittest.TestCase):
    def test_modes_clip_counts_ranges_and_equivalence(self):
        vals = np.array(
            [-65501, -32769, -1, 0, 1, 32767, 32768, 64271, 65535, 65536],
            dtype=np.float64,
        )
        raw_i32, s32 = quantize_entropy_residuals(
            vals, quantization_mode=INT32_LOW8_QUANTIZATION_MODE)
        raw_m16, sm16 = quantize_entropy_residuals(
            vals, quantization_mode=MOD16_WRAP_QUANTIZATION_MODE, mod16_output="low8")
        raw_u16, su16 = quantize_entropy_residuals(
            vals, quantization_mode=MOD16_WRAP_QUANTIZATION_MODE, mod16_output="u16le")
        raw_legacy, s_legacy = quantize_entropy_residuals(
            vals, quantization_mode=LEGACY_QUANTIZATION_MODE)

        self.assertEqual(len(raw_i32), vals.size)
        self.assertEqual(raw_m16, raw_i32)
        expected_low = (vals.astype(np.int64) & 0xFF).astype(np.uint8).tobytes()
        self.assertEqual(raw_m16, expected_low)
        self.assertEqual(len(raw_u16), vals.size * 2)
        expected_pairs = []
        for v in vals.astype(np.int64):
            w = int(v % 65536)
            expected_pairs.extend([w & 0xFF, (w >> 8) & 0xFF])
        self.assertEqual(list(raw_u16), expected_pairs)

        self.assertEqual(s32["clipped_count"], 0)
        self.assertEqual(sm16["clipped_count"], 0)
        self.assertEqual(su16["clipped_count"], 0)
        self.assertEqual(s32["saturated"], 0)
        self.assertEqual(sm16["saturated"], 0)
        self.assertEqual(s32["byte_order"], "little-endian")
        self.assertEqual(sm16["byte_order"], "little-endian")
        self.assertIn("low 8 bits", s32["bit_selection"])
        self.assertIn("low 8 bits", sm16["bit_selection"])
        self.assertIn("full 16-bit little-endian", su16["bit_selection"])
        self.assertEqual(s32["bytes_per_residual"], 1)
        self.assertEqual(sm16["bytes_per_residual"], 1)
        self.assertEqual(su16["bytes_per_residual"], 2)
        self.assertEqual(sm16["residual_min"], -65501.0)
        self.assertEqual(sm16["residual_max"], 65536.0)
        self.assertEqual(sm16["rounded_min"], -65501)
        self.assertEqual(sm16["rounded_max"], 65536)
        self.assertEqual(sm16["wrap_modulus"], 65536)
        self.assertEqual(sm16["wrapped_count"], 4)  # three negative values + 65536

        # Legacy mode still clips the six out-of-int16 values and keeps 2 B/value.
        self.assertEqual(len(raw_legacy), vals.size * 2)
        self.assertEqual(s_legacy["saturated"], 6)
        self.assertEqual(s_legacy["clipped_count"], 6)
        arr_i16 = np.frombuffer(raw_legacy, dtype="<i2")
        self.assertEqual(int(arr_i16[0]), -32768)
        self.assertEqual(int(arr_i16[-1]), 32767)

    def test_u16le_explicit_byte_order(self):
        raw_u16, _ = quantize_entropy_residuals(
            np.array([-1.0, 1.0, 32768.0]),
            quantization_mode=MOD16_WRAP_QUANTIZATION_MODE, mod16_output="u16le")
        self.assertEqual(list(raw_u16), [255, 255, 1, 0, 0, 128])

    def test_invalid_mode_and_arguments_rejected(self):
        vals = np.array([1.0, -1.0])
        with self.assertRaises(ValueError):
            quantize_entropy_residuals(vals, quantization_mode="unknown")
        with self.assertRaises(ValueError):
            quantize_entropy_residuals(
                vals, quantization_mode=MOD16_WRAP_QUANTIZATION_MODE, mod16_output="bad")
        with self.assertRaises(ValueError):
            quantize_entropy_residuals(
                vals, quantization_mode=INT32_LOW8_QUANTIZATION_MODE, mod16_output="u16le")


class TestPurifyPayloadQuantizationModes(unittest.TestCase):
    def _alternating_payload(self):
        # DC removal + first difference yields +/-65535 residuals; all are
        # outside int16 and must survive MAD(k=4.0) because the MAD is large.
        return np.tile(np.array([-32768, 32767], dtype=np.int32), 128)

    def test_legacy_default_unchanged_and_new_modes_saturation_free(self):
        payload = self._alternating_payload()
        kw = dict(
            adapter_name="psrfits", pols=1, channels=1, phase_bins=256,
            mad_k=4.0, input_sample_dtype="int16",
        )
        legacy_default = purify_payload(payload, **kw)
        legacy_explicit = purify_payload(payload, quantization_mode="legacy_int16_clip", **kw)
        self.assertEqual(legacy_default["raw_bytes"], legacy_explicit["raw_bytes"])
        self.assertEqual(legacy_default["stats"]["quantization"]["dtype"], "<i2")
        self.assertEqual(legacy_default["stats"]["output_bytes"], 2 * legacy_default["stats"]["kept_samples"])
        self.assertGreater(legacy_default["stats"]["quantization"]["saturated"], 0)
        self.assertEqual(legacy_default["stats"]["quantization_mode"], "legacy_int16_clip")

        mod16 = purify_payload(
            payload, quantization_mode="mod16_wrap", mod16_output="low8", **kw)
        int32 = purify_payload(payload, quantization_mode="int32_diff_low8", **kw)
        u16 = purify_payload(
            payload, quantization_mode="mod16_wrap", mod16_output="u16le", **kw)

        kept = legacy_default["stats"]["kept_samples"]
        self.assertGreater(kept, 0)
        self.assertEqual(len(mod16["raw_bytes"]), kept)
        self.assertEqual(len(int32["raw_bytes"]), kept)
        self.assertEqual(len(u16["raw_bytes"]), 2 * kept)
        self.assertEqual(mod16["raw_bytes"], int32["raw_bytes"])
        self.assertEqual(mod16["stats"]["quantization"]["clipped_count"], 0)
        self.assertEqual(int32["stats"]["quantization"]["clipped_count"], 0)
        self.assertEqual(u16["stats"]["quantization"]["clipped_count"], 0)
        self.assertEqual(mod16["stats"]["output_bytes"], kept)
        self.assertEqual(int32["stats"]["output_bytes"], kept)
        self.assertEqual(u16["stats"]["output_bytes"], 2 * kept)
        self.assertEqual(mod16["stats"]["quantization"]["residual_min"], -65535.0)
        self.assertEqual(mod16["stats"]["quantization"]["residual_max"], 65535.0)
        self.assertGreater(mod16["stats"]["quantization"]["wrapped_count"], 0)
        self.assertEqual(mod16["stats"]["quantization_mode"], "mod16_wrap")
        self.assertIn("wrapped uint16", mod16["stats"]["output_dtype"])
        self.assertIn("low 8 bits", int32["stats"]["quantization"]["bit_selection"])

    def test_purify_payload_rejects_invalid_modes(self):
        payload = np.arange(32, dtype=np.int16)
        kw = dict(adapter_name="psrfits", pols=1, channels=1, phase_bins=32)
        with self.assertRaises(ValueError):
            purify_payload(payload, quantization_mode="nope", **kw)
        with self.assertRaises(ValueError):
            purify_payload(payload, quantization_mode="mod16_wrap", mod16_output="nope", **kw)
        with self.assertRaises(ValueError):
            purify_payload(payload, quantization_mode="int32_diff_low8", mod16_output="u16le", **kw)


if __name__ == "__main__":
    unittest.main()