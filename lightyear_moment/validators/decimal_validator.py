"""Decimal randomness validation suite (stage 3).

Validates a decimal digit stream (0..9) using frequency chi-square, 2-gram
(and optional 3-gram >= 500,000 samples) tests, segment stability with a
Bonferroni-corrected threshold computed by SciPy, decimal gap tests, lag-1..10
autocorrelation + Ljung-Box, and a Wald-Wolfowitz runs test on digits >=5 vs <5.

It also builds an independent os.urandom control sequence using the exact same
decimal rejection rule (``b < 250 -> b % 10``) and performs two-sample
comparisons (2x10 contingency chi-square, two-sample KS, 2-gram transition
matrix comparison).

No salt, internal seed, or raw observation payload content is written to any
report or CSV produced here.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

try:
    from scipy.stats import chi2 as _chi2, norm as _norm, ks_2samp as _ks_2samp, chi2_contingency as _chi2_contingency, linregress as _linregress
except Exception as exc:  # pragma: no cover
    raise ImportError("decimal_validator requires scipy") from exc

from .. import __version__
from ..config import OUTPUTS_DIR, PROJECT_ROOT, PROTECTED_ARTIFACTS, REPORTS_DIR, ensure_output_writable
from ..sources.base import sha256_file


class DecimalValidationError(ValueError):
    """Raised when decimal input or validation cannot proceed truthfully."""


# Bins for the geometric gap distribution p=0.1 (mean 9, variance 90).
GAP_BINS: list[tuple[int, Optional[int]]] = (
    [(g, g) for g in range(10)] + [(10, 14), (15, 19), (20, 29), (30, None)]
)
GAP_BIN_LABELS = (
    [str(g) for g in range(10)] + ["10-14", "15-19", "20-29", ">=30"]
)
GAP_DF = len(GAP_BINS) - 1  # 14 bins, p=0.1 fully specified -> df = 13


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except Exception:
        return None
    if not np.isfinite(v):
        return None
    return v


def _geom_bin_prob(lo: int, hi: Optional[int]) -> float:
    """P(lo <= G <= hi) for geometric P(G=g)=0.1*0.9^g, g>=0."""
    p_ge_lo = 0.9 ** lo
    if hi is None:
        return p_ge_lo
    return p_ge_lo - (0.9 ** (hi + 1))


def load_decimal_digits(path: str | os.PathLike) -> np.ndarray:
    """Load decimal digits 0..9 from a text file (continuous or whitespace-separated)."""
    p = Path(path)
    if not p.is_file():
        raise DecimalValidationError(f"decimal file not found: {p}")
    text = p.read_text(encoding="utf-8")
    tokens = text.split()
    joined = "".join(tokens)
    if not joined:
        raise DecimalValidationError(f"decimal file is empty: {p}")
    bad = [c for c in joined if c not in "0123456789"]
    if bad:
        raise DecimalValidationError(
            f"decimal file contains non-digit character(s) (example: {bad[0]!r}); expected digits 0..9")
    return np.fromiter((ord(c) - 48 for c in joined), dtype=np.int8, count=len(joined))


def _frequencies(digits: np.ndarray) -> dict:
    arr = np.asarray(digits, dtype=np.int64)
    n = int(arr.size)
    counts = np.bincount(arr, minlength=10).astype(np.int64)
    expected = n / 10.0
    if expected > 0:
        stat = float(np.sum((counts - expected) ** 2 / expected))
    else:
        stat = 0.0
    df = 9
    p_value = _f(_chi2.sf(stat, df))
    critical = float(_chi2.ppf(0.95, df))
    return {
        "n": n,
        "counts": {str(d): int(counts[d]) for d in range(10)},
        "counts_list": [int(x) for x in counts],
        "expected_per_digit": expected,
        "min_count": int(counts.min()),
        "max_count": int(counts.max()),
        "chi_square": {
            "statistic": stat,
            "df": df,
            "p_value": p_value,
            "alpha": 0.05,
            "critical_value_alpha_0.05": critical,
            "pass_at_0.05": bool(p_value is not None and p_value >= 0.05),
            "min_expected": expected,
            "note": "Pearson chi-square goodness-of-fit against discrete uniform on 0..9",
        },
    }


def _bigram(digits: np.ndarray) -> dict:
    n = int(digits.size)
    if n < 2:
        raise DecimalValidationError("at least 2 digits are required for 2-gram analysis")
    pairs = digits[:-1].astype(np.int64) * 10 + digits[1:].astype(np.int64)
    counts = np.bincount(pairs, minlength=100).reshape(10, 10).astype(np.int64)
    total = int(counts.sum())
    expected = total / 100.0
    stat = float(np.sum((counts - expected) ** 2 / expected))
    df_all = 99
    p_all = _f(_chi2.sf(stat, df_all))
    critical_all = float(_chi2.ppf(0.95, df_all))

    rows = []
    for i in range(10):
        row = counts[i]
        row_total = int(row.sum())
        row_expected = row_total / 10.0
        if row_total > 0:
            rstat = float(np.sum((row - row_expected) ** 2 / row_expected))
            rp = _f(_chi2.sf(rstat, 9))
        else:
            rstat = 0.0
            rp = 1.0
        rows.append({
            "from_digit": i,
            "row_total": row_total,
            "counts": [int(x) for x in row],
            "expected_per_cell": row_expected,
            "chi_square": rstat,
            "df": 9,
            "p_value": rp,
            "critical_value_alpha_0.05": float(_chi2.ppf(0.95, 9)),
            "pass_at_0.05": bool(rp is not None and rp >= 0.05),
            "min_expected": row_expected,
        })
    min_row_p = min((r["p_value"] for r in rows if r["p_value"] is not None), default=None)
    return {
        "n_pairs": total,
        "table_shape": [10, 10],
        "counts_matrix": [[int(x) for x in row] for row in counts],
        "expected_per_cell_uniform": expected,
        "overall": {
            "statistic": stat,
            "df": df_all,
            "p_value": p_all,
            "alpha": 0.05,
            "critical_value_alpha_0.05": critical_all,
            "pass_at_0.05": bool(p_all is not None and p_all >= 0.05),
            "min_expected": expected,
            "note": "10x10 pair-cell Pearson chi-square against uniform pair probabilities",
        },
        "per_row": rows,
        "min_row_p_value": min_row_p,
        "per_row_note": "Each row tests uniformity of the next digit conditional on the current digit (df=9; 10 rows -> see multiple-testing caveat).",
    }


def _trigram(digits: np.ndarray, min_samples: int = 500_000) -> dict:
    n = int(digits.size)
    if n < int(min_samples):
        return {
            "run": False,
            "required_min_samples": int(min_samples),
            "n": n,
            "reason": "样本量不足，仅保留 2-gram",
            "reason_en": "Insufficient sample size for 3-gram; 2-gram retained only.",
        }
    triples = (digits[:-2].astype(np.int64) * 100
               + digits[1:-1].astype(np.int64) * 10
               + digits[2:].astype(np.int64))
    counts = np.bincount(triples, minlength=1000).astype(np.int64)
    total = int(counts.sum())
    expected = total / 1000.0
    stat = float(np.sum((counts - expected) ** 2 / expected))
    df = 999
    p_value = _f(_chi2.sf(stat, df))
    critical = float(_chi2.ppf(0.95, df))
    return {
        "run": True,
        "required_min_samples": int(min_samples),
        "n": n,
        "n_triples": total,
        "cells": 1000,
        "expected_per_cell": expected,
        "min_expected": float(counts.min()),
        "statistic": stat,
        "df": df,
        "p_value": p_value,
        "alpha": 0.05,
        "critical_value_alpha_0.05": critical,
        "pass_at_0.05": bool(p_value is not None and p_value >= 0.05),
        "note": "3-gram 10x10x10 cell chi-square against uniform triple probabilities",
    }


def _segments(digits: np.ndarray, n_segments: int = 10, alpha: float = 0.05) -> dict:
    n = int(digits.size)
    k = int(min(max(1, n_segments), n)) if n > 0 else 0
    if k < 2:
        raise DecimalValidationError("need at least 2 digits for segment stability analysis")
    splits = np.array_split(np.arange(n), k)
    segments = []
    means = []
    variances = []
    for idx, positions in enumerate(splits, start=1):
        seg = digits[positions]
        sn = int(seg.size)
        counts = np.bincount(seg.astype(np.int64), minlength=10).astype(np.int64)
        expected = sn / 10.0
        stat = float(np.sum((counts - expected) ** 2 / expected)) if expected > 0 else 0.0
        p_value = _f(_chi2.sf(stat, 9))
        mean = float(np.mean(seg)) if sn else 0.0
        var = float(np.var(seg, ddof=0)) if sn else 0.0
        means.append(mean)
        variances.append(var)
        segments.append({
            "segment": idx,
            "start_index_1based": int(positions[0]) + 1,
            "end_index_1based": int(positions[-1]) + 1,
            "n": sn,
            "counts": {str(d): int(counts[d]) for d in range(10)},
            "counts_list": [int(x) for x in counts],
            "mean": mean,
            "variance": var,
            "chi_square": stat,
            "df": 9,
            "p_value": p_value,
            "pass_at_0.05": bool(p_value is not None and p_value >= alpha),
        })
    alpha_bonf = float(alpha / k)
    critical_bonf = float(_chi2.ppf(1.0 - alpha_bonf, 9))
    for s in segments:
        s["alpha_bonferroni"] = alpha_bonf
        s["critical_value_alpha_bonferroni"] = critical_bonf
        s["exceeds_bonferroni"] = bool(s["p_value"] is not None and s["p_value"] < alpha_bonf)
    mean_trend = _linregress(np.arange(k, dtype=float), np.asarray(means, dtype=float))
    var_trend = _linregress(np.arange(k, dtype=float), np.asarray(variances, dtype=float))
    return {
        "requested_segments": int(n_segments),
        "actual_segments": k,
        "segment_sizes": [int(p.size) for p in splits],
        "bonferroni": {
            "family_alpha": float(alpha),
            "alpha_bonferroni": alpha_bonf,
            "df": 9,
            "critical_value": critical_bonf,
            "computed_with": "scipy.stats.chi2.ppf(1 - alpha/n_segments, df=9)",
        },
        "segments": segments,
        "any_segment_exceeds_bonferroni": bool(any(s["exceeds_bonferroni"] for s in segments)),
        "n_segments_exceeding_bonferroni": int(sum(s["exceeds_bonferroni"] for s in segments)),
        "mean_range": [float(min(means)), float(max(means))],
        "variance_range": [float(min(variances)), float(max(variances))],
        "mean_trend": {
            "slope_per_segment": _f(mean_trend.slope),
            "intercept": _f(mean_trend.intercept),
            "r_value": _f(mean_trend.rvalue),
            "p_value": _f(mean_trend.pvalue),
            "stderr": _f(mean_trend.stderr),
            "alpha": float(alpha),
            "pass_at_0.05": bool(_f(mean_trend.pvalue) is not None and _f(mean_trend.pvalue) >= alpha),
        },
        "variance_trend": {
            "slope_per_segment": _f(var_trend.slope),
            "intercept": _f(var_trend.intercept),
            "r_value": _f(var_trend.rvalue),
            "p_value": _f(var_trend.pvalue),
            "stderr": _f(var_trend.stderr),
            "alpha": float(alpha),
            "pass_at_0.05": bool(_f(var_trend.pvalue) is not None and _f(var_trend.pvalue) >= alpha),
        },
        "trend_p_value": _f(mean_trend.pvalue),
        "trend_note": "Linear regression of per-segment mean digit vs segment order (two-sided test of zero slope); variance trend also reported.",
    }


def _gaps(digits: np.ndarray, alpha: float = 0.05) -> dict:
    arr = np.asarray(digits, dtype=np.int64)
    all_gaps = []
    per_digit = []
    critical = float(_chi2.ppf(1.0 - alpha, GAP_DF))
    for d in range(10):
        positions = np.flatnonzero(arr == d)
        if positions.size >= 2:
            gaps = np.diff(positions) - 1
            all_gaps.append(gaps)
            n_gaps = int(gaps.size)
            obs = []
            exp = []
            for lo, hi in GAP_BINS:
                if hi is None:
                    c = int(np.count_nonzero(gaps >= lo))
                else:
                    c = int(np.count_nonzero((gaps >= lo) & (gaps <= hi)))
                obs.append(c)
                exp.append(n_gaps * _geom_bin_prob(lo, hi))
            obs_arr = np.asarray(obs, dtype=float)
            exp_arr = np.asarray(exp, dtype=float)
            if np.any(exp_arr <= 0):
                stat = 0.0
                p_value = 1.0
            else:
                stat = float(np.sum((obs_arr - exp_arr) ** 2 / exp_arr))
                p_value = _f(_chi2.sf(stat, GAP_DF))
            insufficient = n_gaps < 5
            per_digit.append({
                "digit": d,
                "n_occurrences": int(positions.size),
                "n_gaps": n_gaps,
                "mean_gap": float(np.mean(gaps)),
                "variance_gap": float(np.var(gaps, ddof=0)),
                "observed_bins": obs,
                "expected_bins": [float(x) for x in exp],
                "min_expected": float(np.min(exp_arr)) if exp_arr.size else None,
                "chi_square": stat,
                "df": GAP_DF,
                "p_value": p_value if not insufficient else p_value,
                "critical_value_alpha_0.05": critical,
                "pass_at_0.05": bool(p_value is not None and p_value >= alpha) if not insufficient else None,
                "insufficient_occurrences": bool(insufficient),
            })
        else:
            per_digit.append({
                "digit": d,
                "n_occurrences": int(positions.size),
                "n_gaps": 0,
                "mean_gap": None,
                "variance_gap": None,
                "observed_bins": [0] * len(GAP_BINS),
                "expected_bins": [0.0] * len(GAP_BINS),
                "min_expected": None,
                "chi_square": None,
                "df": GAP_DF,
                "p_value": None,
                "critical_value_alpha_0.05": critical,
                "pass_at_0.05": None,
                "insufficient_occurrences": True,
            })
    valid = [r for r in per_digit if r["p_value"] is not None and not r["insufficient_occurrences"]]
    worst = min(valid, key=lambda r: r["p_value"]) if valid else None
    worst_p = worst["p_value"] if worst else None
    all_concat = np.concatenate(all_gaps) if all_gaps else np.array([], dtype=np.int64)
    return {
        "definition": "gap = number of other digits strictly between two consecutive occurrences of digit d (supports 0,1,2,...)",
        "theoretical": {
            "distribution": "geometric with p=0.1",
            "pmf": "P(G=g)=0.1*0.9^g, g>=0",
            "mean": 9.0,
            "variance": 90.0,
        },
        "bins": GAP_BIN_LABELS,
        "bin_edges_inclusive": [[lo, hi] for lo, hi in GAP_BINS],
        "df": GAP_DF,
        "alpha": float(alpha),
        "critical_value_alpha_0.05": critical,
        "per_digit": per_digit,
        "overall_mean_gap": float(np.mean(all_concat)) if all_concat.size else None,
        "overall_variance_gap": float(np.var(all_concat, ddof=0)) if all_concat.size else None,
        "worst_digit": int(worst["digit"]) if worst else None,
        "worst_p_value": worst_p,
        "worst_chi_square": worst["chi_square"] if worst else None,
        "worst_direction": (
            "more_short_gaps_than_geometric" if worst and worst["chi_square"] is not None
            and np.sum(np.asarray(worst["observed_bins"]) > np.asarray(worst["expected_bins"])) > len(GAP_BINS) / 2
            else "more_long_gaps_or_mixed"
        ) if worst else None,
        "pass_at_0.05": bool(worst_p is not None and worst_p >= alpha),
        "bonferroni_alpha_0.005": float(alpha / 10.0),
        "pass_bonferroni_alpha_0.005": bool(worst_p is not None and worst_p >= alpha / 10.0),
        "note": "Ten digits are tested separately; worst p-value controls overall pass at alpha=0.05, Bonferroni threshold alpha=0.005 also reported. Chi-square with fixed theoretical p=0.1 has df=13.",
    }


def _autocorr_and_ljung_box(digits: np.ndarray, max_lag: int = 10, alpha: float = 0.05) -> dict:
    x = np.asarray(digits, dtype=float)
    n = int(x.size)
    if n < 3:
        raise DecimalValidationError("at least 3 digits are required for autocorrelation analysis")
    mean = float(np.mean(x))
    centered = x - mean
    denom = float(np.sum(centered ** 2))
    lags = []
    r_values = []
    degenerate = denom == 0.0
    for lag in range(1, min(int(max_lag), n - 1) + 1):
        if degenerate:
            r = 0.0
            p_approx = 1.0
        else:
            r = float(np.sum(centered[lag:] * centered[:-lag]) / denom)
            z = r * np.sqrt(n)
            p_approx = _f(2.0 * _norm.sf(abs(z)))
        r_values.append(r)
        lags.append({
            "lag": lag,
            "r": r,
            "std_error_approx": float(1.0 / np.sqrt(n)),
            "z_approx": float(r * np.sqrt(n)),
            "p_value_approx": p_approx,
            "pass_at_0.05_approx": bool(p_approx is not None and p_approx >= alpha),
        })
    m = len(r_values)
    if degenerate:
        q = 0.0
    else:
        q = float(n * (n + 2) * sum((r ** 2) / (n - k) for k, r in enumerate(r_values, start=1)))
    p_q = _f(_chi2.sf(q, m)) if m > 0 else 1.0
    critical_q = float(_chi2.ppf(1.0 - alpha, m)) if m > 0 else None
    return {
        "numeric_encoding": "digits treated as numeric values 0..9",
        "n": n,
        "max_lag": m,
        "lags": lags,
        "degenerate_constant_sequence": bool(degenerate),
        "ljung_box": {
            "statistic": q,
            "df": m,
            "alpha": float(alpha),
            "critical_value_alpha_0.05": critical_q,
            "p_value": p_q,
            "pass_at_0.05": bool(p_q is not None and p_q >= alpha),
            "lags_tested": m,
            "formula": "Q = n(n+2) * sum_{k=1..m} r_k^2 / (n-k)",
        },
    }


def _runs_test(digits: np.ndarray, alpha: float = 0.05) -> dict:
    b = (np.asarray(digits) >= 5).astype(np.int8)
    n = int(b.size)
    n1 = int(np.count_nonzero(b == 1))
    n0 = n - n1
    if n == 0:
        raise DecimalValidationError("empty digit sequence for runs test")
    runs = int(1 + np.count_nonzero(b[1:] != b[:-1])) if n > 1 else 1
    expected_runs = 1.0 + 2.0 * n1 * n0 / n
    if n > 1 and n1 > 0 and n0 > 0:
        var_runs = (2.0 * n1 * n0 * (2.0 * n1 * n0 - n)) / (n * n * (n - 1.0))
        z = (runs - expected_runs) / np.sqrt(var_runs) if var_runs > 0 else 0.0
        p_value = _f(2.0 * _norm.sf(abs(z)))
    else:
        var_runs = 0.0
        z = 0.0
        p_value = 1.0
    return {
        "binarization": ">=5 -> 1, <5 -> 0",
        "n": n,
        "n_ge5": n1,
        "n_lt5": n0,
        "runs": runs,
        "expected_runs": expected_runs,
        "variance_runs": var_runs,
        "z": float(z),
        "alpha": float(alpha),
        "p_value": p_value,
        "pass_at_0.05": bool(p_value is not None and p_value >= alpha),
        "note": "Wald-Wolfowitz two-sided normal approximation runs test",
    }


def validate_decimal_digits(digits: np.ndarray, *, alpha: float = 0.05,
                            n_segments: int = 10, max_lag: int = 10,
                            min_trigram_samples: int = 500_000) -> dict:
    arr = np.asarray(digits)
    if arr.ndim != 1 or arr.size == 0:
        raise DecimalValidationError("digits must be a non-empty 1-D sequence")
    if arr.min() < 0 or arr.max() > 9:
        raise DecimalValidationError("digits must be in 0..9")
    n = int(arr.size)
    freq = _frequencies(arr)
    bi = _bigram(arr)
    tri = _trigram(arr, min_samples=min_trigram_samples)
    seg = _segments(arr, n_segments=n_segments, alpha=alpha)
    gap = _gaps(arr, alpha=alpha)
    ac = _autocorr_and_ljung_box(arr, max_lag=max_lag, alpha=alpha)
    runs = _runs_test(arr, alpha=alpha)
    summary = {
        "n": n,
        "chi2_p_value": freq["chi_square"]["p_value"],
        "chi2_pass_at_0.05": freq["chi_square"]["pass_at_0.05"],
        "bigram_overall_p_value": bi["overall"]["p_value"],
        "bigram_overall_pass_at_0.05": bi["overall"]["pass_at_0.05"],
        "bigram_min_row_p_value": bi["min_row_p_value"],
        "trigram_run": tri.get("run", False),
        "trigram_p_value": tri.get("p_value"),
        "segment_any_exceed_bonferroni": seg["any_segment_exceeds_bonferroni"],
        "segment_bonferroni_alpha": seg["bonferroni"]["alpha_bonferroni"],
        "segment_bonferroni_critical": seg["bonferroni"]["critical_value"],
        "segment_mean_trend_p_value": seg["trend_p_value"],
        "segment_variance_trend_p_value": seg["variance_trend"]["p_value"],
        "gap_worst_p_value": gap["worst_p_value"],
        "gap_worst_digit": gap["worst_digit"],
        "gap_pass_at_0.05": gap["pass_at_0.05"],
        "ljung_box_p_value": ac["ljung_box"]["p_value"],
        "ljung_box_pass_at_0.05": ac["ljung_box"]["pass_at_0.05"],
        "runs_p_value": runs["p_value"],
        "runs_pass_at_0.05": runs["pass_at_0.05"],
    }
    return {
        "n": n,
        "alpha": float(alpha),
        "frequencies": freq,
        "bigram": bi,
        "trigram": tri,
        "segment_stability": seg,
        "gap_test": gap,
        "autocorrelation": ac,
        "runs_test": runs,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# os.urandom control sequence (identical decimal rejection rule)
# ---------------------------------------------------------------------------
def generate_urandom_decimal_control(n: int, out_path: str | os.PathLike, *,
                                     chunk_bytes: int = 65536) -> dict:
    """Generate ``n`` decimal digits from fresh os.urandom via b<250 -> b%10.

    Independent of any pulsar raw data or pulsar salt; uses only the OS CSPRNG.
    """
    n = int(n)
    if n <= 0:
        raise DecimalValidationError("control digit count must be positive")
    out_path = os.path.abspath(os.fspath(out_path))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    digits = bytearray()
    bytes_consumed = 0
    bytes_discarded = 0
    chunks_drawn = 0
    while len(digits) < n:
        need = max(256, int((n - len(digits)) * 1.05) + 64)
        take = min(max(chunk_bytes, need), chunk_bytes * 2)
        buf = os.urandom(take)
        chunks_drawn += 1
        for b in buf:
            bytes_consumed += 1
            if b < 250:
                digits.append(48 + (b % 10))
                if len(digits) == n:
                    break
            else:
                bytes_discarded += 1
    text = digits.decode("ascii") + "\n"
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return {
        "path": out_path,
        "n": n,
        "sha256": sha256_file(out_path),
        "entropy_source": "os.urandom (fresh independent OS CSPRNG stream; no pulsar salt or raw data reused)",
        "mapping": "b<250 accepted; digit=b%10 (byte b>=250 rejected and redrawn)",
        "bytes_consumed": bytes_consumed,
        "bytes_discarded": bytes_discarded,
        "bytes_accepted": bytes_consumed - bytes_discarded,
        "discard_rate_empirical": (bytes_discarded / bytes_consumed) if bytes_consumed else 0.0,
        "rejection_acceptance_theory": 250.0 / 256.0,
        "fresh_os_urandom_draws": chunks_drawn,
        "salt_used": False,
    }


# ---------------------------------------------------------------------------
# two-sample comparisons
# ---------------------------------------------------------------------------
def compare_two_samples(pulsar_digits: np.ndarray, control_digits: np.ndarray,
                        *, alpha: float = 0.05) -> dict:
    p = np.asarray(pulsar_digits, dtype=np.int64)
    c = np.asarray(control_digits, dtype=np.int64)
    if p.size == 0 or c.size == 0:
        raise DecimalValidationError("both samples must be non-empty")
    if p.min() < 0 or p.max() > 9 or c.min() < 0 or c.max() > 9:
        raise DecimalValidationError("digits must be in 0..9")
    p_counts = np.bincount(p, minlength=10).astype(np.int64)
    c_counts = np.bincount(c, minlength=10).astype(np.int64)
    table = np.vstack([p_counts, c_counts])
    chi2_stat, chi2_p, dof, expected = _chi2_contingency(table, correction=False)
    critical = float(_chi2.ppf(1.0 - alpha, int(dof)))
    contingency = {
        "table_2x10": [[int(x) for x in p_counts], [int(x) for x in c_counts]],
        "rows": ["pulsar", "control_urandom"],
        "columns": [str(d) for d in range(10)],
        "chi_square_statistic": float(chi2_stat),
        "df": int(dof),
        "p_value": _f(chi2_p),
        "alpha": float(alpha),
        "critical_value_alpha_0.05": critical,
        "pass_at_0.05": bool(chi2_p >= alpha),
        "min_expected": float(np.min(expected)),
        "sparse_cells_lt5": int(np.sum(expected < 5)),
        "note": "2x10 contingency chi-square (no Yates correction) comparing digit frequency distributions",
    }

    ks = _ks_2samp(p, c, alternative="two-sided", method="auto")
    ks_stat = float(ks.statistic)
    ks_p = _f(ks.pvalue)
    ks_crit = float(np.sqrt(-0.5 * np.log(alpha / 2.0)) * np.sqrt((p.size + c.size) / (p.size * c.size)))
    ks_res = {
        "sample_sizes": {"pulsar": int(p.size), "control": int(c.size)},
        "statistic": ks_stat,
        "p_value": ks_p,
        "method": str(getattr(ks, "method", "auto")),
        "alpha": float(alpha),
        "critical_value_asymptotic_alpha_0.05": ks_crit,
        "pass_at_0.05": bool(ks_p is not None and ks_p >= alpha),
        "note": "Two-sample Kolmogorov-Smirnov test on integer digits 0..9; discreteness/ties make the test conservative.",
    }

    p_pairs = p[:-1] * 10 + p[1:]
    c_pairs = c[:-1] * 10 + c[1:]
    p_pair_counts = np.bincount(p_pairs, minlength=100).astype(np.int64)
    c_pair_counts = np.bincount(c_pairs, minlength=100).astype(np.int64)
    pair_table = np.vstack([p_pair_counts, c_pair_counts])
    b_stat, b_p, b_dof, b_expected = _chi2_contingency(pair_table, correction=False)
    b_crit = float(_chi2.ppf(1.0 - alpha, int(b_dof)))
    bigram_between = {
        "table_shape": [2, 10, 10],
        "flattened_contingency_shape": [int(pair_table.shape[0]), int(pair_table.shape[1])],
        "rows": ["pulsar", "control_urandom"],
        "columns": "100 ordered pairs 00..99 (row-major from_digit*10+to_digit)",
        "pulsar_pair_total": int(p_pair_counts.sum()),
        "control_pair_total": int(c_pair_counts.sum()),
        "chi_square_statistic": float(b_stat),
        "df": int(b_dof),
        "p_value": _f(b_p),
        "alpha": float(alpha),
        "critical_value_alpha_0.05": b_crit,
        "pass_at_0.05": bool(b_p >= alpha),
        "min_expected": float(np.min(b_expected)),
        "sparse_cells_lt5": int(np.sum(b_expected < 5)),
        "max_abs_probability_difference": float(np.max(np.abs(
            p_pair_counts / max(1, p_pair_counts.sum()) - c_pair_counts / max(1, c_pair_counts.sum())))),
        "note": "Group comparison of 10x10 transition matrices via 2x100 contingency chi-square (df=99)",
    }

    tests = {
        "contingency_2x10": contingency["pass_at_0.05"],
        "ks_two_sample": ks_res["pass_at_0.05"],
        "bigram_transition_between": bigram_between["pass_at_0.05"],
    }
    all_pass = bool(all(tests.values()))
    return {
        "alpha": float(alpha),
        "contingency_2x10": contingency,
        "ks_two_sample": ks_res,
        "bigram_transition_between": bigram_between,
        "tests_passed_at_alpha": tests,
        "all_comparison_tests_pass_at_alpha": all_pass,
        "indistinguishable_at_alpha_0.05": all_pass,
        "conclusion": (
            "At alpha=0.05, none of the three two-sample comparisons detected a statistically significant "
            "difference between the pulsar-derived decimal stream and the independent os.urandom decimal "
            "control. This is absence of evidence against indistinguishability in these tests, not a proof "
            "of true randomness; multiple tests also inflate family-wise false-positive risk."
            if all_pass else
            "At least one two-sample comparison was below alpha=0.05; see per-test results before drawing conclusions."
        ),
    }


# ---------------------------------------------------------------------------
# CSV exporters
# ---------------------------------------------------------------------------
def _write_2gram_csv(path: str, pv: dict, cv: dict) -> None:
    pm = pv["bigram"]["counts_matrix"]
    cm = cv["bigram"]["counts_matrix"]
    p_total = max(1, pv["bigram"]["n_pairs"])
    c_total = max(1, cv["bigram"]["n_pairs"])
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["from_digit", "to_digit", "pulsar_count", "control_count",
                    "pulsar_probability", "control_probability", "probability_diff"])
        for i in range(10):
            for j in range(10):
                pc = int(pm[i][j])
                cc = int(cm[i][j])
                pp = pc / p_total
                cp = cc / c_total
                w.writerow([i, j, pc, cc, f"{pp:.10f}", f"{cp:.10f}", f"{pp - cp:.10f}"])


def _write_segments_csv(path: str, pv: dict, cv: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["group", "segment", "start_index_1based", "end_index_1based", "n"]
                   + [f"count_{d}" for d in range(10)]
                   + ["mean", "variance", "chi_square", "df", "p_value",
                      "alpha_bonferroni", "critical_bonferroni", "exceeds_bonferroni"])
        for group, res in (("pulsar", pv), ("control_urandom", cv)):
            for s in res["segment_stability"]["segments"]:
                w.writerow([group, s["segment"], s["start_index_1based"], s["end_index_1based"], s["n"]]
                           + s["counts_list"]
                           + [f"{s['mean']:.10f}", f"{s['variance']:.10f}",
                              f"{s['chi_square']:.10f}", s["df"],
                              "" if s["p_value"] is None else f"{s['p_value']:.12g}",
                              f"{s['alpha_bonferroni']:.12g}", f"{s['critical_value_alpha_bonferroni']:.12g}",
                              str(bool(s["exceeds_bonferroni"])).lower()])


def _write_gaps_csv(path: str, pv: dict, cv: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["group", "digit", "n_occurrences", "n_gaps", "mean_gap", "variance_gap",
                    "chi_square", "df", "p_value", "critical_alpha_0.05", "pass_at_0.05",
                    "insufficient_occurrences", "bins", "observed_bin_counts", "expected_bin_counts"])
        for group, res in (("pulsar", pv), ("control_urandom", cv)):
            for g in res["gap_test"]["per_digit"]:
                w.writerow([group, g["digit"], g["n_occurrences"], g["n_gaps"],
                            "" if g["mean_gap"] is None else f"{g['mean_gap']:.10f}",
                            "" if g["variance_gap"] is None else f"{g['variance_gap']:.10f}",
                            "" if g["chi_square"] is None else f"{g['chi_square']:.10f}",
                            g["df"],
                            "" if g["p_value"] is None else f"{g['p_value']:.12g}",
                            f"{g['critical_value_alpha_0.05']:.12g}",
                            "" if g["pass_at_0.05"] is None else str(bool(g["pass_at_0.05"])).lower(),
                            str(bool(g["insufficient_occurrences"])).lower(),
                            "|".join(GAP_BIN_LABELS),
                            json.dumps(g["observed_bins"], separators=(",", ":")),
                            json.dumps([round(x, 6) for x in g["expected_bins"]], separators=(",", ":"))])


def _protected_snapshot() -> dict:
    out = {}
    for rel, expected in PROTECTED_ARTIFACTS.items():
        p = PROJECT_ROOT / rel
        actual = sha256_file(str(p)) if p.exists() else None
        out[rel] = {"expected_sha256": expected, "actual_sha256": actual,
                    "unchanged": bool(actual == expected)}
    return out


# ---------------------------------------------------------------------------
# full runner
# ---------------------------------------------------------------------------
def run_decimal_validation(
    pulsar_path: str | os.PathLike,
    *,
    control_path: Optional[str | os.PathLike] = None,
    report_path: Optional[str | os.PathLike] = None,
    csv_dir: Optional[str | os.PathLike] = None,
    control_count: Optional[int] = None,
    regenerate_control: bool = False,
    alpha: float = 0.05,
    n_segments: int = 10,
    max_lag: int = 10,
    min_trigram_samples: int = 500_000,
    allow_protected_overwrite: bool = False,
) -> dict:
    before = _protected_snapshot()
    pulsar_path = os.path.abspath(os.fspath(pulsar_path))
    pulsar_digits = load_decimal_digits(pulsar_path)
    n = int(pulsar_digits.size)
    if control_path is None:
        control_path = str(OUTPUTS_DIR / "decimal_control_urandom.txt")
    control_path = os.path.abspath(os.fspath(control_path))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if report_path is None:
        report_path = str(REPORTS_DIR / f"decimal_validation_{stamp}.json")
    if csv_dir is None:
        csv_dir = str(REPORTS_DIR / f"decimal_validation_{stamp}_csv")
    csv_dir = os.path.abspath(os.fspath(csv_dir))
    report_path = os.path.abspath(os.fspath(report_path))
    two_gram_csv = os.path.join(csv_dir, "decimal_validation_2gram.csv")
    segments_csv = os.path.join(csv_dir, "decimal_validation_segments.csv")
    gaps_csv = os.path.join(csv_dir, "decimal_validation_gaps.csv")
    try:
        ensure_output_writable(report_path, force=allow_protected_overwrite, label="validation report")
        ensure_output_writable(two_gram_csv, force=allow_protected_overwrite, label="2-gram CSV")
        ensure_output_writable(segments_csv, force=allow_protected_overwrite, label="segments CSV")
        ensure_output_writable(gaps_csv, force=allow_protected_overwrite, label="gaps CSV")
    except ValueError as exc:
        raise DecimalValidationError(str(exc)) from exc
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    os.makedirs(csv_dir, exist_ok=True)

    control_generation = None
    if regenerate_control or not os.path.exists(control_path):
        try:
            ensure_output_writable(control_path, force=allow_protected_overwrite, label="control file")
        except ValueError as exc:
            raise DecimalValidationError(str(exc)) from exc
        want = int(control_count) if control_count is not None else n
        control_generation = generate_urandom_decimal_control(want, control_path)
        control_generation["created_this_run"] = True
    control_digits = load_decimal_digits(control_path)
    if control_generation is not None and int(control_digits.size) != n and control_count is None:
        raise DecimalValidationError(
            f"generated control length {control_digits.size} != pulsar length {n}")
    if int(control_digits.size) != n:
        raise DecimalValidationError(
            f"control sequence length {control_digits.size} must equal pulsar sequence length {n} "
            f"for paired validation (use --regenerate-control or matching length); control={control_path}")
    if control_generation is None:
        control_generation = {
            "path": control_path,
            "n": int(control_digits.size),
            "sha256": sha256_file(control_path),
            "entropy_source": "existing os.urandom control file; generated with independent OS CSPRNG and identical b<250 -> b%10 rejection mapping; no pulsar salt/raw reuse",
            "created_this_run": False,
        }

    pulsar_validation = validate_decimal_digits(
        pulsar_digits, alpha=alpha, n_segments=n_segments, max_lag=max_lag,
        min_trigram_samples=min_trigram_samples)
    control_validation = validate_decimal_digits(
        control_digits, alpha=alpha, n_segments=n_segments, max_lag=max_lag,
        min_trigram_samples=min_trigram_samples)
    comparison = compare_two_samples(pulsar_digits, control_digits, alpha=alpha)

    _write_2gram_csv(two_gram_csv, pulsar_validation, control_validation)
    _write_segments_csv(segments_csv, pulsar_validation, control_validation)
    _write_gaps_csv(gaps_csv, pulsar_validation, control_validation)

    ps = pulsar_validation["summary"]
    cs = control_validation["summary"]
    output_files = {
        "control_sequence": {"path": control_path, "sha256": sha256_file(control_path)},
        "csv_2gram": {"path": two_gram_csv, "sha256": sha256_file(two_gram_csv)},
        "csv_segments": {"path": segments_csv, "sha256": sha256_file(segments_csv)},
        "csv_gaps": {"path": gaps_csv, "sha256": sha256_file(gaps_csv)},
    }
    after = _protected_snapshot()
    report = {
        "stage": "stage3_decimal_validation",
        "package": "lightyear_moment",
        "package_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "inputs": {
            "pulsar": {
                "path": pulsar_path,
                "sha256": sha256_file(pulsar_path),
                "n": n,
                "role": "stage-2 pulsar raw-observation derived decimal sequence (whitened with an in-memory private salt; salt not persisted)",
            },
            "control": {
                "path": control_path,
                "sha256": sha256_file(control_path),
                "n": int(control_digits.size),
                "role": "independent os.urandom decimal control using identical rejection sampling b<250 -> b%10; no pulsar salt/raw data reused",
            },
        },
        "control_generation": control_generation,
        "method_notes": {
            "frequency": "0..9 counts, Pearson chi-square df=9; critical value computed with scipy.stats.chi2.ppf(0.95, 9)",
            "bigram": "10x10 adjacent pair counts; overall chi-square df=99; per-row chi-square df=9",
            "trigram": "run only when n >= 500000; otherwise explicitly marked insufficient and 2-gram retained",
            "segments": "contiguous 10-segment split; per-segment 0..9 chi-square; Bonferroni alpha=0.005 critical computed by scipy; mean/variance ranges and linear trend p-values",
            "gaps": "per-digit geometric gap p=0.1 (mean 9, variance 90) binned chi-square df=13; worst p-value reported",
            "autocorrelation": "digits treated as numeric 0..9; lag 1..10 sample autocorrelation and Ljung-Box Q up to lag 10",
            "runs": "digit >=5 vs <5 Wald-Wolfowitz two-sided runs test with normal approximation",
            "multiple_testing_caveat": "Several related tests are reported; individual p-values are not a proof of randomness and multiple comparisons raise family-wise error risk.",
        },
        "pulsar_validation": pulsar_validation,
        "control_validation": control_validation,
        "two_sample_comparison": comparison,
        "key_results": {
            "pulsar_n": n,
            "pulsar_chi2_statistic": pulsar_validation["frequencies"]["chi_square"]["statistic"],
            "pulsar_chi2_df": 9,
            "pulsar_chi2_p_value": ps["chi2_p_value"],
            "pulsar_chi2_critical_alpha_0.05": pulsar_validation["frequencies"]["chi_square"]["critical_value_alpha_0.05"],
            "pulsar_bigram_statistic": pulsar_validation["bigram"]["overall"]["statistic"],
            "pulsar_bigram_df": 99,
            "pulsar_bigram_p_value": ps["bigram_overall_p_value"],
            "pulsar_bigram_critical_alpha_0.05": pulsar_validation["bigram"]["overall"]["critical_value_alpha_0.05"],
            "pulsar_bigram_min_row_p_value": ps["bigram_min_row_p_value"],
            "pulsar_trigram_run": ps["trigram_run"],
            "pulsar_trigram_reason": pulsar_validation["trigram"].get("reason"),
            "pulsar_segment_bonferroni_alpha": ps["segment_bonferroni_alpha"],
            "pulsar_segment_bonferroni_critical": ps["segment_bonferroni_critical"],
            "pulsar_segment_any_exceed_bonferroni": ps["segment_any_exceed_bonferroni"],
            "pulsar_segment_mean_range": pulsar_validation["segment_stability"]["mean_range"],
            "pulsar_segment_variance_range": pulsar_validation["segment_stability"]["variance_range"],
            "pulsar_segment_mean_trend_p_value": ps["segment_mean_trend_p_value"],
            "pulsar_gap_worst_p_value": ps["gap_worst_p_value"],
            "pulsar_gap_worst_digit": ps["gap_worst_digit"],
            "pulsar_gap_pass_at_0.05": ps["gap_pass_at_0.05"],
            "pulsar_ljung_box_p_value": ps["ljung_box_p_value"],
            "pulsar_runs_p_value": ps["runs_p_value"],
            "control_chi2_p_value": cs["chi2_p_value"],
            "control_bigram_p_value": cs["bigram_overall_p_value"],
            "control_gap_worst_p_value": cs["gap_worst_p_value"],
            "comparison_contingency_chi2_statistic": comparison["contingency_2x10"]["chi_square_statistic"],
            "comparison_contingency_2x10_p_value": comparison["contingency_2x10"]["p_value"],
            "comparison_ks_statistic": comparison["ks_two_sample"]["statistic"],
            "comparison_ks_p_value": comparison["ks_two_sample"]["p_value"],
            "comparison_bigram_between_statistic": comparison["bigram_transition_between"]["chi_square_statistic"],
            "comparison_bigram_between_df": comparison["bigram_transition_between"]["df"],
            "comparison_bigram_between_p_value": comparison["bigram_transition_between"]["p_value"],
        },
        "conclusion": {
            "alpha": float(alpha),
            "pulsar_uniform_tests_all_pass_at_alpha": bool(
                ps["chi2_pass_at_0.05"] and ps["bigram_overall_pass_at_0.05"]
                and ps["gap_pass_at_0.05"] and ps["ljung_box_pass_at_0.05"] and ps["runs_pass_at_0.05"]),
            "pulsar_vs_urandom_indistinguishable_in_tests_at_alpha": comparison["indistinguishable_at_alpha_0.05"],
            "statement": comparison["conclusion"],
            "honesty_note": "Statistical tests can find evidence against a model, but cannot prove randomness; the 100,000-digit stream is below the 500,000 threshold for the 3-gram test, so only 2-gram is reported.",
        },
        "output_files": output_files,
        "salt_policy": "No private salt is generated, persisted or reported by this validator. The control stream uses fresh os.urandom bytes only and does not reuse any pulsar salt, seed or raw observation payload.",
        "raw_observation_content_present": False,
        "protected_artifacts": {
            "checked_before": before,
            "checked_after": after,
            "all_unchanged": bool(all(v["unchanged"] for v in after.values())),
        },
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    report["_written_files"] = {
        "report": report_path,
        "report_sha256": sha256_file(report_path),
        **{k: v["path"] for k, v in output_files.items()},
    }
    return report


__all__ = [
    "DecimalValidationError",
    "GAP_BINS",
    "GAP_BIN_LABELS",
    "compare_two_samples",
    "generate_urandom_decimal_control",
    "load_decimal_digits",
    "run_decimal_validation",
    "validate_decimal_digits",
]