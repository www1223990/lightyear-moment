#!/usr/bin/env python3
"""Export compact deliverable CSVs: latency, new-observation-vs-digits, missing/repeat summary."""
from __future__ import annotations
import csv, json
from pathlib import Path
import numpy as np

PHASE4 = Path(__file__).resolve().parents[1]
OUT = PHASE4 / "reports"; OUT.mkdir(parents=True, exist_ok=True)


def j(rel): return json.loads((PHASE4 / rel).read_text(encoding="utf-8"))


def rows(rel):
    with (PHASE4 / rel).open(encoding="utf-8") as f: return list(csv.DictReader(f))


def write(name, data):
    if not data: return
    with (OUT / name).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(data[0].keys())); w.writeheader(); w.writerows(data)


def main():
    nm = j("NMDB/output/nmdb_quality_report.json")
    live = j("NMDB/output/nmdb_live_report.json")
    ln = j("NMDB/output/live_new_generation_summary.json")
    go = j("GOES/output/goes_quality_report.json")
    gometa = j("GOES/output/goes_raw_file_meta.json")
    goreq = j("GOES/output/goes_request_summary.json")
    gen = j("common/output/phase4_generation_summary.json")

    lat = []
    for st in ["OULU", "NAIN", "APTY"]:
        for lab in ["24h_original", "24h_revised_original", "7d_original"]:
            ms = [m for m in nm["download_meta"] if m["station"] == st and m["table"] == lab]
            if ms:
                m = ms[0]
                lat.append({"dataset": f"NMDB_NEST_{st}_{lab}", "metric": "latest_observation_to_download_s", "samples": 1,
                            "min_s": m["fetch_latency_after_latest_observation_s"], "median_s": m["fetch_latency_after_latest_observation_s"],
                            "max_s": m["fetch_latency_after_latest_observation_s"], "notes": f"download_utc={m['fetched_utc']}; latest_obs={m['last_timestamp_utc']}"})
    for src, s in live["stations"].items():
        lat.append({"dataset": f"NMDB_realtime_{src}", "metric": "http_request_latency_s", "samples": live["polls_in_log"],
                    "min_s": live["request_latency_s"]["min"], "median_s": live["request_latency_s"]["median"], "max_s": live["request_latency_s"]["max"], "notes": "polling_log all stations share HTTP latency"})
        a = s["new_row_first_seen_age_s"]
        lat.append({"dataset": f"NMDB_realtime_{src}", "metric": "new_observation_first_seen_age_s", "samples": s["new_rows"],
                    "min_s": a["min"], "median_s": a["median"], "max_s": a["max"], "notes": "observation timestamp to first poll that delivered it"})
        a = s["latest_observation_age_s"]
        lat.append({"dataset": f"NMDB_realtime_{src}", "metric": "latest_observation_age_at_poll_s", "samples": live["polls_in_log"],
                    "min_s": a["min"], "median_s": a["median"], "max_s": a["max"], "notes": "request time minus latest observation timestamp in each poll"})
    for fn, m in gometa["files"].items():
        lat.append({"dataset": f"GOES_SWPC_{fn}", "metric": "latest_time_tag_to_file_mtime_s", "samples": 1,
                    "min_s": m["file_mtime_minus_last_observation_s"], "median_s": m["file_mtime_minus_last_observation_s"],
                    "max_s": m["file_mtime_minus_last_observation_s"], "notes": f"mtime={m['mtime_utc']}; latest={m['last_time_tag_utc']}"})
    for src, s in goreq["sources"].items():
        lat.append({"dataset": f"GOES_SWPC_request_{src}", "metric": "http_request_latency_s", "samples": s["polls"],
                    "min_s": s["request_latency_s"]["min"], "median_s": s["request_latency_s"]["median"], "max_s": s["request_latency_s"]["max"], "notes": f"HTTP200={s['http_200_rate']}"})
        a = s["latest_observation_age_s"]
        lat.append({"dataset": f"GOES_SWPC_request_{src}", "metric": "latest_observation_age_at_poll_s", "samples": s["polls"],
                    "min_s": a["min"], "median_s": a["median"], "max_s": a["max"], "notes": f"final_latest={s['final_latest_time_tag_utc']}"})
    write("data_update_latency.csv", lat)

    nv = []
    for src, s in ln["sources"].items():
        nv.append({"source": src, "new_observations": s["new_observations_total"], "poll_batches_with_new": s["distinct_poll_batches_with_new"],
                   "segments": s["segments_started_total"], "blocks_hashed": s["blocks_hashed_total"],
                   "whitened_bytes_total": s["whitened_bytes_total_generated"], "whitened_bytes_pending": s["whitened_bytes_pending_after"],
                   "digits_generated": s["digits_generated"], "supported_1000": s["requested_1000_supported"], "supported_10000": s["requested_10000_supported"],
                   "output_txt": s["output_txt_file"] or "", "note": "live-new only; baseline/historical/repeats excluded; no padding"})
    write("new_observations_vs_digits.csv", nv)

    io = []
    for src, s in gen["sources"].items():
        o10 = s["outputs"]["10000"]; fs = s["state_final_summary"]
        io.append({"source": src, "input_observations": fs["raw_values_ingested_total"], "segments": fs["segments_total"],
                   "blocks_hashed": fs["blocks_hashed_total"], "counter_start": 0, "counter_end_exclusive": o10["counter_end_exclusive"],
                   "digits_1000": 1000, "digits_10000": 10000,
                   "txt_1000": s["outputs"]["1000"]["file"], "sha256_1000": s["outputs"]["1000"]["sha256_file"],
                   "txt_10000": o10["file"], "sha256_10000": o10["sha256_file"]})
    write("input_vs_output_all_sources.csv", io)

    md = []
    for st in ["OULU", "NAIN", "APTY"]:
        for lab in ["24h_original", "7d_original"]:
            s = nm["stats"][f"{st}_{lab}"]
            md.append({"dataset": f"NMDB_{st}_{lab}", "requested_slots": s["requested_minute_slots"], "valid_rows": s["rows_in_window"],
                       "missing_minutes": s["missing_minutes_vs_requested_window"], "gaps": s["gaps_count"], "segments": s["segments_count"],
                       "invalid_zero_rows": 0, "duplicate_timestamps": 0, "notes": "Original countrate; no interpolation"})
    for src, s in go["sources"].items():
        md.append({"dataset": src, "requested_slots": s["expected_minute_slots_first_to_last"], "valid_rows": s["valid_rows_positive_unflagged"],
                   "missing_minutes": s["expected_minute_slots_first_to_last"] - s["valid_rows_positive_unflagged"], "gaps": s["gaps_count"], "segments": s["segments_count"],
                   "invalid_zero_rows": s["zero_flux_rows"], "duplicate_timestamps": s["duplicate_timestamps"],
                   "notes": "invalid zero/electron-flagged rows excluded; absent slots counted; no interpolation"})
    write("missing_and_repeat_summary.csv", md)

    # standalone missing/repeat report
    L = ["# 第四阶段数据缺失、重复与无效记录报告", "", "数据来源均为公开真实观测；缺失不插值，重复旧记录不重复进入生成器。", ""]
    L += ["## NMDB 历史缺失与分段", "", "| 数据集 | 请求分钟槽 | 有效行 | 缺失分钟 | 缺口数 | 连续段数 |", "|---|---:|---:|---:|---:|---:|"]
    for st in ["OULU", "NAIN", "APTY"]:
        for lab in ["24h_original", "7d_original"]:
            x = nm["stats"][f"{st}_{lab}"]
            L.append(f"| {st} {lab} | {x['requested_minute_slots']} | {x['rows_in_window']} | {x['missing_minutes_vs_requested_window']} | {x['gaps_count']} | {x['segments_count']} |")
    L += ["", "NAIN 24h 缺口明细：", "", "| 缺口前 UTC | 缺口后 UTC | 间隔秒 | 缺失分钟 |", "|---|---|---:|---:|"]
    for g in nm["stats"]["NAIN_24h_original"]["gaps"]:
        L.append(f"| {g['after_utc']} | {g['before_utc']} | {g['gap_seconds']} | {g['missing_minutes']} |")
    L += ["", "7d 全部缺口见 `NMDB/output/nmdb_history_gaps.csv`。", "", "## NMDB 24h Original vs Revised Original 对照", "", "| 站点 | Original行 | Revised行 | 共同时间戳 | 差异值数 | 最大绝对差 | 逐值完全相同 |", "|---|---:|---:|---:|---:|---:|---|"]
    for c in nm["original_vs_revised_24h"]:
        L.append(f"| {c['station']} | {c['original_rows']} | {c['revised_rows']} | {c['common_timestamps']} | {c['differing_values']} | {c['max_abs_diff']} | {c['values_identical']} |")
    L += ["", "## NMDB 实时基线 / 新观测 / 重复旧记录", "", "| 站点 | 基线行数（历史） | 新观测数 | 重复旧记录下载累计 | 新时间戳重复数 |", "|---|---:|---:|---:|---:|"]
    for st in ["OULU", "NAIN", "APTY"]:
        x = live["stations"][st]
        L.append(f"| {st} | {x['baseline_rows']} | {x['new_rows']} | {x['repeated_old_rows_downloaded_total']} | {x['new_duplicate_timestamps']} |")
    L += ["", "重复旧记录仅计数，不追加到 `live/new/`；基线单独保存在 `live/baseline/`，不算新观测。", "", "## GOES XRS-B 无效/零值与缺失", "", "| 来源 | XRS-B总行 | 有效行 | 零值行 | 缺失时间槽 | 缺口数 | 段数 | 重复时间戳 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for src, x in go["sources"].items():
        L.append(f"| {src} | {x['total_xrsb_rows']} | {x['valid_rows_positive_unflagged']} | {x['zero_flux_rows']} | {x['absent_timestamp_slots']} | {x['gaps_count']} | {x['segments_count']} | {x['duplicate_timestamps']} |")
    L += ["", "GOES-19 零值块（全部排除、不插值）：", "", "| 起始 UTC | 结束 UTC | 分钟数 | flag=true行 | 未标记行 |", "|---|---|---:|---:|---:|"]
    for b in go["sources"]["GOES19_XRSB"]["zero_blocks"]:
        L.append(f"| {b['start_utc']} | {b['end_utc']} | {b['minutes']} | {b['flagged_electron_contamination']} | {b['unflagged_rows']} |")
    L += ["", "GOES-19 零值中 1434/1435 行带 `electron_contaminaton=true`；剩余 1 行是 2026-12-21T04:30Z 未标记零值，两者都作为无效/缺失处理。GOES-18 无零值。", "", "## 无效/重复处理原则", "", "- 原始观测值不修改；重复值保留，作为源量化/重复性质记录。", "- 缺失分钟、GOES 零值/受电子污染行、缺失槽均不插值、不进入生成器。", "- 同一时间戳只允许进入一次；重新下载的旧记录不重复消耗计数器。", ""]
    (OUT / "缺失与重复记录报告.md").write_text("\n".join(L), encoding="utf-8")

    print("wrote reports CSVs")


if __name__ == "__main__":
    main()