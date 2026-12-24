"""Diagnostic checks for generated 1..6 sequences and raw physical inputs.

Tests are sanity checks for obvious anomalies only. Passing them does not prove
that a source has cryptographic entropy or physical unpredictability.
"""
from __future__ import annotations
import math
from typing import Any
import numpy as np
from scipy.stats import chisquare, chi2_contingency


def lag_autocorr(x, lag: int = 1) -> float | None:
    a = np.asarray(x, dtype=float)
    if len(a) <= lag + 2:
        return None
    x0, x1 = a[:-lag], a[lag:]
    if np.std(x0) == 0 or np.std(x1) == 0:
        return None
    return float(np.corrcoef(x0, x1)[0, 1])


def longest_run(values) -> dict:
    best_val = best_len = cur_val = cur_len = 0
    best_start = cur_start = 0
    for i, v in enumerate(values):
        v = int(v)
        if i == 0 or v != cur_val:
            cur_val, cur_len, cur_start = v, 1, i
        else:
            cur_len += 1
        if cur_len > best_len:
            best_val, best_len, best_start = cur_val, cur_len, cur_start
    return {"value": int(best_val), "length": int(best_len), "start_index_0based": int(best_start)}


def longest_repeated_substring_length(values) -> int:
    """Length of longest repeated contiguous substring (overlap allowed), O(n) suffix automaton."""
    seq = [int(v) for v in values]
    nexts = [dict()]; link = [-1]; length = [0]; last = 0
    best = 0
    for c in seq:
        cur = len(nexts); nexts.append(dict()); length.append(length[last] + 1); link.append(0)
        p = last
        while p >= 0 and c not in nexts[p]:
            nexts[p][c] = cur; p = link[p]
        if p < 0:
            link[cur] = 0
        else:
            q = nexts[p][c]
            if length[p] + 1 == length[q]:
                link[cur] = q
            else:
                clone = len(nexts); nexts.append(nexts[q].copy()); length.append(length[p] + 1); link.append(link[q])
                while p >= 0 and nexts[p].get(c) == q:
                    nexts[p][c] = clone; p = link[p]
                link[q] = link[cur] = clone
        last = cur
    state = 0; l = 0
    for c in seq:
        while state != 0 and c not in nexts[state]:
            state = link[state]; l = length[state]
        if c in nexts[state]:
            state = nexts[state][c]; l += 1
        else:
            state = 0; l = 0
        if l > best:
            # longest repeated substring is bounded by maxlen(link(state))
            best = max(best, min(l, length[link[state]] if link[state] >= 0 else 0))
    return int(best)


def sequence_statistics(values) -> dict[str, Any]:
    vals = np.asarray([int(v) for v in values], dtype=int)
    n = len(vals)
    counts = {str(k): int((vals == k).sum()) for k in range(1, 7)}
    props = {k: (v / n if n else None) for k, v in counts.items()}
    expected = np.full(6, n / 6.0)
    obs = np.array([counts[str(k)] for k in range(1, 7)], dtype=float)
    chi = chisquare(obs, expected) if n else None
    half = n // 2
    table = np.vstack([
        [int((vals[:half] == k).sum()) for k in range(1, 7)],
        [int((vals[half:] == k).sum()) for k in range(1, 7)],
    ])
    try:
        chi2h, ph, _, _ = chi2_contingency(table, correction=False)
        half_test = {"chi2": float(chi2h), "p_value": float(ph),
                     "total_variation_distance_between_halves": float(0.5 * np.abs(table[0] / max(1, table[0].sum()) - table[1] / max(1, table[1].sum())).sum())}
    except Exception as exc:
        half_test = {"error": str(exc)}
    ac = {f"lag_{k}": lag_autocorr(vals, k) for k in range(1, 11)}
    ac_vals = [v for v in ac.values() if v is not None]
    max_abs_lag = max(ac.items(), key=lambda kv: abs(kv[1]) if kv[1] is not None else -1)
    # periodic match fraction for small periods
    periodic = {}
    for p in range(1, 21):
        if n > p:
            periodic[str(p)] = float((vals[:-p] == vals[p:]).mean())
    max_period = max(periodic.items(), key=lambda kv: kv[1]) if periodic else (None, None)
    # repeated 12-grams
    s = "".join(map(str, vals.tolist()))
    from collections import Counter
    grams = Counter(s[i:i + 12] for i in range(max(0, n - 11)))
    repeated_grams = {g: c for g, c in grams.items() if c > 1}
    ent = -sum((c / n) * math.log2(c / n) for c in obs if c > 0) if n else None
    return {
        "n": int(n), "all_in_1_to_6": bool(np.all((vals >= 1) & (vals <= 6))),
        "min": int(vals.min()), "max": int(vals.max()),
        "counts": counts, "proportions": props,
        "chi2_uniform": float(chi.statistic) if chi is not None else None,
        "chi2_uniform_pvalue": float(chi.pvalue) if chi is not None else None,
        "shannon_entropy_digits_bits_descriptive_only": ent,
        "max_continuous_run": longest_run(vals.tolist()),
        "longest_repeated_substring_length": longest_repeated_substring_length(vals.tolist()),
        "repeated_12gram_types": len(repeated_grams),
        "max_12gram_multiplicity": max(repeated_grams.values()) if repeated_grams else 1,
        "repeated_12gram_examples": sorted(repeated_grams.items(), key=lambda kv: -kv[1])[:5],
        "lag1_autocorr": ac["lag_1"], "autocorr_lags_1_to_10": ac,
        "max_abs_autocorr_lag_1_to_10": {"lag": max_abs_lag[0], "value": max_abs_lag[1]},
        "max_small_period_match_fraction": {"period": max_period[0], "fraction": max_period[1]},
        "first_half_vs_second_half": half_test,
    }


def raw_physical_statistics(raw_values, segment_slices: list[tuple[int, int]] | None = None) -> dict:
    """Descriptive statistics of raw physical values, with lag-1 computed only within segments."""
    a = np.asarray(raw_values, dtype=float)
    if len(a) == 0:
        return {"raw_values": 0}
    out = {
        "raw_values": int(len(a)), "raw_min": float(np.min(a)), "raw_max": float(np.max(a)),
        "raw_mean": float(np.mean(a)), "raw_median": float(np.median(a)),
        "raw_std": float(np.std(a)), "raw_zero_or_nonpositive_count": int((a <= 0).sum()),
        "raw_distinct_values": int(len(np.unique(a))),
    }
    if segment_slices is None:
        segment_slices = [(0, len(a))]
    lags = []
    for s, e in segment_slices:
        seg = a[s:e]
        if len(seg) > 3:
            lags.append(lag_autocorr(seg, 1))
    lags = [v for v in lags if v is not None]
    out["raw_segment_lag1_autocorr_values"] = lags
    out["raw_segment_lag1_autocorr_mean"] = float(np.mean(lags)) if lags else None
    out["raw_segment_lag1_autocorr_min"] = float(np.min(lags)) if lags else None
    out["raw_segment_lag1_autocorr_max"] = float(np.max(lags)) if lags else None
    out["raw_segment_count"] = len(segment_slices)
    out["raw_note"] = "lag-1 computed only within contiguous segments; never across gaps"
    return out
