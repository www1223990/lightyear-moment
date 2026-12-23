"""Stage-2 tests: payload purification, fusion, whitening v2, mapping, pipeline."""
import hashlib
import json
import os
import struct
import tempfile
import unittest

import numpy as np

from lightyear_moment.config import (
    DOWNLOADS_DIR, LEGACY_RAW_RF, MERGE_HASH_MIX_DOMAIN, STAGE2_WHITEN_DOMAIN,
)
from lightyear_moment.core.map_digits import (
    format_values, generate_decimal_digits, generate_dice, generate_range, rejection_map,
)
from lightyear_moment.core.purify import purify_payload
from lightyear_moment.core.whiten import csprng_expand_whiten, sha256_counter_whiten_v2
from lightyear_moment.pipeline import GenerateError, _resolve_source_paths, generate_entropy
from lightyear_moment.sources.merge import FusionError, SourceEntropy, merge_entropy

EXTRA_RF = DOWNLOADS_DIR / "paf_241013_233305_B01.rf"


def _se(entry_id, raw, sid=None):
    return SourceEntropy(
        entry_id=entry_id, path=f"/tmp/{entry_id}.rf", source_id=sid or f"psrfits:{entry_id}:test",
        source_file_sha256=hashlib.sha256(raw).hexdigest(), target=f"TARGET_{entry_id}",
        telescope="Parkes", slice_start_utc="2024-01-01T00:00:00.000Z",
        slice_end_utc="2024-01-01T00:00:01.000Z", slice_start_mjd=60310.0, slice_end_mjd=60310.00001,
        block_indices=[0], phase_extrapolated=False, time_end_approximate=False, raw_bytes=raw,
    )


class TestPurifyPayload(unittest.TestCase):
    def test_psrfits_shape_dc_diff_mad_and_bytes(self):
        rng = np.random.default_rng(42)
        x = rng.integers(-20, 20, size=(2, 3, 64)).astype(np.int16)
        x[1, 2, 10] = 30000
        res = purify_payload(x.ravel(), adapter_name="psrfits", pols=2, channels=3,
                             phase_bins=64, mad_k=4.0, input_sample_dtype="int16")
        st = res["stats"]
        self.assertEqual(st["raw_payload_samples"], 2 * 3 * 64)
        self.assertEqual(st["after_dc_difference_samples"], 2 * 3 * 63)
        self.assertGreaterEqual(st["outliers_removed"], 1)
        self.assertEqual(st["kept_samples"], st["after_dc_difference_samples"] - st["outliers_removed"])
        self.assertEqual(st["output_bytes"], res["usable_entropy_bytes"])
        self.assertEqual(st["output_bytes"], 2 * st["kept_samples"])
        self.assertEqual(len(res["raw_bytes"]), st["output_bytes"])
        self.assertFalse(st["header_bytes_included"])
        self.assertEqual(st["series_count"], 6)
        self.assertTrue(any(s.get("layout") == "(subint, pol, channel, phase_bin)" for s in st["shape_notes"]))
        self.assertEqual(st["quantization"]["dtype"], "<i2")
        # little-endian int16 round-trip length only (content not reported)
        self.assertEqual(len(np.frombuffer(res["raw_bytes"], dtype="<i2")), st["kept_samples"])

    def test_fil_and_sigmf_fixture_payloads_compatible(self):
        rng = np.random.default_rng(7)
        # .fil fixture layout: 50 time frames x (1 if x 4 channels) scalar int16
        fil_data = rng.integers(-50, 50, size=(50, 4)).astype(np.int16).ravel()
        r_fil = purify_payload(fil_data, adapter_name="fil", pols=1, channels=4,
                               phase_bins=0, input_sample_dtype="int16")
        self.assertEqual(r_fil["stats"]["after_dc_difference_samples"], 4 * 49)
        self.assertEqual(r_fil["stats"]["raw_payload_samples"], 200)
        self.assertEqual(r_fil["stats"]["adapter"], "fil")
        # SigMF complex float32 fixture -> interleaved I/Q treated as two series, robust-scaled
        sig = (rng.normal(0, 1, size=(40, 2)) * 100.0).astype(np.float32).ravel()
        r_sig = purify_payload(sig, adapter_name="sigmf", pols=2, channels=1,
                               phase_bins=0, input_sample_dtype="float32")
        self.assertEqual(r_sig["stats"]["after_dc_difference_samples"], 2 * 39)
        self.assertEqual(r_sig["stats"]["quantization"]["mode"], "robust_mad_scaled_float_to_int16")
        self.assertGreater(r_sig["usable_entropy_bytes"], 0)


class TestMergeEntropy(unittest.TestCase):
    def test_sequential_and_interleave_provenance(self):
        a = bytes(range(64))
        b = bytes(range(64, 128))
        seq = merge_entropy([_se("S1", a), _se("S2", b)], mode="sequential", min_merged_bytes=128)
        self.assertEqual(seq.fused_bytes, a + b)
        self.assertTrue(seq.summary["all_sources_used"])
        self.assertEqual([u["bytes_used_in_fused_stream"] for u in seq.source_usage], [64, 64])
        for m in seq.mapping:
            for k in ("fused_byte_start", "fused_byte_end", "source_id", "source_file_sha256",
                      "slice_start_utc", "slice_end_utc", "source_block_indices"):
                self.assertIn(k, m)
        a2 = bytes(range(128))
        b2 = bytes(range(128, 256))
        inter = merge_entropy([_se("S1", a2), _se("S2", b2)], mode="interleave", min_merged_bytes=256)
        expect = a2[:64] + b2[:64] + a2[64:128] + b2[64:128]
        self.assertEqual(inter.fused_bytes, expect)
        self.assertTrue(inter.summary["all_sources_used"])
        self.assertEqual(len(inter.mapping), 4)

    def test_hash_mix_is_deterministic_domain_separated_and_traceable(self):
        a = bytes((i * 3) % 256 for i in range(128))
        b = bytes((i * 7 + 1) % 256 for i in range(128))
        m1 = merge_entropy([_se("S1", a), _se("S2", b)], mode="hash_mix", min_merged_bytes=64)
        m2 = merge_entropy([_se("S1", a), _se("S2", b)], mode="hash_mix", min_merged_bytes=64)
        self.assertEqual(m1.fused_bytes, m2.fused_bytes)
        self.assertEqual(len(m1.fused_bytes), 64)
        self.assertEqual(len(m1.mapping), 2)
        # verify exact first hash-mix block against domain-separated formula
        h = hashlib.sha256()
        h.update(MERGE_HASH_MIX_DOMAIN)
        h.update(struct.pack(">Q", 0))
        for se in (_se("S1", a), _se("S2", b)):
            sid = se.source_id.encode()
            h.update(struct.pack(">H", len(sid)))
            h.update(sid)
            h.update(bytes.fromhex(se.source_file_sha256))
            h.update(struct.pack(">Q", 0))
            h.update(se.raw_bytes[:64])
        self.assertEqual(m1.fused_bytes[:32], h.digest())
        self.assertEqual(m1.mapping[0]["domain_label"], MERGE_HASH_MIX_DOMAIN.decode())
        self.assertEqual(len(m1.mapping[0]["contributors"]), 2)
        self.assertEqual([u["bytes_used_in_fused_stream"] for u in m1.source_usage], [128, 128])
        self.assertTrue(all(u["used"] for u in m1.source_usage))

    def test_insufficient_source_raises_without_substitution(self):
        with self.assertRaises(FusionError):
            merge_entropy([_se("S1", b"\x01" * 64), _se("S2", b"\x02" * 64)],
                          mode="hash_mix", min_merged_bytes=64)
        with self.assertRaises(FusionError):
            merge_entropy([_se("S1", b"\x01" * 32), _se("S2", b"\x02" * 32)],
                          mode="sequential", min_merged_bytes=128)


class TestWhitenV2(unittest.TestCase):
    def test_domain_separated_formula_and_salt_handling(self):
        raw = bytes(range(256)) * 2
        salt = b"\x11" * 32
        domain = b"test-domain"
        out, info = sha256_counter_whiten_v2(raw, 64, salt=salt, domain_sep=domain)
        exp0 = hashlib.sha256(domain + raw[:64] + salt + struct.pack(">Q", 0)).digest()
        exp1 = hashlib.sha256(domain + raw[64:128] + salt + struct.pack(">Q", 1)).digest()
        self.assertEqual(out, exp0 + exp1)
        self.assertEqual(info["domain_sep_ascii"], "test-domain")
        self.assertFalse(info["salt_persisted"])
        self.assertEqual(info["raw_bytes_consumed"], 128)
        self.assertNotIn(salt.hex(), json.dumps(info))
        out2, _ = sha256_counter_whiten_v2(raw, 64, salt=b"\x22" * 32, domain_sep=domain)
        self.assertNotEqual(out, out2)
        with self.assertRaises(ValueError):
            sha256_counter_whiten_v2(b"\x00" * 63, 32, salt=salt)

    def test_csprng_expand_length_determinism_and_no_key_leak(self):
        raw = bytes(range(256)) * 4
        salt = b"\x33" * 32
        out, info = csprng_expand_whiten(raw, 5000, salt=salt, domain_sep=b"expand-test")
        self.assertEqual(len(out), 5000)
        out2, _ = csprng_expand_whiten(raw, 5000, salt=salt, domain_sep=b"expand-test")
        self.assertEqual(out, out2)
        out3, _ = csprng_expand_whiten(raw, 5000, salt=b"\x44" * 32, domain_sep=b"expand-test")
        self.assertNotEqual(out, out3)
        self.assertEqual(info["physical_entropy_bytes"], len(raw))
        self.assertFalse(info["salt_persisted"])
        self.assertFalse(info["one_raw_byte_per_output_byte"])
        self.assertFalse(info["seed_or_prk_exposed"])
        self.assertNotIn(salt.hex(), json.dumps(info))


class TestMappingStage2(unittest.TestCase):
    def test_leading_zero_control(self):
        r = generate_decimal_digits(bytes([0, 1, 2, 3]), 3, preserve_leading_zeros=True)
        np.testing.assert_array_equal(r["values"], np.array([0, 1, 2]))
        r2 = generate_decimal_digits(bytes([0, 1, 2, 3]), 3, preserve_leading_zeros=False)
        np.testing.assert_array_equal(r2["values"], np.array([1, 2, 3]))
        self.assertEqual(r2["leading_zero_rejections"], 1)
        self.assertFalse(r2["preserve_leading_zeros"])

    def test_take_from_index_is_1_based_over_accepted_symbols(self):
        # two rejected bytes first, then accepted digits 0,1,2,3,4,5
        stream = bytes([250, 251, 0, 1, 2, 3, 4, 5])
        r = generate_decimal_digits(stream, None, take_from_index=3, take_count=2)
        np.testing.assert_array_equal(r["values"], np.array([2, 3]))
        self.assertEqual(r["prefix_accepted_discarded"], 2)
        self.assertEqual(r["stream_accepted_consumed"], 4)
        self.assertEqual(r["bytes_consumed"], 6)
        self.assertEqual(r["bytes_discarded"], 2)
        self.assertEqual(r["take_index_base"], "1-based over accepted output symbols of the whitened stream")

    def test_range_1_100_and_range_larger_than_256(self):
        r = generate_range(bytes([0, 199, 200, 255, 99]), 3, 1, 100)
        np.testing.assert_array_equal(r["values"], np.array([1, 100, 100]))
        self.assertEqual(r["bytes_discarded"], 2)
        self.assertEqual(r["bytes_per_draw"], 1)
        # [1000, 1500]: alphabet 501 -> 2 bytes, limit=65130
        draws = [0, 500, 65130, 1]  # 65130 rejected
        stream = b"".join(struct.pack(">H", x) for x in draws)
        r2 = generate_range(stream, 3, 1000, 1500)
        np.testing.assert_array_equal(r2["values"], np.array([1000, 1500, 1001]))
        self.assertEqual(r2["bytes_per_draw"], 2)
        self.assertEqual(r2["draws_rejected"], 1)
        self.assertEqual(r2["bytes_consumed"], 8)

    def test_dice_and_formatting(self):
        r = generate_dice(bytes([252, 0, 1, 2, 3, 4, 5]), 6)
        np.testing.assert_array_equal(r["values"], np.array([1, 2, 3, 4, 5, 6]))
        self.assertEqual(format_values([0, 1, 2], "decimal", "continuous"), "012\n")
        self.assertEqual(format_values([1, 2], "dice", "space"), "1 2\n")
        self.assertEqual(format_values([1, 2], "decimal", "lines"), "1\n2\n")


class TestPipeline(unittest.TestCase):
    def _gen(self, tmp, name, **kw):
        out = os.path.join(tmp, name + ".txt")
        rep = os.path.join(tmp, name + ".json")
        r = generate_entropy([str(LEGACY_RAW_RF)], out_path=out, report_path=rep, **kw)
        self.assertTrue(os.path.exists(out) and os.path.exists(rep))
        with open(rep, encoding="utf-8") as f:
            disk = json.load(f)
        self.assertEqual(disk["output"]["sha256"], r["output"]["sha256"])
        self.assertTrue(disk["protected_artifacts"]["all_unchanged"])
        return r, disk

    def test_single_source_direct_extract_dynamic_refill_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, disk = self._gen(tmp, "single", output_digits=200, out_format="decimal",
                                expand_mode="direct_extract")
            self.assertEqual(r["expand_mode"], "direct_extract")
            self.assertEqual(r["output"]["count"], 200)
            with open(r["_written_files"]["output"], encoding="utf-8") as f:
                text = f.read().strip()
            self.assertEqual(len(text), 200)
            self.assertTrue(text.isdigit())
            self.assertTrue(r["dynamic_refill"]["per_source"][0]["dynamic_refill_triggered"])
            self.assertGreater(len(r["fusion"]["mapping"]), 0)
            m = r["fusion"]["mapping"][0]
            self.assertIn("source_file_sha256", m)
            self.assertIn("slice_start_utc", m)
            # security: no private salt value / raw payload in report
            report_text = json.dumps(disk)
            self.assertNotIn("salt_hex", report_text)
            self.assertNotIn("private_salt_value", report_text)
            self.assertTrue(disk["semantics_notes"]["private_salt_absent"])
            self.assertFalse(disk["whitening"]["info"]["salt_persisted"])
            self.assertEqual(disk["whitening"]["info"]["domain_sep_ascii"],
                             STAGE2_WHITEN_DOMAIN.decode())

    def test_csprng_expand_marked_and_seed_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, _ = self._gen(tmp, "cs", output_digits=100, out_format="dice",
                             expand_mode="csprng_expand")
            self.assertEqual(r["expand_mode"], "csprng_expand")
            self.assertEqual(r["whitening"]["expand_mode"], "csprng_expand")
            self.assertFalse(r["whitening"]["info"]["one_raw_byte_per_output_byte"])
            self.assertGreater(r["whitening"]["info"]["physical_entropy_bytes"], 0)
            self.assertIn("NOT one-for-one", r["whitening"]["expand_mode_note"])
            self.assertEqual(r["output"]["count"], 100)
            self.assertTrue(all(1 <= v <= 6 for v in r["output"]["preview_first_32"]))

    def test_take_index_and_leading_zero_and_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, _ = self._gen(tmp, "take", take_from_index=520, take_count=8,
                             out_format="decimal", expand_mode="direct_extract")
            self.assertEqual(r["output"]["count"], 8)
            self.assertEqual(len(r["output"]["extracted_values"]), 8)
            self.assertEqual(r["rejection_sampling"]["total_accepted_symbols_needed_from_start"], 527)
            with open(r["_written_files"]["output"], encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "".join(str(v) for v in r["output"]["extracted_values"]))
            r2, _ = self._gen(tmp, "lz", output_digits=500, out_format="decimal",
                              preserve_leading_zeros=False, expand_mode="direct_extract")
            with open(r2["_written_files"]["output"], encoding="utf-8") as f:
                lz_text = f.read().strip()
            self.assertEqual(len(lz_text), 500)
            self.assertNotEqual(lz_text[0], "0")
            self.assertFalse(r2["output"]["preserve_leading_zeros"])
            r3, _ = self._gen(tmp, "range", output_digits=200, out_format="range",
                              range_min=1, range_max=100, expand_mode="direct_extract")
            with open(r3["_written_files"]["output"], encoding="utf-8") as f:
                vals = [int(x) for x in f.read().split()]
            self.assertEqual(len(vals), 200)
            self.assertTrue(all(1 <= v <= 100 for v in vals))
            self.assertEqual(r3["fusion"]["budget_whitening_requirements"]["alphabet_size"], 100)

    def test_multisource_sequential_and_hash_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            seq = generate_entropy([str(LEGACY_RAW_RF), str(EXTRA_RF)],
                                   out_path=os.path.join(tmp, "seq.txt"),
                                   report_path=os.path.join(tmp, "seq.json"),
                                   merge_mode="sequential", output_digits=300, out_format="decimal")
            self.assertTrue(seq["fusion"]["summary"]["all_sources_used"])
            used = [u["bytes_used_in_fused_stream"] for u in seq["fusion"]["source_usage"]]
            self.assertTrue(all(x > 0 for x in used))
            self.assertEqual(sum(used), seq["fusion"]["summary"]["fused_bytes_length"])
            seq_shas = {m["source_file_sha256"] for m in seq["fusion"]["mapping"]}
            self.assertEqual(seq_shas, {s["sha256"] for s in seq["input_sources"]})
            hm = generate_entropy([str(LEGACY_RAW_RF), str(EXTRA_RF)],
                                  out_path=os.path.join(tmp, "hm.txt"),
                                  report_path=os.path.join(tmp, "hm.json"),
                                  merge_mode="hash_mix", output_digits=300, out_format="decimal")
            self.assertTrue(hm["fusion"]["summary"]["all_sources_used"])
            self.assertEqual(hm["fusion"]["summary"]["hash_mix_domain_label"],
                             MERGE_HASH_MIX_DOMAIN.decode())
            self.assertTrue(all(len(m["contributors"]) == 2 for m in hm["fusion"]["mapping"]))
            hm_shas = {c["source_file_sha256"] for m in hm["fusion"]["mapping"] for c in m["contributors"]}
            self.assertEqual(hm_shas, {s["sha256"] for s in hm["input_sources"]})
            self.assertNotEqual(seq["output"]["sha256"], hm["output"]["sha256"])

    def test_explicit_window_insufficient_raises_and_out_of_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(GenerateError) as cm:
                generate_entropy([str(LEGACY_RAW_RF)],
                                 out_path=os.path.join(tmp, "bad.txt"),
                                 report_path=os.path.join(tmp, "bad.json"),
                                 data_length=8, data_length_unit="samples",
                                 take_from_index=1, take_count=200, out_format="decimal")
            self.assertIn("insufficient", str(cm.exception).lower())
            self.assertIn("maximum output symbols", str(cm.exception))
            with self.assertRaises(GenerateError) as cm2:
                generate_entropy([str(LEGACY_RAW_RF)],
                                 out_path=os.path.join(tmp, "bad2.txt"),
                                 report_path=os.path.join(tmp, "bad2.json"),
                                 start_time="2035-01-01T00:00:00Z", duration_seconds=5,
                                 take_from_index=1, take_count=10, out_format="decimal")
            self.assertIn("outside", str(cm2.exception).lower())

    def test_source_dir_resolution_ignores_provenance_json(self):
        downloads = DOWNLOADS_DIR
        paths = _resolve_source_paths(None, str(downloads))
        self.assertTrue(any(p.endswith("paf_241013_233305_B01.rf") for p in paths))
        self.assertFalse(any(p.endswith(".json") for p in paths))


if __name__ == "__main__":
    unittest.main()
