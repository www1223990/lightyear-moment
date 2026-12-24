#!/usr/bin/env python3
"""Build phase4 final Markdown report from verified JSON/CSV outputs."""
from __future__ import annotations
import csv, json
from pathlib import Path

PHASE4 = Path(__file__).resolve().parents[1]
R = PHASE4 / "reports"


def j(rel): return json.loads((PHASE4 / rel).read_text(encoding="utf-8"))


def rows(rel):
    with (PHASE4 / rel).open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def f(x, n=3):
    if x is None: return "—"
    if isinstance(x, str): return x
    try: return f"{float(x):.{n}f}"
    except Exception: return str(x)


def pct(x, n=1):
    if x is None: return "—"
    return f"{100*float(x):.{n}f}%"


def main():
    nm = j("NMDB/output/nmdb_quality_report.json")
    live = j("NMDB/output/nmdb_live_report.json")
    live_new = j("NMDB/output/live_new_generation_summary.json")
    go = j("GOES/output/goes_quality_report.json")
    gometa = j("GOES/output/goes_raw_file_meta.json")
    goreq = j("GOES/output/goes_request_summary.json")
    ent = j("entropy/entropy_initial_assessment.json")
    gen = j("common/output/phase4_generation_summary.json")
    tests = j("common/logs/consistency_and_state_tests.json")
    dstats = rows("common/output/digit_statistics_phase4.csv")
    nmstats = rows("NMDB/output/nmdb_live_stats.csv")
    batches = rows("NMDB/output/live_new_batches.csv")
    history_stats = nm["stats"]
    comp = nm["original_vs_revised_24h"]
    meta_index = nm["download_meta"]
    sess = live.get("sessions_recorded_in_state", [])
    actual_min = live["actual_monitoring_seconds_first_to_last_request"] / 60.0
    live_start = live.get("run_start_utc")
    live_end = live["sessions_recorded_in_state"][-1].get("ended_utc") if live.get("sessions_recorded_in_state") else None
    # last poll time fallback
    last_poll_req = None
    poll_rows = rows("NMDB/live/polling_log.csv")
    if poll_rows: last_poll_req = poll_rows[-1]["request_started_utc"]

    L = []
    A = L.append
    A("# 第四阶段：多源随机数字生成器长期运行实验报告")
    A("")
    A(f"生成时间（UTC）：{live.get('created_utc')}  " )
    A("项目目录：`/home/user/Doubao/chats/38461728159424770/phase4/`  ")
    A("核心原则：只使用公开、免费、真实观测数据；不申请内部权限；不模拟数据、不插值缺失、不修改原始观测值、不为通过统计检验改数据；保留已验证的生成算法。")
    A("")
    A("## 0. 结论摘要与限制先行")
    A("")
    A("- **算法与接口保持不变**：沿用 `sha256_counter_whiten_v2` 与 `generate_dice`，输入编码保持 IEEE-754 binary64 小端（`<f8`, 8 字节/值）；仅完善状态管理、输入源管理和无效值过滤。")
    A("- **生成器一致性测试通过**：五源 × 1000/10000 共 10 组“一次性输入 vs 分批输入”逐字符完全一致；独立子进程状态恢复后计数器连续（420 → 1260）且输出一致；算法等价于原 `sha256_counter_whiten_v2` / `generate_dice`；`all_pass = true`。")
    A(f"- **NMDB 实时采集**：本时段实际连续轮询 **{actual_min:.1f} 分钟**（{live['polls_in_log']} 次请求，HTTP 200 率 {pct(live['http_200_rate'])}），不是 24 小时连续实时轮询。基线 1 小时窗口已单独保存并标记为历史；期间三站分别新增 **{live['stations']['OULU']['new_rows']} / {live['stations']['NAIN']['new_rows']} / {live['stations']['APTY']['new_rows']}** 条真实新观测（OULU / NAIN / APTY）；旧记录重复下载只计数、不进入新数据。")
    A("- **24 小时真实观测窗口的说明**：另从 NMDB NEST 下载了完整 24 小时真实历史观测（2026-12-23 03:00 → 2026-12-24 03:00 UTC，三站 Original）。这是真实的 24 小时观测记录，但**不是**本次实时轮询连续运行 24 小时。受单次会话环境时长限制，实时轮询仅完成了上述分钟级时段；脚本状态可恢复，可后续分段继续累计。本报告不宣称已达到 24 小时连续实时监测。")
    A("- **NMDB 数据质量**：OULU、APTY 在 24h 与 7d 窗口均无缺失；NAIN 24h 缺 10 分钟（4 个缺口），7d 缺 3982 分钟（16 个缺口、17 个连续段）。24h 窗口的 Revised Original 与 Original 三站逐值完全相同（差异数 0）。所有缺失均未插值。三站 countrate 均为 3 位小数，重复值较多（例如 OULU 24h distinct/valid=516/1441）。")
    A("- **GOES XRS-B**：仅把 GOES-18/19 XRS-B（0.1–0.8 nm）作为 XRS 来源；GOES-19 出现 **1435** 行 `flux == 0`（其中 1434 行 `electron_contaminaton=true` 且 `observed_flux==0`；另有 1 行为 2026-12-21T04:30Z 未标记零值）。这些行全部按无效/缺失排除、不插值、不进入生成器；GOES-18 无零值。")
    A("- **物理熵**：只做了初步描述性评估。raw 数据有明显时间相关、量化和分布漂移；例如 GOES-18/19 lag-1 约 0.992/0.991，按 AR(1) 启发式有效独立观测约 39/36（7 天原始 10077/8641 行）；NMDB 7d 也呈强自相关。**未计算 min-entropy 或 entropy rate，不能把 float64 的 64 位表示长度或 SHA-256 的 256 位输出长度当作物理熵；统计检验通过也不等于物理真随机性或不可预测性已证明。**")
    A("")
    A("## 1. 四类内容的明确区分")
    A("")
    A("| 类别 | 本实验中的具体对象 | 说明 |")
    A("|---|---|---|")
    A("| 真实物理观测数据 | NMDB 三个监测站（OULU、NAIN、APTY）1 分钟宇宙射线中子计数率；GOES-18/19 XRS-B 仪器辐射通量测量 | 原始观测来自公开台站/卫星；本实验未修改任何原始值 |")
    A("| 业务/科研处理数据产品 | NMDB NEST `Original`（uncorrected）与 `Revised Original`；NOAA SWPC 业务 JSON 1 分钟平均 XRS-B | `Original` 仍可能经实时 QC 修订；SWPC JSON 是业务 1 分钟平均产品，**不是** NCEI 科学级 1 秒 L2 数据；Revised 只作为对照 |")
    A("| 计算机生成的派生数字 | `*_dice_*.txt`、状态文件、统计表、图表、测试结果 | 由真实观测经白化与拒绝采样派生；统计均匀性是后处理输出性质，不证明源熵 |")
    A("| 尚未验证的物理熵 | 各源可用独立观测数量、熵率、min-entropy、不可预测性 | 本报告只给描述性指标与启发式 N_eff；**未验证物理熵数量，未证明不可预测性** |")
    A("")
    A("## 2. 数据来源、下载时间与更新延迟")
    A("")
    A("- **NMDB NEST**：`https://www.nmdb.eu/nest/draw_graph.php`，`tabchoice=ori`（Original，`dtype=uncorrected`）或 `revori`（Revised Original 对照）；7d 窗口 `2026-12-17 03:00 → 2026-12-24 03:00 UTC`；24h 窗口 `2026-12-23 03:00 → 2026-12-24 03:00 UTC`；输出 ASCII、`yunits=0`。9 个请求全部成功；原始 HTML 保存在 `NMDB/raw/`。")
    A("- **NMDB realtime**：`https://www.nmdb.eu/rt/realtime.txt`，每 30 秒请求一次，UTC 时间戳；原始快照 gzip 保存在 `NMDB/live/raw/`。")
    A("- **GOES SWPC**：`https://services.swpc.noaa.gov/json/goes/primary/xrays-7-day.json`（GOES-18）与 `.../secondary/xrays-7-day.json`（GOES-19），2026-12-24 重新下载当前 7 天业务产品；原始 JSON 保存在 `GOES/raw/`。产品说明见 `https://www.swpc.noaa.gov/products/goes-x-ray-flux`（SWPC 页面说明 6 小时/3 天图包含 1 分钟平均，并说明校准/卫星食期间可能出现 dropout）。")
    A("")
    A("### 2.1 原始文件与下载时延迟")
    A("")
    A("| 数据对象 | 文件 | 最新观测时间 (UTC) | 下载/文件时间 (UTC) | 观测时间到下载的延迟 |")
    A("|---|---|---|---|---|")
    for st in ["OULU", "NAIN", "APTY"]:
        for lab in ["24h_original", "24h_revised_original", "7d_original"]:
            ms = [m for m in meta_index if m["station"] == st and m["table"] == lab]
            if ms:
                m = ms[0]
                A(f"| NMDB NEST {st} {lab} | `NMDB/historical/{st}_{lab}.csv` | {m['last_timestamp_utc']} | {m['fetched_utc']} | {f(m['fetch_latency_after_latest_observation_s'],1)} s（约 {f(m['fetch_latency_after_latest_observation_s']/60,1)} 分钟） |")
    for fn, meta in gometa["files"].items():
        A(f"| GOES SWPC {fn} | `GOES/raw/{fn}` | {meta['last_time_tag_utc']} | {meta['mtime_utc']} | {f(meta['file_mtime_minus_last_observation_s'],1)} s（约 {f(meta['file_mtime_minus_last_observation_s']/60,1)} 分钟） |")
    A("")
    A("说明：NEST 下载的文件最新观测通常停在查询窗口末端前约 40–45 分钟；realtime.txt 的最新观测延迟显著更小（实时会话中位约 3–4 分钟，见第 4 节）。两类延迟不可混为一谈。")
    A("")
    A("## 3. NMDB 历史数据质量审计")
    A("")
    A("### 3.1 24h 与 7d 汇总（Original）")
    A("")
    A("| 站点/表 | 有效行 | 缺失分钟 | 缺口数/段数 | 不同值 | 重复值超额比例 | 相邻相等比例 | 最长同值连续 | 段内 lag-1 | AR(1) 启发式 N_eff | 前/后半 KS | 分位窗口均值 Q1→Q4 |")
    A("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for st in ["OULU", "NAIN", "APTY"]:
        for lab in ["24h_original", "7d_original"]:
            s = history_stats[f"{st}_{lab}"]
            qm = " → ".join(f"{w['mean']:.2f}" for w in s["time_windows_quartiles"])
            A(f"| {st} {lab} | {s['rows_in_window']} | {s['missing_minutes_vs_requested_window']} | {s['gaps_count']}/{s['segments_count']} | {s['distinct_values']} | {pct(s['repeated_value_excess_ratio'],2)} | {pct(s['adjacent_equal_ratio'],2)} | {s['longest_continuous_same_value']} | {f(s['lag1_within_segments_pooled'],4)} | {f(s['effective_independent_n_ar1_sum'],1)} | {f(s['first_half_vs_second_half_KS'],4)} (p={f(s['first_half_vs_second_half_KS_p'],3)}) | {qm} |")
    A("")
    A("- **缺失**：OULU、APTY 在 24h 与 7d 均 0 缺失；NAIN 24h 请求 1441 分钟槽，实际 1431 行，缺 10 分钟、4 个缺口、5 个连续段；NAIN 7d 请求 10081 槽，实际 6099 行，缺 3982 分钟、16 个缺口、17 个连续段。没有任何插值。")
    A("- **修订对照**：24h Original 与 Revised Original 三站均为相同时间戳、相同取值；差异数 0，最大绝对差 0。")
    A("- **量化与重复**：三站 countrate 全部为 3 位小数字符串；最小正步长约 0.016 / 0.010 / 0.017 counts/s（OULU/NAIN/APTY），反映计数率舍入/量化。重复值超额比例 24h 为 40%–64%，7d 为 62%–87%；相邻完全相同比例很低（≈0.2% 或更低），最长同值连续仅 2（24h/7d 均如此）。")
    A("- **时间相关与分布变化**：24h 窗口 OULU 有上升趋势、NAIN 持续下降、APTY 上升；前后半 KS 均显著；7d 四段分位均值也不同（例如 OULU 101.5/97.5/102.6/94.3）。这说明原始计数率非平稳、存在日变化/天气/仪器响应等影响，单一窗口的统计量不能外推为稳定熵源。")
    A("- **N_eff 说明**：表中 `N_eff = Σ段内 n*(1-r1)/(1+r1)` 只是线性 AR(1) 近似；对非平稳、趋势、量化的真实数据并非严格有效样本量，更不是熵位数。例如 NAIN 7d 的 N_eff（3926.6）甚至高于其不同取值数（2335），正说明该启发式不能当作物理熵估计，仅作描述性参考。")
    A("")
    A("![NMDB 24h Original](../NMDB/output/plots/nmdb_24h_original.png)")
    A("")
    A("![NMDB 7d Original](../NMDB/output/plots/nmdb_7d_original.png)")
    A("")
    A("![NMDB quartile distributions](../NMDB/output/plots/nmdb_quartile_distributions.png)")
    A("")
    A("### 3.2 NAIN 缺失分段（不填充）")
    A("")
    A("NAIN 24h 的缺口：")
    A("")
    A("| 缺口前 UTC | 缺口后 UTC | 间隔秒 | 缺失分钟 |")
    A("|---|---|---:|---:|")
    for g in history_stats["NAIN_24h_original"]["gaps"]:
        A(f"| {g['after_utc']} | {g['before_utc']} | {g['gap_seconds']} | {g['missing_minutes']} |")
    A("")
    A("7d 的 16 个缺口完整列表见 `NMDB/output/nmdb_history_gaps.csv`；生成器始终按缺口切分独立段，绝不跨缺口拼接时间序列。24h NAIN 5 段长度见 `NMDB/output/nmdb_history_segments.csv`。")
    A("")
    A("## 4. NMDB 实时长期采集实测（30 秒轮询）")
    A("")
    A("### 4.1 采集协议与分类规则")
    A("")
    A("1. 首次启动先完整保存滚动 1 小时 `realtime.txt` 作为**基线**（`origin=baseline`），全部标记为历史记录，不计入本次新观测。")
    A("2. 之后每 30 秒请求；只有 `observation_timestamp > run_start_utc` 且此前从未在基线/新数据中出现过的时间戳，才写入 `NMDB/live/new/<站点>.csv`（`origin=new`）。")
    A("3. 同一时间戳再次下载到，或时间戳 ≤ `run_start_utc` 的行，只计入 `*_old_rows_in_file`，绝不追加到新数据，也不进入生成器。")
    A("4. 每个站点独立文件，不跨站拼接；缺失分钟不插值、不补行；每 poll 记录 HTTP 状态、请求时间、字节数、sha256、最新观测时间、延迟；状态原子保存到 `live_state.json`，支持重启续采与 `--fresh` 归档后新开会话。")
    A("")
    A("### 4.2 本时段实际采集结果")
    A("")
    A(f"- 会话：`{sess[-1]['session_id'] if sess else 'S1'}`；开始 `{live_start}`；首个请求（基线）约 `{live['baseline_captured_utc']}`；最后请求 `{last_poll_req}`；实际跨度 **{actual_min:.2f} 分钟**（会话目标 {sess[-1].get('duration_minutes_target') if sess else '—'} 分钟；状态中记录的实际秒数 {sess[-1].get('actual_duration_seconds') if sess else '—'} s）。")
    A(f"- 请求：`polling_log.csv` 共 {live['polls_in_log']} 行；HTTP 状态计数 `{live['http_status_counts']}`；HTTP 200 率 {pct(live['http_200_rate'])}；请求延迟 min/median/max = {f(live['request_latency_s']['min'],3)} / {f(live['request_latency_s']['median'],3)} / {f(live['request_latency_s']['max'],3)} s；轮询间隔中位数 {f(live['request_interval_s']['median'],2)} s。")
    A("")
    A("| 站点 | 基线行数（1h 窗口） | 基线时间范围 UTC | 本次新观测数 | 新观测时间范围 UTC | 重复旧记录下载累计 | 每次 poll 新行分布 | 新观测首次发现年龄 中位/范围 (s) | 新时间戳重复数 |")
    A("|---|---:|---|---:|---|---:|---|---|---:|")
    for st in ["OULU", "NAIN", "APTY"]:
        s = live["stations"][st]
        age = s["new_row_first_seen_age_s"]
        A(f"| {st} | {s['baseline_rows']} | {s['baseline_first_timestamp_utc']} → {s['baseline_last_timestamp_utc']} | {s['new_rows']} | {s['new_first_timestamp_utc']} → {s['new_last_timestamp_utc']} | {s['repeated_old_rows_downloaded_total']} | {s['new_rows_per_poll_distribution']} | {f(age['median'],1)} / {f(age['min'],1)}–{f(age['max'],1)} | {s['new_duplicate_timestamps']} |")
    A("")
    A("说明：")
    A("- 基线文件 `NMDB/live/baseline/<站点>.csv` 是首轮下载的滚动 1 小时真实观测（OULU 69 行、NAIN 67 行、APTY 69 行），仅作历史基线，不进入 live-new 生成实验。")
    A("- 每轮下载的 `total_rows` 约 2 千行（三站合计）；其中绝大多数是重复旧记录，累计重复旧行下载量见上表；它们只计数、不重复处理。")
    A("- 本次新观测的“首次发现年龄”（观测时间到首次被本次轮询发现）中位数约 2–4 分钟；每站每 poll 通常 0 或 1 条新行，符合 1 分钟产品 + 30 秒轮询 + 数据发布延迟的预期。")
    A("- **未达到 24 小时连续实时轮询**：本时段实际只有上述 {:.1f} 分钟。`live_state.json` 保留了 `seen_timestamps`、轮询计数与会话记录，可再次执行 `live_collect.py` 续采并累计；没有用任何模拟数据填补没有新记录的时间段。".format(actual_min))
    A("")
    A("![NMDB live progress](../NMDB/output/plots/nmdb_live_progress.png)")
    A("")
    A("![NMDB live observation age](../NMDB/output/plots/nmdb_live_observation_age.png)")
    A("")
    A("### 4.3 仅真实新增观测的 live-new 生成实验")
    A("")
    A("使用独立状态目录 `common/state_live_new/`，设置 `PHASE4_NMDB_DATA_MODE=live_new_only`，加载器只读取 `NMDB/live/new/<站点>.csv`；基线、7d 历史数据、重复旧下载均不参与。按每个 poll 首次发现的新观测组成批次，按时间顺序逐批 `ingest_source_queue`（count=0，仅入队/白化），记录每批物理输入量、哈希块数；最后仅生成白化池实际可支持的数字数量，不足 1000/10000 时不补齐、不重复输入、不循环。")
    A("")
    A("| 站点 | 新观测输入量 | 含新观测的批次 | 新建段数 | 哈希块总数 | 白化字节总量 | 剩余白化池字节 | 可支持并已生成数字数 | 是否达到 1000/10000 | 输出文件 |")
    A("|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for src, s in live_new["sources"].items():
        A(f"| {src} | {s['new_observations_total']} | {s['distinct_poll_batches_with_new']} | {s['segments_started_total']} | {s['blocks_hashed_total']} | {s['whitened_bytes_total_generated']} | {s['whitened_bytes_pending_after']} | {s['digits_generated']} | 1000: {s['requested_1000_supported']} / 10000: {s['requested_10000_supported']} | `{s['output_txt_file'] or '无（不足 1 个 64 字节块）'}` |")
    A("")
    A("每批详情见 `NMDB/output/live_new_batches.csv` 与 `NMDB/output/live_new_generation_summary.json`；若某站新观测不足 64 字节（1 个白化输入块），剩余字节明确留在 pending raw 状态，生成数字数为 0，不把不足一字节块的观测伪装成输出。由于本时段新观测只有几十条，三站均远不足以生成 1000 或 10000 个数字；这正是“新观测不足不得重复输入补齐”的直接体现。")
    A("")
    A("## 5. GOES XRS-B 专项质量检查与 GOES-19 零值定义")
    A("")
    A("### 5.1 产品性质与零值业务含义")
    A("")
    A("- 使用 NOAA SWPC 业务 JSON 7 天 XRS 产品（GOES-18 primary、GOES-19 secondary），是 **operational 1-minute averages**，**不标记为科学级 1 秒数据**。SWPC 页面明确 6 小时/3 天图含 1 分钟平均，并说明校准与卫星食期间会有 dropout。")
    A("- 当前 SWPC JSON 每行包含 `flux`、`observed_flux`、`electron_correction`、`electron_contaminaton`（原文拼写如此）。GOES-19 XRS-B 共 10076 行，其中 1435 行 `flux==0.0`：1434 行同时 `electron_contaminaton=true` 且 `observed_flux==0.0`；余下 1 行为 `2026-12-21T04:30:00Z`，`flux=observed_flux=electron_correction=0`、flag=false（未标记的零值/掉线哨兵）。")
    A("- **判定**：所有 `flux <= 0` 或 `electron_contaminaton=true` 的行均视为无效/缺失业务值，不进入生成器、不插值；GOES-19 的 4 段零值块为 2026-12-21 02:02–04:05（124 分钟，全部 flagged）、2026-12-21 04:30（1 分钟，未 flagged）、2026-12-22 02:02–21:47（1186 分钟，全部 flagged）、2026-12-23 02:02–04:05（124 分钟，全部 flagged）。GOES-18 同窗口零值为 0。")
    A("- **证据边界**：上述字段级解释基于 SWPC 公开产品页的 1 分钟平均/dropout 说明 + 实际 JSON 中 `observed_flux`、`electron_correction`、`electron_contaminaton` 与 `flux` 的对应关系（前 5000 行 `flux -(observed_flux - electron_correction)` 最大绝对差约 5.15e-14）；未在公开文档中找到专门逐字段定义该 JSON schema 的官方说明，因此报告不把字段含义夸大为正式标准条文。")
    A("")
    A("### 5.2 质量统计")
    A("")
    A("| 指标 | GOES-18 XRS-B | GOES-19 XRS-B |")
    A("|---|---:|---:|")
    def pair(k, fmt=None):
        a = go["sources"]["GOES18_XRSB"].get(k); b = go["sources"]["GOES19_XRSB"].get(k)
        if fmt: return fmt(a), fmt(b)
        return (f(a) if isinstance(a, float) else str(a)), (f(b) if isinstance(b, float) else str(b))
    for label, key, fmt in [
        ("XRS-B 总行数", "total_xrsb_rows", None), ("有效正值且未标记行数", "valid_rows_positive_unflagged", None),
        ("缺失时间戳槽（首尾之间）", "absent_timestamp_slots", None), ("零值行数", "zero_flux_rows", None),
        ("负值行数", "negative_flux_rows", None), ("electron_contaminaton=true 行数", "electron_contaminaton_true_rows", None),
        ("零值且 flag=true", "zero_with_flag_true", None), ("零值且 flag=false", "zero_with_flag_false", None),
        ("正值但 flag=true", "positive_with_flag_true", None), ("缺口数/连续段数", None, None),
        ("不同有效取值数", "distinct_valid_values", None), ("重复值超额比例", "repeated_value_excess_ratio", lambda x: pct(x, 2)),
        ("相邻相等比例", "adjacent_equal_ratio", lambda x: pct(x,2)), ("最长同值连续", "longest_continuous_same_value", None),
        ("段内 lag-1", "lag1_within_segments", lambda x: f(x,4)), ("段内 lag-60", "lag60_within_segments", lambda x: f(x,4)),
        ("最小正值", "valid_min", lambda x: f"{x:.4e}" if x is not None else "—"),
        ("最大正值", "valid_max", lambda x: f"{x:.4e}" if x is not None else "—"),
        ("最小非零绝对步长", "min_positive_nonzero_abs_step", lambda x: f"{x:.4e}" if x is not None else "—"),
        ("前/后半 log10 KS", "first_half_vs_second_half_log10_KS", lambda x: f(x,4)),
        ("前/后半 log10 KS p", "first_half_vs_second_half_log10_KS_p", lambda x: f(x,3)),
        ("top10% 均值 / 其余90% 均值", None, None),
    ]:
        if key is None and label == "缺口数/连续段数":
            a = f"{go['sources']['GOES18_XRSB']['gaps_count']} / {go['sources']['GOES18_XRSB']['segments_count']}"
            b = f"{go['sources']['GOES19_XRSB']['gaps_count']} / {go['sources']['GOES19_XRSB']['segments_count']}"
        elif key is None:
            a = f"{go['sources']['GOES18_XRSB']['top10_to_rest_ratio']:.2f}×"; b = f"{go['sources']['GOES19_XRSB']['top10_to_rest_ratio']:.2f}×"
        else:
            a, b = pair(key, fmt)
        A(f"| {label} | {a} | {b} |")
    A("")
    A("- GOES-18：10077 行全部有效，1 个时间槽缺失，分为 2 段（最长 9083、最短 994 值）；有效取值 10072 个，仅 5 次重复值超额；相邻相等 0；lag-1=0.9923，lag-60=0.7947；前后半 log10 KS=0.382（p≈0）。")
    A("- GOES-19：10076 行中 1435 行零值无效、8641 行有效正值；另有 2 个缺失时间槽；共 7 段；有效取值 8638 个，重复值超额 0.035%；相邻相等 0；lag-1=0.9910，lag-60=0.8217；前后半 log10 KS=0.243（p=3.03e-112）。")
    A("- 两星通量分布都受太阳活动强烈影响：top10% 均值是其余 90% 的 2.31×（GOES-18）和 2.58×（GOES-19）；时间窗口/日间均值变化明显（日统计见 `GOES/output/goes_xrsb_daily_stats.csv`，6 小时窗口见 `goes_xrsb_time_windows.csv`）。这说明原始 GOES 通量高度平滑且非平稳，尽管几乎每个浮点值都不同，也不代表每个值提供独立熵。")
    A("")
    A("![GOES XRS-B quality](../GOES/output/plots/goes_xrsb_flux_quality.png)")
    A("")
    A("### 5.3 GOES 网络请求与数据延迟")
    A("")
    if goreq and goreq.get("sources"):
        A(f"- 30 秒连续监测时长（首末请求跨度）：{f(goreq['monitor_span_seconds_first_to_last_request']/60,1)} 分钟；共 {goreq['rows']} 行请求记录（每轮两星各一次）。")
        A("")
        A("| 来源 | 请求数 | HTTP 200 率 | 失败数 | 请求延迟 中位/min/max (s) | 最新观测年龄 min/median/max (s) | 轮询末最新 time_tag |")
        A("|---|---:|---:|---:|---|---|---|")
        for src, s in goreq["sources"].items():
            A(f"| {src} | {s['polls']} | {pct(s['http_200_rate'])} | {s['failed_polls']} | {f(s['request_latency_s']['median'],3)} / {f(s['request_latency_s']['min'],3)}–{f(s['request_latency_s']['max'],3)} | {f(s['latest_observation_age_s']['min'],1)} / {f(s['latest_observation_age_s']['median'],1)} / {f(s['latest_observation_age_s']['max'],1)} | {s['final_latest_time_tag_utc']} |")
        A("")
        A("- 监测期间请求全部成功；业务数据最新时间戳通常落后请求时刻约 3–5 分钟，与 SWPC “图每分钟动态更新”的 1 分钟业务产品节奏一致；没有用插值或模拟数据填补延迟。")
    else:
        A("（GOES 请求汇总尚未生成。）")
    A("")
    A("![SWPC request monitor](../GOES/output/plots/swpc_request_monitor.png)")
    A("")
    A("## 6. 物理熵初步评估（描述性；非熵证明）")
    A("")
    A("| 来源 | 数据集 | 有效观测 N | 不同取值 | 重复值超额 | 相邻相等 | lag-1 | lag-60 | AR(1) 启发式 N_eff | N_eff/N | 有数据小时桶（约） | 最小正步长 | 前后半 KS |")
    A("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|")
    for r in ent["rows"]:
        A(f"| {r['source']} | {r['dataset']} | {r['valid_observations']} | {r['distinct_valid_values']} | {pct(r['repeated_value_excess_ratio'],2)} | {pct(r['adjacent_equal_ratio'],2)} | {f(r['lag1_within_segments'],4)} | {f(r['lag60_within_segments'],4)} | {f(r['effective_independent_n_ar1_heuristic'],1)} | {pct(r['effective_independent_ratio_heuristic'])} | {r['nonoverlapping_hour_bins_with_data_approx']} | {('%.2e' % float(r['min_positive_step'])) if r['min_positive_step'] not in (None, '') else '—'} | {f(r['first_half_vs_second_half_KS'],3)} |")
    A("")
    A("**解读与警告：**")
    A("")
    A("1. **不同取值数量**：NMDB 因 3 位小数舍入与 1 分钟计数率动态范围有限，24h distinct 仅 516–857（有效行 1431–1441），7d distinct 1273–2335（有效行 6099–10081）；GOES 几乎每个值都不同（distinct≈N），但这只是双精度浮点表示与平滑变化的自然结果，不等于独立信息量。")
    A("2. **时间相关**：GOES lag-1≈0.99，AR(1) 启发式独立观测仅约 39（GOES-18）与 36（GOES-19）个/7 天；NMDB 7d lag-1 0.82–0.95，N_eff 启发式 684–3927，但受趋势/非平稳影响不能作为严格值；24h N_eff 577–905。若用最粗略“每小时一个块”的保守视角，各数据集的独立时间桶只有 24/25（24h）或 104–169（7d/GOES），仍是数量级参考，不是熵位数。")
    A("3. **固定值与量化**：NMDB 原始值固定 3 位小数，重复值超额 40%–87%，说明有大量舍入重复；GOES 原始 JSON 浮点代表校准后的 1 分钟平均，几乎无完全相等值，但存在平滑太阳活动变化和有效数字精度限制。两者都不应把“float64 8 字节=64 bit 表示”误当作 64 bit 物理熵。")
    A("4. **窗口变化**：KS 检验均显示前后半分布显著不同（NMDB p 极小，GOES p≈0/3e-112），说明分布随太阳活动/台站环境漂移；不存在用单一固定分布描述整个源的前提。")
    A("5. **未做与不能声称的内容**：本阶段未做 min-entropy 估计、未做熵率估计、未做不可预测性证明。SHA-256 输出 256 位是密码学压缩/白化输出长度，不是源提供的 256 位熵；固定公开盐 + 固定公开数据可被任何人复现。基本统计检验（卡方、游程、自相关等）通过只说明后处理输出没有明显粗差，**不能证明物理真随机性**。")
    A("")
    A("![Entropy overview](../entropy/plots/entropy_overview.png)")
    A("")
    A("## 7. 生成器统一接口、状态管理与生产输出")
    A("")
    A("### 7.1 保留的算法与改善的输入管理")
    A("")
    A("- 统一接口：`generate_from_source(source, start_time, end_time, count)`，支持 `NMDB_OULU`、`NMDB_NAIN`、`NMDB_APTY`、`GOES18_XRSB`、`GOES19_XRSB`。")
    A("- 核心白化逐块函数保持 phase3 验证版本：`SHA256(domain_sep || raw_chunk_64B || salt || counter_be64)`；公开可复现盐 `SHA-256('icecube-random-experiment:v1:reproducible-salt')`，十六进制 `433c482f7fe5278c3fab5028e552d7f6300d66179e531d37127148c6f5e6b249`；`generate_dice` 原拒绝采样保持不变。")
    A("- 输入编码保持不变：`<f8`（IEEE-754 binary64 小端，8 字节/值）；每个数据段按 60 秒相邻间隔切分，段内每 64 字节成块，段尾不足 64 字节不跨段拼接、留在 pending raw；每个来源独立状态文件 `common/state/<SOURCE>.json`；`next_counter` 跨批次/跨重启连续递增；`processed_timestamps` 严格去重；不把站点名、时间戳、文件名作为哈希输入，只作为输入筛选与 provenance。")
    A("- 输入管理改进：NMDB 状态默认加载 7d Original + `live/new`（基线排除）；`live_new_only` 模式只加载 `live/new`；GOES 显式剔除 `flux<=0` 或 `electron_contaminaton=true` 的行，且不插值。")
    A("")
    A("### 7.2 五源生产输出（1000 与 10000 位）")
    A("")
    A("| 来源 | 累计输入时间戳 | 段数 | 累计哈希块数 | 第二次调用(10000位)白化字节 可用/消耗/剩余 | 累计计数器区间 | 输出位数 | 输出文件 | SHA-256（10000 位文件） |")
    A("|---|---:|---:|---:|---|---|---:|---|---|")
    for src, s in gen["sources"].items():
        o = s["outputs"]["10000"]; fs = s["state_final_summary"]
        out_file = o["file"]
        A(f"| {src} | {fs['raw_values_ingested_total']} | {fs['segments_total']} | {fs['blocks_hashed_total']} | {o['whitened_bytes_available']} / {o['whitened_bytes_consumed']} / {o['whitened_bytes_pending_after']} | 0–{o['counter_end_exclusive']} | 1000 + 10000（连续流两段） | `{out_file}`（另有 `_1000.txt`） | `{o['sha256_file']}` |")
    A("")
    A("注：生产状态处理顺序为“先生成 1000 位，再在同一状态上继续生成 10000 位”，两次调用之间不重启状态、不新摄入时间戳；因此计数器在 1000 位后保持连续，10000 位不再消耗新物理观测（第二次 `new_timestamps_this_call=0`、`blocks_hashed_this_call=0`，只从第一次剩余的白化池继续取数）。全部 10 个 TXT 文件均通过长度 1000/10000 与字符 ∈ {1..6} 断言，实际数字序列已保存在 `common/output/`。")
    A("")
    A("### 7.3 输出数字的统计表现（仅描述后处理输出，不是源熵证明）")
    A("")
    A("| 来源 | 位数 | 计数 1–6 | 卡方 p（均匀性） | 最长同值连号 | 最长重复子串 | lag-1 自相关 | 前后半 TVD |")
    A("|---|---:|---|---:|---:|---:|---:|---:|")
    for d in dstats:
        counts = " / ".join(str(d[f"count_{i}"]) for i in range(1, 7))
        A(f"| {d['source']} | {d['count']} | {counts} | {float(d['chi2_uniform_pvalue']):.4f} | {d['longest_continuous_run_value']}×{d['longest_continuous_run_length']} | {d['longest_repeated_substring_length']} | {float(d['lag1_autocorr']):.4f} | {float(d['half_tvd']):.4f} |")
    A("")
    A("- 10 组输出全部字符合法；lag-1 绝对值均小于 0.05，未见强一阶相关；卡方 p 大多不显著；**例外如实报告：GOES19_XRSB 10000 位卡方 p=0.00896（计数 1 偏少 1554、6 偏多 1734），幅度有限**，在 10 组多重比较下属边缘偏离；按任务原则不修改原始观测值、不为通过检验调整输出或算法，原样保留并记录。")
    A("- 这些统计仅描述白化后数字序列的均匀性/短程相关等表现；不能推出物理熵或不可预测性。")
    A("")
    A("![Digits 10000 distribution](../common/output/plots/digits_10000_distribution.png)")
    A("")
    A("## 8. 分段一致性、状态恢复与去重测试")
    A("")
    A(f"测试汇总文件：`common/logs/consistency_and_state_tests.json`，`all_pass = {tests.get('all_pass')}`。")
    A("")
    A("- **算法等价性**：新状态化块函数与 phase3 原 `sha256_counter_whiten_v2` 对同一 800 值（100 块）产出的白化字节 SHA-256 完全相同（`f7412c48…`）；用原 `generate_dice` 对原白化字节生成 1000 位与状态化接口 1000 位相同（`851b366e…`）。")
    A("- **一次性 vs 分批**：五源 × 1000/10000 共 10 组；每组一次性输入 vs 分 3 批（例如 300/300/400 行）输入，输出数字逐字符完全相等；状态核心字段（计数器、pending raw/whitened、已处理时间戳、段边界）相等；批次计数器严格单调且不重叠（0→420→840→1260）；`batch_consistency_results.csv` 记录每组哈希。")
    A(f"- **子进程重启恢复**：两个独立 Python 子进程串行调用同一来源状态；进程 1 后计数器 `{tests['state_restore'].get('counter_after_process1')}`，进程 2 后 `{tests['state_restore'].get('counter_after_process2')}`；最终输出与一次性输入完全相同。")
    A(f"- **时间戳去重 / 重叠范围**：首次摄入 {tests['dedupe'].get('first_ingest_new')} 条，重复范围再调用新增 {tests['dedupe'].get('second_ingest_same_range_new')} 条；重叠窗口仅摄入新增的 {tests['dedupe'].get('overlap_only_new')} 条（期望 {tests['dedupe'].get('expected_overlap_only_new')}）；旧时间戳不会重新进入计数器。")
    A("- **既有程序缺陷检查**：此前 phase3 已修复的分段逻辑（每段尾字节丢弃、不跨段拼块、计数器 JSON 持久化）在 phase4 状态化管理中延续；测试确认分批调用不会重置计数器、不会重复同一输入块。")
    A("")
    A("## 9. 数据缺失、重复与延迟汇总")
    A("")
    A("| 项目 | 结果 |")
    A("|---|---|")
    A("| NMDB 24h 缺失 | OULU 0、NAIN 10 分钟/4 缺口/5 段、APTY 0；不插值 |")
    A("| NMDB 7d 缺失 | OULU 0、NAIN 3982 分钟/16 缺口/17 段、APTY 0；不插值 |")
    A("| NMDB 24h 修订对照 | 三站 Original vs Revised 逐值完全相同（0 差异） |")
    A("| NMDB 实时重复下载 | 每 poll 旧记录约数十至千行（累计见 4.2 表）；只计数不追加；live new 时间戳重复数 0 |")
    A("| NMDB 实时缺失 | 新观测按真实时间戳记录，poll 间没有新行的时间段不补、不插值；基线和新数据分文件 |")
    A("| GOES 无效/缺失 | GOES-19 1435 行零值（1434 flagged + 1 unflagged 04:30）+ 2 个缺失槽 + 7 段；GOES-18 1 个缺失槽、2 段 |")
    A("| GOES 延迟 | 下载时文件最新观测延迟约 229–231 s；30s 轮询期间最新观测年龄中位约 4 分钟；HTTP 请求全部成功（见 5.3） |")
    A("| NMDB NEST 延迟 | 最新观测到下载约 42 分钟（见第 2 节）；realtime.txt 首次发现年龄中位约 2–4 分钟 |")
    A("")
    A("## 10. 诚实限制与后续可继续事项")
    A("")
    A("1. **实时监测时长限制**：本环境单次会话无法连续等待 24 小时；本次仅完成上述约 {:.1f} 分钟连续实时轮询并保留了可恢复状态和脚本。另下载的真实 24 小时 NEST 历史观测（2026-12-23 03:00→2026-12-24 03:00 UTC）是**历史观测窗口**，不能冒充 24 小时实时采集。后续可在新的会话/时段继续执行 `python3 phase4/NMDB/code/live_collect.py --duration-minutes ...`（不传 `--fresh` 即续接状态），累计各时段真实新增观测。".format(actual_min))
    A("2. **不承诺无限运行**：30 秒轮询只覆盖实际运行窗口；没有新观测的时间段不使用定时模拟数据填补；采集器不使用 `--fresh` 时会从状态恢复，`--fresh` 会归档旧状态并开启新会话，报告中明确区分会话。")
    A("3. **产品级限制**：SWPC 业务 1 分钟产品不是 NCEI 科学级 1 秒 L2；NMDB NEST Original 可能受实时 QC 修订（24h 对照恰好一致，但未来可能变化）。")
    A("4. **零值定义证据边界**：GOES-19 零值判据来自实际 JSON 字段（`electron_contaminaton`、`observed_flux`、`electron_correction`）与 SWPC 产品页对 1 分钟平均/dropout 的说明；未找到对该 JSON 字段逐项定义的公开标准文档，报告不虚构条款。")
    A("5. **物理熵限制**：本报告只提供初步描述性评估和 AR(1) 启发式有效样本量；未估算 min-entropy/entropy rate，不宣称物理真随机性或不可预测性；固定公开盐、公开数据和确定性白化仍可被他人复现。")
    A("6. **GOES19 10000 位卡方边缘 p=0.00896**：已如实报告并保留原输出；未修改数据或算法；不因单次边缘偏离调整原始观测。")
    A("")
    A("## 11. 交付文件索引 / 复现入口")
    A("")
    A("- 最终报告：`reports/phase4_final_report.md`；文件清单与 SHA-256：`MANIFEST.json`；打包：`phase4_deliverables.zip`。")
    A("- 完整 Python 代码入口：`code/README.md`；核心生成器 `common/generator/stateful_generator.py`；生产运行 `common/generator/run_production.py`；测试 `common/generator/test_state_and_batch.py`；绘图 `common/generator/make_plots.py`。")
    A("- NMDB：历史下载 `NMDB/code/fetch_history.py`；历史分析 `NMDB/code/analyze_history.py`；实时采集 `NMDB/code/live_collect.py`；实时分析 `NMDB/code/analyze_live.py`；live-new 生成 `NMDB/code/run_live_queue.py`。")
    A("- GOES：质量检查 `GOES/code/check_quality.py`；请求监测 `GOES/code/monitor_swpc.py`；请求汇总 `GOES/code/analyze_requests.py`；原始元数据 `GOES/code/raw_metadata.py`。")
    A("- 熵评估：`entropy/assess_entropy.py`，输出 `entropy/entropy_initial_assessment.{csv,json}` 与 `entropy/plots/entropy_overview.png`。")
    A("- 原始数据与结果：`NMDB/raw/`、`NMDB/historical/`、`NMDB/live/`、`GOES/raw/`、`GOES/output/`、`common/output/`、`common/state/`、`common/state_live_new/`、`common/logs/`。")
    A("- 复现命令（在 `phase4/` 根目录执行）：")
    A("")
    A("```bash")
    A("python3 NMDB/code/analyze_history.py")
    A("python3 NMDB/code/analyze_live.py")
    A("python3 NMDB/code/run_live_queue.py")
    A("python3 GOES/code/check_quality.py")
    A("python3 GOES/code/analyze_requests.py")
    A("python3 entropy/assess_entropy.py")
    A("python3 common/generator/test_state_and_batch.py  # 测试用临时状态，不污染生产状态")
    A("python3 common/generator/make_plots.py")
    A("python3 reports/build_report.py")
    A("```")
    A("")
    A("（注：`run_production.py` 已执行并生成当前 1000/10000 输出；若在当前状态上重跑，会沿同一计数器继续推进而不复现已完成快照，因此不要用它复现生产快照；需要复现请先在副本中归档/清空 `common/state/`。）")
    A("")
    text = "\n".join(L) + "\n"
    (R / "phase4_final_report.md").write_text(text, encoding="utf-8")
    print("wrote", R / "phase4_final_report.md", len(text), "chars")


if __name__ == "__main__":
    main()