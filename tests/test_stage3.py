"""Stage-3 tests: decimal validation, control comparison, anniversary/anchor mode, final summary."""
import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
from scipy.stats import chi2 as scipy_chi2

from lightyear_moment import anchor as anchor_mod
from lightyear_moment.anchor import (
    AnchorError, BUILTIN_PULSARS, equatorial_to_horizontal, gmst_deg_from_mjd,
    load_catalog, lst_deg_from_mjd, parse_anchor_time, parse_dec_to_deg,
    parse_ra_to_deg, rank_candidates, run_anniversary,
)
from lightyear_moment.cli import main as cli_main
from lightyear_moment.config import OUTPUTS_DIR, PACKAGE_DIR, PROJECT_ROOT, REPORTS_DIR
from lightyear_moment.final_summary import build_final_summary
from lightyear_moment.sources.base import sha256_file
from lightyear_moment.validators import decimal_validator as dv
from lightyear_moment.validators.decimal_validator import (
    DecimalValidationError, compare_two_samples, generate_urandom_decimal_control,
    load_decimal_digits, run_decimal_validation, validate_decimal_digits,
)

PRIMARY_RF = PROJECT_ROOT / "data_raw" / "paf_241017_160822_B02.rf"


class TestDecimalValidatorUnits(unittest.TestCase):
    def test_load_digits_continuous_and_space_and_reject_bad(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "d1.txt")
            p2 = os.path.join(td, "d2.txt")
            p3 = os.path.join(td, "d3.txt")
            Path(p1).write_text("0123456789\n", encoding="utf-8")
            Path(p2).write_text("0 1 2 3\n4 5 6 7 8 9\n", encoding="utf-8")
            Path(p3).write_text("012a", encoding="utf-8")
            np.testing.assert_array_equal(load_decimal_digits(p1), np.arange(10, dtype=np.int8))
            np.testing.assert_array_equal(load_decimal_digits(p2), np.arange(10, dtype=np.int8))
            with self.assertRaises(DecimalValidationError):
                load_decimal_digits(p3)
            with self.assertRaises(DecimalValidationError):
                load_decimal_digits(os.path.join(td, "missing.txt"))

    def test_full_validation_structure_and_critical_values(self):
        rng = np.random.default_rng(12345)
        digits = rng.integers(0, 10, size=10_000).astype(np.int64)
        res = validate_decimal_digits(digits, n_segments=10, max_lag=10)
        self.assertEqual(res["n"], 10_000)
        # chi-square critical values computed from scipy, not hardcoded
        self.assertAlmostEqual(res["frequencies"]["chi_square"]["critical_value_alpha_0.05"],
                               float(scipy_chi2.ppf(0.95, 9)), places=10)
        self.assertEqual(res["frequencies"]["chi_square"]["df"], 9)
        self.assertEqual(res["bigram"]["overall"]["df"], 99)
        self.assertAlmostEqual(res["bigram"]["overall"]["critical_value_alpha_0.05"],
                               float(scipy_chi2.ppf(0.95, 99)), places=10)
        self.assertEqual(len(res["bigram"]["per_row"]), 10)
        for row in res["bigram"]["per_row"]:
            self.assertEqual(row["df"], 9)
        # 3-gram skipped under 500k with explicit Chinese note
        self.assertFalse(res["trigram"]["run"])
        self.assertIn("样本量不足，仅保留 2-gram", res["trigram"]["reason"])
        # segment Bonferroni alpha=0.005, critical computed by scipy for df=9
        bonf = res["segment_stability"]["bonferroni"]
        self.assertAlmostEqual(bonf["alpha_bonferroni"], 0.005, places=12)
        self.assertAlmostEqual(bonf["critical_value"], float(scipy_chi2.ppf(0.995, 9)), places=10)
        self.assertEqual(len(res["segment_stability"]["segments"]), 10)
        self.assertIn("mean_range", res["segment_stability"])
        self.assertIn("variance_range", res["segment_stability"])
        self.assertIn("p_value", res["segment_stability"]["mean_trend"])
        # gap test has bins summing to ~1 theoretical and worst p reporting
        bins = res["gap_test"]["bin_edges_inclusive"]
        self.assertAlmostEqual(sum(dv._geom_bin_prob(lo, hi) for lo, hi in bins), 1.0, places=10)
        self.assertEqual(res["gap_test"]["theoretical"]["mean"], 9.0)
        self.assertEqual(res["gap_test"]["theoretical"]["variance"], 90.0)
        self.assertIn("worst_p_value", res["gap_test"])
        self.assertIn("pass_at_0.05", res["gap_test"])
        # autocorrelation lag 1..10 + Ljung-Box df=10
        self.assertEqual(len(res["autocorrelation"]["lags"]), 10)
        self.assertEqual([x["lag"] for x in res["autocorrelation"]["lags"]], list(range(1, 11)))
        self.assertEqual(res["autocorrelation"]["ljung_box"]["df"], 10)
        self.assertIn("p_value", res["autocorrelation"]["ljung_box"])
        # runs test binary >=5 vs <5
        self.assertEqual(res["runs_test"]["binarization"], ">=5 -> 1, <5 -> 0")
        self.assertEqual(res["runs_test"]["n_ge5"] + res["runs_test"]["n_lt5"], 10_000)
        self.assertIn("p_value", res["runs_test"])

    def test_chi_square_zero_for_perfectly_uniform_and_trigram_run_at_500k(self):
        digits = np.tile(np.arange(10, dtype=np.int64), 1000)  # 10,000 digits uniform frequencies
        freq = dv._frequencies(digits)
        self.assertAlmostEqual(freq["chi_square"]["statistic"], 0.0, places=12)
        self.assertAlmostEqual(freq["chi_square"]["p_value"], 1.0, places=12)
        # 3-gram path explicitly executes at n >= 500,000
        tri_digits = np.tile(np.arange(10, dtype=np.int64), 50_000)  # 500,000 digits
        tri = dv._trigram(tri_digits, min_samples=500_000)
        self.assertTrue(tri["run"])
        self.assertEqual(tri["df"], 999)
        self.assertEqual(tri["cells"], 1000)
        self.assertIn("p_value", tri)
        # below threshold stays skipped
        tri_small = dv._trigram(np.arange(10, dtype=np.int64), min_samples=500_000)
        self.assertFalse(tri_small["run"])

    def test_control_generation_independent_and_rejection_sampling(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "control.txt")
            meta = generate_urandom_decimal_control(2000, p)
            digits = load_decimal_digits(p)
            self.assertEqual(digits.size, 2000)
            self.assertTrue(all(0 <= int(d) <= 9 for d in digits))
            self.assertFalse(meta["salt_used"])
            self.assertIn("os.urandom", meta["entropy_source"])
            self.assertGreaterEqual(meta["bytes_consumed"], 2000)
            self.assertEqual(meta["bytes_accepted"] + meta["bytes_discarded"], meta["bytes_consumed"])
            self.assertEqual(meta["sha256"], sha256_file(p))
            # fresh generation should differ (overwhelmingly) from another run
            p2 = os.path.join(td, "control2.txt")
            generate_urandom_decimal_control(2000, p2)
            self.assertNotEqual(Path(p).read_text(), Path(p2).read_text())

    def test_two_sample_comparison_structure(self):
        rng = np.random.default_rng(7)
        a = rng.integers(0, 10, size=5000)
        b = rng.integers(0, 10, size=5000)
        res = compare_two_samples(a, b)
        self.assertEqual(res["contingency_2x10"]["df"], 9)
        self.assertEqual(len(res["contingency_2x10"]["table_2x10"]), 2)
        self.assertEqual(len(res["contingency_2x10"]["table_2x10"][0]), 10)
        self.assertIn("p_value", res["ks_two_sample"])
        self.assertIn("statistic", res["ks_two_sample"])
        self.assertEqual(res["bigram_transition_between"]["table_shape"], [2, 10, 10])
        self.assertEqual(res["bigram_transition_between"]["df"], 99)
        self.assertIn("indistinguishable_at_alpha_0.05", res)
        self.assertIn("conclusion", res)

    def test_run_validation_writes_json_and_csv_hashes(self):
        rng = np.random.default_rng(99)
        with tempfile.TemporaryDirectory() as td:
            pulsar_path = os.path.join(td, "pulsar.txt")
            control_path = os.path.join(td, "control.txt")
            report_path = os.path.join(td, "validation.json")
            csv_dir = os.path.join(td, "reports")
            digits = rng.integers(0, 10, size=3000)
            Path(pulsar_path).write_text("".join(str(int(d)) for d in digits) + "\n", encoding="utf-8")
            rep = run_decimal_validation(
                pulsar_path, control_path=control_path, report_path=report_path,
                csv_dir=csv_dir, n_segments=10, max_lag=10)
            self.assertTrue(os.path.exists(report_path))
            data = json.loads(Path(report_path).read_text(encoding="utf-8"))
            self.assertEqual(data["stage"], "stage3_decimal_validation")
            self.assertIn("key_results", data)
            self.assertIn("two_sample_comparison", data)
            self.assertFalse(data["pulsar_validation"]["trigram"]["run"])
            for key in ("csv_2gram", "csv_segments", "csv_gaps"):
                p = data["output_files"][key]["path"]
                self.assertTrue(os.path.exists(p))
                self.assertEqual(data["output_files"][key]["sha256"], sha256_file(p))
            self.assertEqual(data["inputs"]["control"]["sha256"], sha256_file(control_path))
            self.assertEqual(data["protected_artifacts"]["all_unchanged"], True)
            self.assertNotIn("salt_value", json.dumps(data))
            # mismatched control length must be rejected rather than silently reused
            Path(control_path).write_text("0" * 10 + "\n", encoding="utf-8")
            with self.assertRaises(DecimalValidationError):
                run_decimal_validation(pulsar_path, control_path=control_path,
                                       report_path=report_path, csv_dir=csv_dir)


class TestAnchorAstronomyAndCatalog(unittest.TestCase):
    def test_coordinate_parsing_and_sidereal_time(self):
        ra = parse_ra_to_deg("04:37:15.883")
        dec = parse_dec_to_deg("-47:15:09.03")
        self.assertAlmostEqual(ra, 69.31617917, places=6)
        self.assertAlmostEqual(dec, -47.25250833, places=6)
        self.assertAlmostEqual(parse_dec_to_deg("+10:01:52.765"), 10.03132361, places=6)
        # MJD and ISO parse to the same instant
        _, mjd_iso, iso = parse_anchor_time("2024-10-17T16:08:40Z")
        _, mjd_num, _ = parse_anchor_time(mjd_iso)
        self.assertAlmostEqual(mjd_iso, mjd_num, places=9)
        self.assertAlmostEqual(mjd_iso, 60600.672685185, places=8)
        # GMST advances ~1.0027 sidereal degrees per solar degree of UT; simple sanity
        g1 = gmst_deg_from_mjd(60000.0)
        g2 = gmst_deg_from_mjd(60000.0 + 1.0 / 24.0)
        self.assertAlmostEqual((g2 - g1) % 360.0, 15.0410686, places=3)
        lst = lst_deg_from_mjd(mjd_iso, 148.263)
        self.assertAlmostEqual(lst, (gmst_deg_from_mjd(mjd_iso) + 148.263) % 360.0, places=9)
        # object at meridian (H=0) reaches max altitude 90 - |lat-dec|
        h = equatorial_to_horizontal(lst_deg_from_mjd(mjd_iso, 148.263), -32.998,
                                     lst, dec)
        self.assertAlmostEqual(h["altitude_deg"], 90.0 - abs(-32.998 - dec), places=6)
        self.assertAlmostEqual(h["hour_angle_deg"], 0.0, places=4)

    def test_catalog_fallback_and_sky_ranking_selects_j0437_at_anchor(self):
        entries, info = load_catalog()
        self.assertIn(info["mode"], ("offline_builtin_known_real_pulsars", "psrqpy_atnf_query"))
        names = {e["name"] for e in entries}
        self.assertIn("J0437-4715", names)
        self.assertIn("J1022+1001", names)
        if info["mode"] == "offline_builtin_known_real_pulsars":
            self.assertEqual(len(entries), 137)
            self.assertIn("psrqpy", info["fallback_reason"].lower())
            local = [e for e in entries if e.get("observation_available")]
            catalog_only = [e for e in entries if e.get("catalog_only")]
            self.assertEqual({e["name"] for e in local}, {"J0437-4715", "J1022+1001"})
            self.assertEqual(len(catalog_only), 135)
            self.assertTrue(all(e["source_paths"] == [] for e in catalog_only))
            online_catalog = [e for e in catalog_only if e.get("online_sources")]
            self.assertEqual(len(online_catalog), 135)
            historical = {"J0835-4510", "J0534+2200", "J1921+2153", "J1713+0747",
                          "J2145-0750", "J0737-3039A", "J1909-3744", "J2124-3358"}
            extra_online = [e for e in catalog_only if e["name"] not in historical]
            self.assertEqual(len(extra_online), 127)
            self.assertEqual(sum(1 for e in extra_online if e.get("nanshan_object")), 72)
            self.assertEqual(sum(1 for e in extra_online if e.get("ctpa_profile")), 54)
            self.assertEqual(sum(1 for e in extra_online if e.get("fast_dataset_id")), 1)
            self.assertTrue(all(e["catalog_only"] for e in extra_online))
            self.assertTrue(all(e["coordinate_source"] for e in extra_online))
        _, mjd, _ = parse_anchor_time("2024-10-17T16:08:40Z")
        ranked, sky = rank_candidates(entries, mjd, -32.998, 148.263)
        self.assertEqual(ranked[0]["name"], "J0437-4715")
        self.assertGreater(ranked[0]["altitude_deg"], ranked[1]["altitude_deg"])
        self.assertGreater(ranked[0]["altitude_deg"], 0)
        self.assertAlmostEqual(sky["observer_lat_deg"], -32.998)
        # ranking sorted descending altitude
        alts = [r["altitude_deg"] for r in ranked]
        self.assertEqual(alts, sorted(alts, reverse=True))

    def test_expanded_catalog_entries_have_published_sources(self):
        entries, info = load_catalog()
        by_name = {e["name"]: e for e in entries}
        for name in ("J0835-4510", "J0534+2200", "J1921+2153", "J1713+0747",
                     "J2145-0750", "J0737-3039A", "J1909-3744", "J2124-3358"):
            self.assertIn(name, by_name)
            e = by_name[name]
            self.assertIn("ATNF Pulsar Catalogue v2.9.0", e["coordinate_source"])
            self.assertFalse(e.get("observation_available"))
            self.assertTrue(e.get("catalog_only"))
            self.assertEqual(e["source_paths"], [])
            self.assertIsNotNone(e["spin_period_ms"])
            self.assertGreater(e["spin_period_ms"], 0)
        if info["mode"] == "offline_builtin_known_real_pulsars":
            self.assertIn("catalog-only sky-ranking references", info["provenance_note"])
            info_entries = {e["name"]: e for e in info["entries"]}
            self.assertTrue(info_entries["J0534+2200"]["catalog_only"])
            self.assertFalse(info_entries["J0437-4715"]["catalog_only"])
            self.assertTrue(info_entries["J0437-4715"]["observation_available"])

    def test_local_user_catalog_json_supported(self):
        with tempfile.TemporaryDirectory() as td:
            cat = os.path.join(td, "cat.json")
            Path(cat).write_text(json.dumps({
                "pulsars": [{
                    "name": "J0437-4715",
                    "ra_j2000": "04:37:15.883",
                    "dec_j2000": "-47:15:09.03",
                    "source_file": str(PRIMARY_RF),
                    "coordinate_source": "test local catalog referring to published coordinates",
                }]
            }), encoding="utf-8")
            entries, info = load_catalog(cat)
            self.assertEqual(info["mode"], "local_user_catalog")
            self.assertEqual(info["sha256"], sha256_file(cat))
            self.assertEqual(entries[0]["name"], "J0437-4715")
            self.assertEqual(entries[0]["source_paths"], [str(PRIMARY_RF.resolve())])


class TestAnniversaryMode(unittest.TestCase):
    ANCHOR_INSIDE = "2024-10-17T16:08:40Z"
    ANCHOR_OUTSIDE = "2026-12-23T12:00:00Z"
    LAT_PARKES = -32.998
    LON_PARKES = 148.263
    LAT_GZ = 23.1291
    LON_GZ = 113.2644

    def test_observed_window_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "anniv.txt")
            rep_path = os.path.join(td, "anniv.json")
            rep = run_anniversary(
                self.ANCHOR_INSIDE, self.LAT_PARKES, self.LON_PARKES,
                start_index=520, take_count=8, digit_mode="decimal",
                allow_phase_extrapolation=False, out_path=out, report_path=rep_path,
            )
            self.assertEqual(rep["anchor_mode"], "observed_window")
            self.assertTrue(rep["observed_waveform_at_anchor"])
            self.assertFalse(rep["phase_extrapolated"])
            self.assertIsNone(rep["phase_extrapolation"])
            self.assertEqual(rep["selected_pulsar"]["name"], "J0437-4715")
            self.assertTrue(rep["selected_pulsar"]["highest_altitude_selected"])
            self.assertTrue(rep["availability_check"]["anchor_inside_real_coverage"])
            self.assertTrue(rep["actual_sliced_window"]["anchor_time_inside_actual_sliced_window"])
            self.assertEqual(rep["source_file_sha256"], sha256_file(str(PRIMARY_RF)))
            digits = rep["generation"]["digits"]
            self.assertEqual(len(digits), 8)
            self.assertTrue(digits.isdigit())
            self.assertEqual(rep["index_request"]["start_index"], 520)
            self.assertEqual(rep["index_request"]["take_count"], 8)
            self.assertIn("1-based", rep["index_request"]["index_base"])
            self.assertEqual(rep["generation"]["output_sha256"], sha256_file(out))
            self.assertTrue(os.path.exists(rep_path))
            saved = json.loads(Path(rep_path).read_text(encoding="utf-8"))
            self.assertEqual(saved["generation"]["digits"], digits)
            self.assertFalse(saved["private_salt_present"])
            self.assertFalse(saved["generation"]["whitening"]["salt_value_present"])
            self.assertNotIn("salt_hex", json.dumps(saved))
            self.assertEqual(saved["protected_artifacts"]["all_unchanged"], True)

    def test_outside_window_default_strict_error_and_no_fabrication(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "should_not_exist.txt")
            rep_path = os.path.join(td, "should_not_exist.json")
            with self.assertRaises(AnchorError) as cm:
                run_anniversary(
                    self.ANCHOR_OUTSIDE, self.LAT_GZ, self.LON_GZ,
                    start_index=520, take_count=8, digit_mode="decimal",
                    allow_phase_extrapolation=False, out_path=out, report_path=rep_path,
                )
            msg = str(cm.exception)
            self.assertIn("OUTSIDE", msg)
            self.assertIn("Available real observation windows", msg)
            self.assertIn("Refusing to fabricate", msg)
            self.assertIn("2024-10-17T16:08:22.010Z", msg)
            self.assertFalse(os.path.exists(out))
            self.assertFalse(os.path.exists(rep_path))

            # Also exercise CLI exit code 2 and stderr message
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                rc = cli_main([
                    "anniversary", "--anchor-time", self.ANCHOR_OUTSIDE,
                    "--anchor-lat", str(self.LAT_GZ), "--anchor-lon", str(self.LON_GZ),
                    "--start-index", "520", "--take-count", "8", "--digit-mode", "decimal",
                    "--allow-phase-extrapolation", "false",
                    "--out", out, "--report", rep_path,
                ])
            self.assertEqual(rc, 2)
            self.assertIn("OUTSIDE", buf_err.getvalue())
            self.assertEqual(buf_out.getvalue().strip(), "")
            self.assertFalse(os.path.exists(out))
            self.assertFalse(os.path.exists(rep_path))

    def test_phase_extrapolated_opt_in_is_forced_and_disclaimed(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "phase.txt")
            rep_path = os.path.join(td, "phase.json")
            rep = run_anniversary(
                self.ANCHOR_OUTSIDE, self.LAT_GZ, self.LON_GZ,
                start_index=520, take_count=8, digit_mode="decimal",
                allow_phase_extrapolation=True, out_path=out, report_path=rep_path,
            )
            self.assertEqual(rep["anchor_mode"], "phase_extrapolated")
            self.assertTrue(rep["phase_extrapolated"])
            self.assertFalse(rep["observed_waveform_at_anchor"])
            self.assertFalse(rep["availability_check"]["anchor_inside_real_coverage"])
            self.assertIn("非该时刻实时原始观测信号", rep["phase_extrapolation"]["strict_disclaimer_cn"])
            self.assertIn("NOT", rep["phase_extrapolation"]["strict_disclaimer_en"])
            self.assertFalse(rep["phase_extrapolation"]["par_file_present_locally"])
            self.assertIsNotNone(rep["phase_extrapolation"]["approx_abs_spin_cycles_offset"])
            # digits still come from a real historical observation block
            self.assertEqual(rep["selected_pulsar"]["name"], "J0437-4715")
            self.assertTrue(rep["selected_pulsar"]["local_real_observation_available"])
            # At this anchor a catalog-only star (Crab) is higher than J0437;
            # it must be skipped and disclosed, never used as entropy source.
            skipped = {x["name"] for x in rep["selected_pulsar"]["catalog_only_entries_skipped_above"]}
            self.assertIn("J0534+2200", skipped)
            self.assertEqual(rep["source_file_sha256"], sha256_file(str(PRIMARY_RF)))
            self.assertEqual(len(rep["generation"]["digits"]), 8)
            self.assertFalse(rep["generation"]["whitening"]["salt_value_present"])
            self.assertFalse(rep["private_salt_present"])

    def test_cli_catalog_lists_entries_and_local_availability(self):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = cli_main(["catalog", "--json"])
        self.assertEqual(rc, 0, buf_err.getvalue())
        payload = json.loads(buf_out.getvalue())
        entries = {e["name"]: e for e in payload["entries"]}
        self.assertGreaterEqual(len(entries), 10)
        self.assertTrue(entries["J0437-4715"]["observation_available"])
        self.assertTrue(entries["J1022+1001"]["observation_available"])
        self.assertTrue(entries["J0534+2200"]["catalog_only"])
        self.assertFalse(entries["J0534+2200"]["observation_available"])

    def test_cli_anniversary_observed_prints_only_digits(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "cli_obs.txt")
            rep = os.path.join(td, "cli_obs.json")
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                rc = cli_main([
                    "anniversary", "--anchor-time", self.ANCHOR_INSIDE,
                    "--anchor-lat", str(self.LAT_PARKES), "--anchor-lon", str(self.LON_PARKES),
                    "--start-index", "520", "--take-count", "8", "--digit-mode", "decimal",
                    "--allow-phase-extrapolation", "false", "--out", out, "--report", rep,
                ])
            self.assertEqual(rc, 0, buf_err.getvalue())
            printed = buf_out.getvalue().strip()
            self.assertEqual(len(printed), 8)
            self.assertTrue(printed.isdigit())
            saved = json.loads(Path(rep).read_text(encoding="utf-8"))
            self.assertEqual(saved["anchor_mode"], "observed_window")
            self.assertEqual(saved["generation"]["digits"], printed)


class TestFinalSummaryBuilder(unittest.TestCase):
    def test_build_final_summary_with_temp_fixture_reports(self):
        with tempfile.TemporaryDirectory() as td:
            def write(name, obj):
                p = os.path.join(td, name)
                Path(p).write_text(json.dumps(obj), encoding="utf-8")
                return p

            val = {
                "package_version": "0.3.0-stage3",
                "key_results": {
                    "pulsar_n": 100000, "pulsar_chi2_p_value": 0.5,
                    "pulsar_bigram_p_value": 0.6, "pulsar_gap_worst_p_value": 0.1,
                },
                "two_sample_comparison": {
                    "indistinguishable_at_alpha_0.05": True,
                    "conclusion": "fixture conclusion",
                    "contingency_2x10": {"p_value": 0.7},
                    "ks_two_sample": {"p_value": 0.8},
                    "bigram_transition_between": {"p_value": 0.9},
                },
                "conclusion": {"statement": "fixture"},
            }
            obs = {
                "selected_pulsar": {"name": "J0437-4715"},
                "anchor_input": {"anchor_time_utc": "2024-10-17T16:08:40.000Z"},
                "anchor_mode": "observed_window", "observed_waveform_at_anchor": True,
                "source_file_sha256": "a" * 64,
                "actual_sliced_window": {"start_utc": "s", "end_utc": "e"},
                "generation": {"digits": "12345678", "output_sha256": "b" * 64},
                "index_request": {"start_index": 520, "take_count": 8},
                "catalog": {"mode": "offline_builtin_known_real_pulsars"},
            }
            pha = dict(obs)
            pha.update({
                "anchor_mode": "phase_extrapolated", "observed_waveform_at_anchor": False,
                "phase_extrapolation": {"strict_disclaimer_cn": "非该时刻实时原始观测信号"},
                "generation": {"digits": "87654321", "output_sha256": "c" * 64},
            })
            pv = write("val.json", val)
            po = write("obs.json", obs)
            pp = write("pha.json", pha)
            s1 = {
                "primary_source": {
                    "path": "x.rf", "target": "J0437-4715", "telescope": "Parkes",
                    "sha256": "d" * 64, "start_utc": "a", "end_utc": "b",
                },
                "extra_sources": [],
            }
            ps = write("stage1.json", s1)
            out = os.path.join(td, "final.json")
            rep = build_final_summary(validation_report=pv, observed_report=po,
                                      phase_report=pp, stage1_report=ps,
                                      out_path=out, run_tests=False)
            saved = json.loads(Path(out).read_text(encoding="utf-8"))
            self.assertEqual(saved["stage"], "stage3_final_summary")
            self.assertIn("decimal_validation_key_results", saved)
            self.assertIn("anniversary_mode_test_results", saved)
            self.assertIn("protected_artifacts", saved)
            self.assertIn("stage3_output_files_sha256", saved)
            self.assertEqual(saved["unittest_results"]["status"], "not_run_in_this_call")
            self.assertEqual(rep["_written_files"]["report_sha256"], sha256_file(out))
            self.assertIn("directory_tree_text", saved)
            self.assertIn("quick_run_examples", saved)


if __name__ == "__main__":
    unittest.main()