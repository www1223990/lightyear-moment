#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
用脉冲星原始观测数据（PSRFITS，Parkes 64m / CSIRO DAP）生成随机骰子点数。

流程：
  1. 解析 PSRFITS 二进制表（SUBINT 扩展）中的 DATA 列（1024 bins × 288 chan × 4 pol，int16 大端）
  2. 去除直流偏置 / 固定仪器趋势（逐子积分×偏振×通道去均值）
  3. 一阶差分提取微小涨落
  4. 中位数 + MAD 剔除明显 RFI / 异常尖峰
  5. 转成原始字节流
  6. 本地私有盐 os.urandom(32) + 递增计数器 + SHA-256 计数器模式白化
  7. 拒绝采样映射为 1~6 的骰子点数（b < 252 接受，否则丢弃），生成 100,000 个
  8. 统计检验：1~6 计数、卡方检验(df=5)、自相关、游程检验
"""
import hashlib
import json
import os
import struct
import sys
from datetime import datetime, timezone

import numpy as np
from scipy import stats

RAW_PATH = "data_raw/paf_241017_160822_B02.rf"
OUT_DICE = "dice_output.txt"
OUT_REPORT = "report.json"

N_OUT = 100_000
MAD_K = 4.0  # 异常值阈值：|x - median| > 4 * 1.4826 * MAD（逐通道序列统计）


def parse_psrfits(path):
    """精简 PSRFITS 解析：读取所有 SUBINT 扩展的 DATA 列与关键元数据。"""
    with open(path, "rb") as f:
        data = f.read()

    def read_header(off):
        cards = []
        while True:
            blk = data[off:off + 2880]
            off += 2880
            for i in range(0, 2880, 80):
                cards.append(blk[i:i + 80].decode("latin1"))
            if any(c.strip() == "END" or c.startswith("END     ") for c in cards[-36:]):
                break
        kv = {}
        for c in cards:
            if "=" in c[:10]:
                k = c[:8].strip()
                v = c[10:].split("/")[0].strip().strip("'").strip()
                try:
                    if "." in v or "E" in v or "e" in v:
                        kv[k] = float(v)
                    else:
                        kv[k] = int(v)
                except ValueError:
                    kv[k] = v
        return cards, kv, off

    # primary header
    cards0, kv0, off = read_header(0)
    meta = {
        "telescop": kv0.get("TELESCOP"),
        "projid": kv0.get("PROJID"),
        "backend": kv0.get("BACKEND"),
        "frontend": kv0.get("FRONTEND"),
        "src_name": kv0.get("SRC_NAME"),
        "date_obs": kv0.get("DATE-OBS"),
        "obs_mode": kv0.get("OBS_MODE"),
        "obs_freq_mhz": kv0.get("OBSFREQ"),
        "obs_bw_mhz": kv0.get("OBSBW"),
        "obs_nchan": kv0.get("OBSNCHAN"),
        "stt_imjd": kv0.get("STT_IMJD"),
        "hdrver": kv0.get("HDRVER"),
        "fitstype": kv0.get("FITSTYPE"),
    }

    subints = []
    while off < len(data):
        cards, kv, hdr_end = read_header(off)
        if kv.get("NAXIS", 0) == 0:
            off = hdr_end
            continue
        naxis1 = int(kv.get("NAXIS1", 0))
        naxis2 = int(kv.get("NAXIS2", 0))
        datalen = naxis1 * naxis2
        if kv.get("EXTNAME") == "SUBINT":
            # 由 TFORM 计算列字节偏移
            tform = {}
            for c in cards:
                if c.startswith("TFORM"):
                    k = c[:8].strip()
                    idx = int(c[5:8])
                    val = c[10:].split("/")[0].strip().strip("'").strip()
                    tform[idx] = val
            ttype = {}
            for c in cards:
                if c.startswith("TTYPE"):
                    idx = int(c[5:8])
                    ttype[idx] = c[10:].split("/")[0].strip().strip("'").strip()
            # FITS 二进制表列顺序按 TTYPE 索引 1..TFIELDS
            nfields = int(kv["TFIELDS"])
            col_off = {}
            cur = 0
            for i in range(1, nfields + 1):
                tf = tform[i]
                code = tf[-1].upper()
                cnt = int(tf[:-1])
                size = {"D": 8, "E": 4, "J": 4, "I": 2, "B": 1, "K": 8, "A": 1, "L": 1}[code] * cnt
                col_off[ttype[i]] = (cur, size, code, cnt)
                cur += size
            assert cur == naxis1, (cur, naxis1)
            doff, dsize, dcode, dcnt = col_off["DATA"]
            nbin = int(kv["NBIN"]); nchan = int(kv["NCHAN"]); npol = int(kv["NPOL"])
            assert dcnt == nbin * nchan * npol and dsize == dcnt * 2, (dcnt, nbin, nchan, npol)
            rows = []
            for r in range(naxis2):
                base = hdr_end + r * naxis1 + doff
                a = np.frombuffer(data, dtype=">i2", count=dcnt, offset=base).astype(np.int16)
                rows.append(a.reshape(npol, nchan, nbin))
            subints.append(np.stack(rows, axis=0))  # (nsubint, npol, nchan, nbin)
            meta.setdefault("subint_meta", {})
            meta["subint_meta"] = {
                "nsubint": naxis2, "nbin": nbin, "nchan": nchan, "npol": npol,
                "data_dtype": "big-endian int16", "naxis1_bytes": naxis1,
            }
        off = hdr_end + ((datalen + 2879) // 2880) * 2880
    return np.concatenate(subints, axis=0), meta


def main():
    if not os.path.exists(RAW_PATH):
        sys.exit(f"未找到原始数据文件：{RAW_PATH}")

    raw_size = os.path.getsize(RAW_PATH)
    with open(RAW_PATH, "rb") as f:
        file_sha256 = hashlib.sha256(f.read()).hexdigest()

    cube, meta = parse_psrfits(RAW_PATH)  # (nsub, npol, nchan, nbin)
    nsub, npol, nchan, nbin = cube.shape
    n_raw_samples = cube.size

    # --- 1) 去直流偏置 / 固定仪器趋势：逐 (子积分, 偏振, 通道) 去均值，并做一阶差分 ---
    x = cube.astype(np.float64)
    x = x - x.mean(axis=-1, keepdims=True)          # 去直流偏置
    d = np.diff(x, axis=-1)                         # 一阶差分，沿脉冲相位/采样方向
    d2 = d.reshape(-1, d.shape[-1])                 # 每条 (子积分, 偏振, 通道) 时间序列一行

    # --- 2) 中位数 + MAD 剔除 RFI / 异常尖峰（逐序列统计） ---
    med_row = np.median(d2, axis=-1, keepdims=True)
    mad_row = np.median(np.abs(d2 - med_row), axis=-1, keepdims=True) * 1.4826
    keep = np.abs(d2 - med_row) <= MAD_K * mad_row
    d_clean = d2[keep]
    n_total_diff = int(d2.size)
    n_outliers = int((~keep).sum())
    med = float(np.median(d2))
    mad = float(np.median(np.abs(d2 - med)))

    # --- 3) 转成原始字节流（int16 小端） ---
    dq = np.clip(np.rint(d_clean), -32768, 32767).astype("<i2")
    raw_bytes = dq.tobytes()
    n_raw_bytes = len(raw_bytes)

    # --- 4) 盐 + 计数器 + SHA-256 计数器模式白化（盐仅存在于内存，不落盘） ---
    salt = os.urandom(32)
    chunk = 64
    need_blocks = (N_OUT * 2 + 31) // 32 + 64  # 预留余量给拒绝采样
    # 每块 H(salt || counter_be64 || 独立 raw chunk)，块间无复用
    max_blocks = n_raw_bytes // chunk
    if need_blocks > max_blocks:
        raise RuntimeError("原始字节流不足以支持所需的白化块数")
    out = bytearray()
    for i in range(need_blocks):
        rchunk = raw_bytes[i * chunk:(i + 1) * chunk]
        h = hashlib.sha256()
        h.update(salt)
        h.update(struct.pack(">Q", i))
        h.update(rchunk)
        out.extend(h.digest())
    del salt
    stream = bytes(out)
    del out
    if len(stream) < N_OUT * 2:
        raise RuntimeError("白化输出不足")

    # --- 5) 拒绝采样映射为 1~6 ---
    dice = []
    discarded = 0
    for b in stream:
        if len(dice) >= N_OUT:
            break
        if b >= 252:
            discarded += 1
            continue
        dice.append((b % 6) + 1)
    dice = np.array(dice, dtype=np.int8)
    assert dice.size == N_OUT

    # --- 6) 统计检验 ---
    counts = {str(k): int((dice == k).sum()) for k in range(1, 7)}
    expected = N_OUT / 6.0
    chi2_stat = float(sum((counts[str(k)] - expected) ** 2 / expected for k in range(1, 7)))
    dof = 5
    p_chi2 = float(stats.chi2.sf(chi2_stat, dof))
    crit = float(stats.chi2.ppf(0.95, dof))
    uniform_pass = bool(p_chi2 > 0.05)

    # 自相关（lag 1..10）
    xd = dice.astype(np.float64)
    xd = xd - xd.mean()
    denom = float(np.dot(xd, xd))
    acf = {}
    for lag in range(1, 11):
        acf[str(lag)] = float(np.dot(xd[:-lag], xd[lag:]) / denom)
    acf_ci95 = 1.96 / np.sqrt(N_OUT)
    # Ljung-Box 整体检验（lag 1..10）比逐 lag 判定更稳健，避免多重比较误报
    lb_Q = float(N_OUT * (N_OUT + 2) * sum(acf[str(k)] ** 2 / (N_OUT - k) for k in range(1, 11)))
    lb_p = float(stats.chi2.sf(lb_Q, 10))
    lb_pass = bool(lb_p > 0.05)
    lag_sig = {k: round(float(2.0 * stats.norm.sf(abs(v) * np.sqrt(N_OUT))), 4) for k, v in acf.items()}

    # 游程检验（Wald–Wolfowitz，按 >3.5 / <=3.5 二值化）
    bits = dice > 3.5
    n1 = int(bits.sum()); n2 = int(N_OUT - n1)
    runs = int(1 + np.sum(bits[1:] != bits[:-1]))
    mu_r = 1.0 + 2.0 * n1 * n2 / N_OUT
    var_r = (2.0 * n1 * n2 * (2.0 * n1 * n2 - N_OUT)) / (N_OUT ** 2 * (N_OUT - 1))
    z_runs = float((runs - mu_r) / np.sqrt(var_r))
    p_runs = float(2.0 * stats.norm.sf(abs(z_runs)))
    runs_pass = bool(p_runs > 0.05)

    overall_pass = bool(uniform_pass and lb_pass and runs_pass)

    # --- 7) 输出 ---
    with open(OUT_DICE, "w") as f:
        for v in dice:
            f.write(f"{int(v)}\n")

    report = {
        "experiment": "Pulsar raw observation data -> cryptographic whitening -> dice rolls",
        "data_source": {
            "file_name": os.path.basename(RAW_PATH),
            "file_size_bytes": raw_size,
            "file_sha256": file_sha256,
            "format": "PSRFITS (FITS binary table, SUBINT extension, DATA column: 1024 phase bins x 288 channels x 4 polarisations, big-endian int16)",
            "telescope": meta.get("telescop"),
            "source": meta.get("src_name"),
            "project_id": meta.get("projid"),
            "backend": meta.get("backend"),
            "frontend": meta.get("frontend"),
            "obs_date": meta.get("date_obs"),
            "obs_mode": meta.get("obs_mode"),
            "center_freq_mhz": meta.get("obs_freq_mhz"),
            "bandwidth_mhz": meta.get("obs_bw_mhz"),
            "archive": "CSIRO Data Access Portal (data.csiro.au), collection csiro:77994, dataObjectId 2981119v001",
            "provenance_note": "Raw Parkes 64m radio-telescope fold-mode observation file (.rf / PSRFITS), not timing residuals, not synthetic data.",
        },
        "processing": {
            "raw_int16_samples": int(n_raw_samples),
            "subints": int(nsub), "pols": int(npol), "channels": int(nchan), "phase_bins": int(nbin),
            "dc_removed": "per (subint, pol, channel) mean subtracted",
            "differencing": "first-order difference along phase-bin axis",
            "outlier_rejection": f"per-series median +/- {MAD_K} * 1.4826 * MAD (global median={med:.6g}, global MAD={mad:.6g})",
            "diff_samples_total": n_total_diff,
            "diff_samples_kept": int(d_clean.size),
            "outliers_removed": n_outliers,
            "outlier_fraction": round(n_outliers / n_total_diff, 6),
            "raw_byte_stream_bytes": n_raw_bytes,
            "whitening": "SHA-256 counter mode over private os.urandom(32) salt + counter + raw-byte chunks; salt kept in memory only and not written to any file",
            "mapping": "rejection sampling: byte b accepted if b < 252, die = (b % 6) + 1",
            "whitened_bytes_used_for_mapping": len(stream),
            "bytes_discarded_by_rejection": discarded,
        },
        "dice": {
            "sample_size": N_OUT,
            "counts": counts,
            "expected_per_face": expected,
        },
        "chi_square_test": {
            "statistic": round(chi2_stat, 4),
            "degrees_of_freedom": dof,
            "critical_value_alpha_0.05": round(crit, 4),
            "p_value": round(p_chi2, 6),
            "pass_uniformity_at_0.05": uniform_pass,
        },
        "autocorrelation": {
            "lags_1_to_10": {k: round(v, 5) for k, v in acf.items()},
            "lag1": round(acf["1"], 5),
            "max_abs_acf_lag_1_to_10": round(max(abs(v) for v in acf.values()), 5),
            "ci95_white_noise_bound": round(float(acf_ci95), 5),
            "ljung_box_Q_lags_1_to_10": round(lb_Q, 4),
            "ljung_box_p_value": round(lb_p, 6),
            "pass_ljung_box_at_0.05": lb_pass,
            "note": ("Ljung-Box overall test on lags 1-10; single-lag p<0.05 lags: " + (", ".join(f"lag{k}(p={v})" for k, v in lag_sig.items() if v < 0.05) or "none") + "; about 0.5 of 10 lags are expected to fall below 0.05 by chance under the null."),
        },
        "runs_test": {
            "method": "Wald-Wolfowitz runs test on binary sequence (die > 3.5 vs <= 3.5)",
            "runs_observed": runs,
            "runs_expected": round(float(mu_r), 2),
            "z_statistic": round(z_runs, 4),
            "p_value": round(p_runs, 6),
            "pass_at_0.05": runs_pass,
        },
        "overall_randomness_checks_passed": overall_pass,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print(json.dumps(report, indent=2, ensure_ascii=False))
    print("\nFirst 60 dice rolls:")
    print(" ".join(str(int(v)) for v in dice[:60]))


if __name__ == "__main__":
    main()