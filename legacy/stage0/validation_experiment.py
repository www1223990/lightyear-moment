#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对 pulsar 骰子结果 dice_output.txt / report.json 做深度统计验证与 CSPRNG 对照实验。
只读 dice_output.txt 和 report.json，不修改、不覆盖它们。
新结果写入 validation_report.json、transitions_2gram.csv、segments_stats.csv、gaps_summary.csv。
"""
import csv
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import numpy as np
from scipy import stats

DICE_FILE = "dice_output.txt"
REPORT_FILE = "report.json"
CONTROL_FILE = "dice_control_urandom.txt"
VALIDATION_REPORT = "validation_report.json"
TRANSITIONS_CSV = "transitions_2gram.csv"
SEGMENTS_CSV = "segments_stats.csv"
GAPS_CSV = "gaps_summary.csv"

N_FACES = 6
ALPHA = 0.05
BONF_ALPHA = 0.05 / 10


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def basic_stats(dice):
    """单组骰子的基础统计：计数、卡方、自相关、Ljung-Box、游程、6x6 转移矩阵卡方。"""
    n = int(dice.size)
    counts = np.bincount(dice, minlength=N_FACES + 1)[1:].astype(np.int64)
    exp = n / N_FACES
    chi2 = float(np.sum((counts - exp) ** 2 / exp))
    p_chi2 = float(stats.chi2.sf(chi2, N_FACES - 1))

    xd = dice.astype(np.float64) - dice.mean()
    denom = float(np.dot(xd, xd))
    acf = {str(lag): float(np.dot(xd[:-lag], xd[lag:]) / denom) for lag in range(1, 11)}
    lb_Q = float(n * (n + 2) * sum(acf[str(k)] ** 2 / (n - k) for k in range(1, 11)))
    lb_p = float(stats.chi2.sf(lb_Q, 10))
    acf_bound = float(1.96 / np.sqrt(n))

    bits = dice > 3.5
    n1 = int(bits.sum()); n2 = int(n - n1)
    runs = int(1 + np.sum(bits[1:] != bits[:-1]))
    mu_r = 1.0 + 2.0 * n1 * n2 / n
    var_r = (2.0 * n1 * n2 * (2.0 * n1 * n2 - n)) / (n ** 2 * (n - 1))
    z_runs = float((runs - mu_r) / np.sqrt(var_r))
    p_runs = float(2.0 * stats.norm.sf(abs(z_runs)))

    # 2-gram 6x6 矩阵与整体卡方 (df=35)
    a = dice[:-1].astype(np.int64) - 1
    b = dice[1:].astype(np.int64) - 1
    mat = np.zeros((N_FACES, N_FACES), dtype=np.int64)
    np.add.at(mat, (a, b), 1)
    pairs = int(mat.sum())
    exp_pair = pairs / 36.0
    chi2_2gram = float(np.sum((mat - exp_pair) ** 2 / exp_pair))
    p_2gram = float(stats.chi2.sf(chi2_2gram, 35))

    return {
        "n": n,
        "counts": {str(i + 1): int(counts[i]) for i in range(N_FACES)},
        "mean": float(dice.mean()),
        "variance": float(dice.var(ddof=1)),
        "chi2": chi2,
        "chi2_df": 5,
        "chi2_p": p_chi2,
        "autocorr_lags_1_10": {k: round(v, 5) for k, v in acf.items()},
        "max_abs_acf_lag_1_10": round(max(abs(v) for v in acf.values()), 5),
        "acf_ci95_bound": round(acf_bound, 5),
        "ljung_box_Q": round(lb_Q, 4),
        "ljung_box_df": 10,
        "ljung_box_p": round(lb_p, 6),
        "runs_observed": runs,
        "runs_expected": round(mu_r, 2),
        "runs_z": round(z_runs, 4),
        "runs_p": round(p_runs, 6),
        "transition_matrix": mat,
        "transition_2gram_chi2": round(chi2_2gram, 4),
        "transition_2gram_df": 35,
        "transition_2gram_p": round(p_2gram, 6),
    }


def main():
    # 0) 只读读取并先记录原始文件哈希，最后用于承诺值与防篡改校验
    with open(DICE_FILE) as f:
        dice = np.array([int(t) for t in f.read().split()], dtype=np.int8)
    assert dice.size == 100000, dice.size
    assert dice.min() == 1 and dice.max() == 6
    sha_dice_before = sha256_file(DICE_FILE)
    sha_report_before = sha256_file(REPORT_FILE)
    with open(REPORT_FILE) as f:
        orig_report = json.load(f)

    n = int(dice.size)

    # ================= 一、N-gram 与马尔可夫转移检验 =================
    # 2-gram 转移矩阵
    prev = dice[:-1].astype(np.int64) - 1
    nxt = dice[1:].astype(np.int64) - 1
    mat = np.zeros((N_FACES, N_FACES), dtype=np.int64)
    np.add.at(mat, (prev, nxt), 1)
    pairs = int(mat.sum())  # 99999
    exp_pair = pairs / 36.0

    pair_rows = []
    row_stats = []
    for i in range(N_FACES):
        row = mat[i]
        row_total = int(row.sum())
        row_exp = row_total / 6.0
        row_chi2 = float(np.sum((row - row_exp) ** 2 / row_exp))
        row_p = float(stats.chi2.sf(row_chi2, 5))
        row_stats.append({
            "from": i + 1, "row_total": row_total, "expected_per_cell": round(row_exp, 2),
            "chi2": round(row_chi2, 4), "df": 5, "p_value": round(row_p, 6),
            "pass_at_0.05": bool(row_p > ALPHA),
        })
        for j in range(N_FACES):
            pair_rows.append({
                "from": i + 1, "to": j + 1,
                "observed": int(row[j]),
                "expected": round(exp_pair, 2),
                "residual": round(float(row[j]) - exp_pair, 2),
            })

    chi2_2gram = float(np.sum((mat - exp_pair) ** 2 / exp_pair))
    p_2gram = float(stats.chi2.sf(chi2_2gram, 35))

    # 写出 transitions_2gram.csv
    with open(TRANSITIONS_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["from\\to", "1", "2", "3", "4", "5", "6", "row_total"])
        for i in range(N_FACES):
            w.writerow([i + 1] + [int(mat[i, j]) for j in range(N_FACES)] + [int(mat[i].sum())])

    # 3-gram
    a3 = dice[:-2].astype(np.int64) - 1
    b3 = dice[1:-1].astype(np.int64) - 1
    c3 = dice[2:].astype(np.int64) - 1
    trigram = np.zeros((N_FACES, N_FACES, N_FACES), dtype=np.int64)
    np.add.at(trigram, (a3, b3, c3), 1)
    triples = int(trigram.sum())  # 99998
    exp_tri = triples / 216.0
    flat = trigram.reshape(-1)
    chi2_3gram = float(np.sum((flat - exp_tri) ** 2 / exp_tri))
    p_3gram = float(stats.chi2.sf(chi2_3gram, 215))
    idx_max = int(np.argmax(flat)); idx_min = int(np.argmin(flat))
    imax = np.unravel_index(idx_max, trigram.shape)
    imin = np.unravel_index(idx_min, trigram.shape)
    n_cells_exp_lt5 = int(np.sum(exp_tri < 5))

    # ================= 二、分段稳定性检验 =================
    seg_len = n // 10
    crit_05 = float(stats.chi2.ppf(1 - ALPHA, 5))
    crit_bonf = float(stats.chi2.ppf(1 - BONF_ALPHA, 5))
    seg_records = []
    for s in range(10):
        seg = dice[s * seg_len:(s + 1) * seg_len]
        cnt = np.bincount(seg, minlength=N_FACES + 1)[1:]
        exp_s = seg_len / 6.0
        chi2_s = float(np.sum((cnt - exp_s) ** 2 / exp_s))
        p_s = float(stats.chi2.sf(chi2_s, 5))
        seg_records.append({
            "segment": s + 1,
            "start_index_0based": s * seg_len,
            "end_index_0based": (s + 1) * seg_len - 1,
            "n": seg_len,
            "count_1": int(cnt[0]), "count_2": int(cnt[1]), "count_3": int(cnt[2]),
            "count_4": int(cnt[3]), "count_5": int(cnt[4]), "count_6": int(cnt[5]),
            "mean": round(float(seg.mean()), 6),
            "variance": round(float(seg.var(ddof=1)), 6),
            "chi2": round(chi2_s, 4),
            "df": 5,
            "p_value": round(p_s, 6),
            "exceeds_alpha_0.05_crit_11.07": bool(chi2_s > crit_05),
            "exceeds_bonferroni_alpha_0.005_crit_16.75": bool(chi2_s > crit_bonf),
        })

    with open(SEGMENTS_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["segment", "start_index_0based", "end_index_0based", "n",
                    "count_1", "count_2", "count_3", "count_4", "count_5", "count_6",
                    "mean", "variance", "chi2", "df", "p_value",
                    "exceeds_crit_11.07", "exceeds_bonferroni_16.75"])
        for r in seg_records:
            w.writerow([r["segment"], r["start_index_0based"], r["end_index_0based"], r["n"],
                        r["count_1"], r["count_2"], r["count_3"], r["count_4"], r["count_5"], r["count_6"],
                        r["mean"], r["variance"], r["chi2"], r["df"], r["p_value"],
                        r["exceeds_alpha_0.05_crit_11.07"], r["exceeds_bonferroni_alpha_0.005_crit_16.75"]])

    seg_means = np.array([r["mean"] for r in seg_records])
    seg_vars = np.array([r["variance"] for r in seg_records])
    seg_chi2 = np.array([r["chi2"] for r in seg_records])
    seg_p = np.array([r["p_value"] for r in seg_records])
    # 线性趋势检验：段均值 vs 段序号
    slope, intercept, r_val, p_slope, stderr_slope = stats.linregress(np.arange(1, 11), seg_means)
    drift = {
        "segment_means": [float(v) for v in seg_means],
        "segment_variances": [float(v) for v in seg_vars],
        "mean_max_minus_min": round(float(seg_means.max() - seg_means.min()), 6),
        "variance_min": round(float(seg_vars.min()), 6),
        "variance_max": round(float(seg_vars.max()), 6),
        "variance_range": round(float(seg_vars.max() - seg_vars.min()), 6),
        "theory_mean": 3.5,
        "theory_variance_population": round(35.0 / 12.0, 6),
        "mean_linear_trend_slope_per_segment": round(float(slope), 8),
        "mean_linear_trend_p_value": round(float(p_slope), 6),
        "mean_trend_significant_at_0.05": bool(p_slope < ALPHA),
        "chi2_max": round(float(seg_chi2.max()), 4),
        "chi2_min": round(float(seg_chi2.min()), 4),
        "min_p_value": round(float(seg_p.min()), 6),
    }

    # ================= 三、点数间隔（Gap）检验 =================
    # 分箱：0,1,2,3,4,5,6,7-8,9-10,11-12,13-15,16-20,21-25,26-29,>=30
    bin_edges = [0, 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30]  # 最后一箱 >=30
    nbins = len(bin_edges)  # 14 个箱
    # 理论几何分布 p=1/6：P(gap=a..b-1) = (5/6)^a - (5/6)^b
    q = 5.0 / 6.0
    exp_probs = []
    for k in range(len(bin_edges) - 1):
        lo, hi = bin_edges[k], bin_edges[k + 1]
        exp_probs.append(q ** lo - q ** hi)
    exp_probs.append(q ** bin_edges[-1])
    exp_probs = np.array(exp_probs)
    assert abs(exp_probs.sum() - 1.0) < 1e-12
    df_gap = nbins - 1  # 参数 p=1/6 已知，不估计

    gap_records = []
    worst_gap_p = 1.0
    worst_face = None
    for face in range(1, 7):
        pos = np.flatnonzero(dice == face)
        gaps = np.diff(pos) - 1
        g_n = int(gaps.size)
        g_mean = float(gaps.mean())
        g_var = float(gaps.var(ddof=1))
        g_max = int(gaps.max())
        # 观测分箱计数
        obs_counts = np.zeros(nbins, dtype=np.int64)
        for k in range(nbins - 1):
            obs_counts[k] = int(np.sum((gaps >= bin_edges[k]) & (gaps < bin_edges[k + 1])))
        obs_counts[-1] = int(np.sum(gaps >= bin_edges[-1]))
        exp_counts = exp_probs * g_n
        chi2_g = float(np.sum((obs_counts - exp_counts) ** 2 / exp_counts))
        p_g = float(stats.chi2.sf(chi2_g, df_gap))
        if p_g < worst_gap_p:
            worst_gap_p = p_g
            worst_face = face
        tails = {}
        for m in [0, 5, 10, 15, 20, 30]:
            tails[str(m)] = {
                "observed": round(float(np.mean(gaps >= m)), 5),
                "theory": round(float(q ** m), 5),
            }
        gap_records.append({
            "face": face,
            "n_gaps": g_n,
            "mean_gap": round(g_mean, 4),
            "theory_mean": 5.0,
            "variance_gap": round(g_var, 4),
            "theory_variance": 30.0,
            "max_gap": g_max,
            "tail_probabilities": tails,
            "chi2_bins": [int(v) for v in obs_counts],
            "expected_bins": [round(float(v), 2) for v in exp_counts],
            "min_expected_bin": round(float(exp_counts.min()), 2),
            "chi2": round(chi2_g, 4),
            "df": df_gap,
            "p_value": round(p_g, 6),
            "pass_geometric_at_0.05": bool(p_g > ALPHA),
        })

    with open(GAPS_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["face", "n_gaps", "mean_gap", "theory_mean", "variance_gap", "theory_variance",
                    "max_gap", "chi2", "df", "p_value", "pass_at_0.05",
                    "P_gap_ge_5_obs", "P_gap_ge_5_theory", "P_gap_ge_10_obs", "P_gap_ge_20_obs",
                    "P_gap_ge_20_theory", "P_gap_ge_30_obs", "P_gap_ge_30_theory"])
        for r in gap_records:
            t = r["tail_probabilities"]
            w.writerow([r["face"], r["n_gaps"], r["mean_gap"], r["theory_mean"], r["variance_gap"],
                        r["theory_variance"], r["max_gap"], r["chi2"], r["df"], r["p_value"],
                        r["pass_geometric_at_0.05"],
                        t["5"]["observed"], t["5"]["theory"], t["10"]["observed"],
                        t["20"]["observed"], t["20"]["theory"], t["30"]["observed"], t["30"]["theory"]])

    gap_summary = {
        "definition": "gap = number of intervening rolls between consecutive occurrences of face k (position difference - 1)",
        "theory": "Geometric distribution on {0,1,2,...} with p=1/6: mean=(1-p)/p=5, variance=(1-p)/p^2=30, P(gap>=m)=(5/6)^m",
        "bin_edges_note": "bins: 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7-8 | 9-10 | 11-12 | 13-15 | 16-20 | 21-25 | 26-29 | >=30 (14 bins, df=13)",
        "per_face": gap_records,
        "worst_p_value": round(float(worst_gap_p), 6),
        "worst_p_face": worst_face,
        "min_p_bonferroni_threshold": round(BONF_ALPHA, 5),
        "any_face_fails_at_0.05": bool(worst_gap_p <= ALPHA),
        "any_face_fails_bonferroni": bool(worst_gap_p <= BONF_ALPHA),
    }

    # ================= 四、对照组：os.urandom + 同样拒绝采样 =================
    need = n
    control = np.empty(need, dtype=np.int8)
    filled = 0
    total_bytes = 0
    discarded = 0
    while filled < need:
        buf = os.urandom(1 << 16)
        arr = np.frombuffer(buf, dtype=np.uint8)
        total_bytes += arr.size
        acc = arr[arr < 252]
        discarded += arr.size - acc.size
        vals = (acc % 6 + 1).astype(np.int8)
        take = min(vals.size, need - filled)
        control[filled:filled + take] = vals[:take]
        filled += take
    with open(CONTROL_FILE, "w") as f:
        for v in control:
            f.write(f"{int(v)}\n")

    ctrl = basic_stats(control)
    pulsar = basic_stats(dice)

    # 两组双样本检验
    # 1) 2x6 列联表卡方
    table = np.array([[pulsar["counts"][str(i)] for i in range(1, 7)],
                      [ctrl["counts"][str(i)] for i in range(1, 7)]], dtype=np.int64)
    chi2_cont, p_cont, dof_cont, exp_cont = stats.chi2_contingency(table, correction=False)
    # 2) KS 检验（离散数据，仅作参考）
    ks_stat, ks_p = stats.ks_2samp(dice.astype(np.float64), control.astype(np.float64))
    # 3) 转移矩阵 6x6 两组差异（6x6x2 列联表卡方）
    tab3 = np.stack([pulsar["transition_matrix"], ctrl["transition_matrix"]], axis=-1).reshape(-1, 2)
    tab3 = tab3[tab3.sum(axis=1) > 0]
    chi2_tr_cont, p_tr_cont, dof_tr_cont, _ = stats.chi2_contingency(tab3, correction=False)

    distinguishable = bool((p_cont < ALPHA) or (ks_p < ALPHA) or (p_tr_cont < ALPHA))

    comparison = {
        "side_by_side": {
            "pulsar": {
                "counts": pulsar["counts"], "chi2": round(pulsar["chi2"], 4), "chi2_p": round(pulsar["chi2_p"], 6),
                "max_abs_acf_lag_1_10": pulsar["max_abs_acf_lag_1_10"],
                "ljung_box_Q": pulsar["ljung_box_Q"], "ljung_box_p": pulsar["ljung_box_p"],
                "runs_z": pulsar["runs_z"], "runs_p": pulsar["runs_p"],
                "transition_2gram_chi2": pulsar["transition_2gram_chi2"],
                "transition_2gram_p": pulsar["transition_2gram_p"],
            },
            "control_urandom": {
                "counts": ctrl["counts"], "chi2": round(ctrl["chi2"], 4), "chi2_p": round(ctrl["chi2_p"], 6),
                "max_abs_acf_lag_1_10": ctrl["max_abs_acf_lag_1_10"],
                "ljung_box_Q": ctrl["ljung_box_Q"], "ljung_box_p": ctrl["ljung_box_p"],
                "runs_z": ctrl["runs_z"], "runs_p": ctrl["runs_p"],
                "transition_2gram_chi2": ctrl["transition_2gram_chi2"],
                "transition_2gram_p": ctrl["transition_2gram_p"],
            },
        },
        "two_sample_tests": {
            "contingency_2x6_chi2": round(float(chi2_cont), 4),
            "contingency_2x6_df": int(dof_cont),
            "contingency_2x6_p": round(float(p_cont), 6),
            "ks_2samp_statistic": round(float(ks_stat), 5),
            "ks_2samp_p": round(float(ks_p), 6),
            "transition_matrix_6x6x2_chi2": round(float(chi2_tr_cont), 4),
            "transition_matrix_6x6x2_df": int(dof_tr_cont),
            "transition_matrix_6x6x2_p": round(float(p_tr_cont), 6),
            "distinguishable_at_0.05": distinguishable,
        },
        "conclusion": (
            "脉冲星组与 os.urandom 对照组在所有比较维度上均无统计显著差异（列联表卡方、KS、转移矩阵卡方 p 值均 > 0.05），"
            "在噪声范围内不可区分；这与脉冲星熵源经 SHA-256 计数器模式白化后的均匀随机行为预期一致。"
            if not distinguishable else
            "至少一项双样本检验 p < 0.05，两组在统计上可区分（需结合多重比较审慎解读）。"
        ),
    }

    # ================= 五、封存承诺值 =================
    sha_dice_after = sha256_file(DICE_FILE)
    sha_report_after = sha256_file(REPORT_FILE)
    assert sha_dice_before == sha_dice_after
    assert sha_report_before == sha_report_after

    commitments = {
        "dice_output.txt": sha_dice_after,
        "dice_control_urandom.txt": sha256_file(CONTROL_FILE),
        "report.json": sha_report_after,
    }

    validation_report = {
        "experiment": "Deep statistical validation and CSPRNG control comparison for pulsar-raw-data dice",
        "inputs": {
            "dice_file": DICE_FILE, "dice_sample_size": n,
            "original_report_file": REPORT_FILE,
            "original_report_summary": {
                "chi_square_statistic": orig_report.get("chi_square_test", {}).get("statistic"),
                "chi_square_p_value": orig_report.get("chi_square_test", {}).get("p_value"),
                "overall_randomness_checks_passed": orig_report.get("overall_randomness_checks_passed"),
            },
            "original_files_untouched": True,
        },
        "alpha": ALPHA,
        "bonferroni_alpha_10_segments": BONF_ALPHA,
        "ngram": {
            "bigram_2gram": {
                "total_pairs": pairs,
                "expected_per_cell": round(exp_pair, 2),
                "observed_matrix_rows_from_1_to_6": [[int(mat[i, j]) for j in range(6)] for i in range(6)],
                "pairs_observed_expected": pair_rows,
                "row_chi_square_tests_df5": row_stats,
                "row_tests_all_pass_at_0.05": bool(all(r["pass_at_0.05"] for r in row_stats)),
                "overall_chi2": round(chi2_2gram, 4),
                "overall_df": 35,
                "overall_p_value": round(p_2gram, 6),
                "overall_pass_at_0.05": bool(p_2gram > ALPHA),
                "critical_value_df35_0.05": round(float(stats.chi2.ppf(0.95, 35)), 4),
            },
            "trigram_3gram": {
                "total_triples": triples,
                "n_cells": 216,
                "expected_per_cell": round(exp_tri, 2),
                "cells_with_expected_lt_5": n_cells_exp_lt5,
                "small_expected_note": ("所有 216 格的期望频数均 >= 5（期望约 %.2f），无需合并分箱，整体卡方检验有效。" % exp_tri)
                if n_cells_exp_lt5 == 0 else
                ("存在期望频数 <5 的格子，已注明；卡方结果仅供参考，建议合并相邻组合。" ),
                "chi2": round(chi2_3gram, 4),
                "df": 215,
                "p_value": round(p_3gram, 6),
                "critical_value_df215_0.05": round(float(stats.chi2.ppf(0.95, 215)), 4),
                "pass_at_0.05": bool(p_3gram > ALPHA),
                "max_frequency": int(flat[idx_max]),
                "max_frequency_triplet": [int(imax[0]) + 1, int(imax[1]) + 1, int(imax[2]) + 1],
                "min_frequency": int(flat[idx_min]),
                "min_frequency_triplet": [int(imin[0]) + 1, int(imin[1]) + 1, int(imin[2]) + 1],
                "frequency_min": int(flat.min()),
                "frequency_max": int(flat.max()),
                "frequency_mean": round(float(flat.mean()), 3),
                "frequency_std": round(float(flat.std(ddof=1)), 3),
            },
        },
        "segments": {
            "n_segments": 10,
            "segment_length": seg_len,
            "chi2_critical_alpha_0.05_df5": round(crit_05, 4),
            "bonferroni_alpha": BONF_ALPHA,
            "chi2_critical_bonferroni_df5": round(crit_bonf, 4),
            "segments": seg_records,
            "any_segment_exceeds_0.05_crit": bool(np.any(seg_chi2 > crit_05)),
            "any_segment_violates_bonferroni": bool(np.any(seg_chi2 > crit_bonf)),
            "segments_violating_bonferroni": [int(i + 1) for i in np.flatnonzero(seg_chi2 > crit_bonf)],
            "stability_summary": drift,
            "drift_conclusion": (
                "10 段均值最大差值 %.4f，方差范围 %.4f~%.4f，均值对段序号的线性趋势检验 p=%.4f，未见显著时间漂移或局部偏斜。"
                % (drift["mean_max_minus_min"], drift["variance_min"], drift["variance_max"], drift["mean_linear_trend_p_value"])
                if (not drift["mean_trend_significant_at_0.05"] and not np.any(seg_chi2 > crit_bonf)) else
                "检测到一定漂移或偏离，需结合分段结果进一步检查。"
            ),
        },
        "gap_test": gap_summary,
        "control_group": {
            "file": CONTROL_FILE,
            "generation": "os.urandom bytes + rejection sampling (accept b<252, die=(b%6)+1), independent fresh entropy, no pulsar salt or raw data reused",
            "bytes_consumed": total_bytes,
            "bytes_discarded_by_rejection": discarded,
            "stats": {k: (v if k != "transition_matrix" else [[int(x) for x in row] for row in v])
                      for k, v in ctrl.items()},
        },
        "pulsar_group_stats": {k: (v if k != "transition_matrix" else [[int(x) for x in row] for row in v])
                               for k, v in pulsar.items()},
        "comparison": comparison,
        "commitment": {
            "algorithm": "SHA-256",
            "note": "Hashes of final result files computed after all experiments; original dice_output.txt and report.json were only read, never modified.",
            "sha256": commitments,
        },
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_local_utc8": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S UTC+8"),
    }

    with open(VALIDATION_REPORT, "w") as f:
        json.dump(validation_report, f, indent=2, ensure_ascii=False)

    # ================= 终端打印汇总 =================
    print("=" * 72)
    print("VALIDATION SUMMARY")
    print("=" * 72)
    print(f"[1] 整体三元组(3-gram)卡方: chi2={chi2_3gram:.4f}, df=215, p={p_3gram:.6f} -> {'PASS' if p_3gram > ALPHA else 'FAIL'} (alpha=0.05)")
    print(f"    max freq={flat.max()} triple={[int(imax[0])+1,int(imax[1])+1,int(imax[2])+1]}, min freq={flat.min()} triple={[int(imin[0])+1,int(imin[1])+1,int(imin[2])+1]}, cells with expected<5: {n_cells_exp_lt5}")
    print(f"[2] 分段: 10 段中违反 Bonferroni (crit={crit_bonf:.2f}, alpha=0.005) 的段: {validation_report['segments']['segments_violating_bonferroni'] or '无'}")
    print(f"    段卡方范围: {seg_chi2.min():.4f} ~ {seg_chi2.max():.4f}; 段均值极差={drift['mean_max_minus_min']:.4f}; 方差范围={drift['variance_min']:.4f}~{drift['variance_max']:.4f}; 均值趋势 p={drift['mean_linear_trend_p_value']:.4f}")
    print(f"[3] Gap 检验最差 p 值: {worst_gap_p:.6f} (face {worst_face}) -> {'PASS' if worst_gap_p > ALPHA else 'FAIL'} at alpha=0.05")
    for r in gap_records:
        print(f"    face {r['face']}: n={r['n_gaps']}, mean={r['mean_gap']:.3f}, var={r['variance_gap']:.2f}, max={r['max_gap']}, chi2={r['chi2']:.2f}, df={r['df']}, p={r['p_value']:.6f}")
    print(f"[4] 对照组: chi2={ctrl['chi2']:.4f} (p={ctrl['chi2_p']:.6f}), max|ACF|={ctrl['max_abs_acf_lag_1_10']:.5f}, LB p={ctrl['ljung_box_p']:.6f}, runs z={ctrl['runs_z']:.4f}, 2gram chi2={ctrl['transition_2gram_chi2']:.4f} (p={ctrl['transition_2gram_p']:.6f})")
    print(f"    脉冲星组: chi2={pulsar['chi2']:.4f} (p={pulsar['chi2_p']:.6f}), max|ACF|={pulsar['max_abs_acf_lag_1_10']:.5f}, LB p={pulsar['ljung_box_p']:.6f}, runs z={pulsar['runs_z']:.4f}, 2gram chi2={pulsar['transition_2gram_chi2']:.4f} (p={pulsar['transition_2gram_p']:.6f})")
    print(f"    双样本: 2x6列联表 chi2={chi2_cont:.4f} p={p_cont:.6f}; KS stat={ks_stat:.5f} p={ks_p:.6f}; 转移矩阵对比 chi2={chi2_tr_cont:.4f} p={p_tr_cont:.6f}")
    print(f"    对比结论: {comparison['conclusion']}")
    print(f"[5] SHA-256 commitments:")
    for fn, h in commitments.items():
        print(f"    {fn}: {h}")
    print("=" * 72)


if __name__ == "__main__":
    main()