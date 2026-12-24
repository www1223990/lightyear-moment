# 第四阶段：多源随机数字生成器长期运行实验报告

生成时间（UTC）：2026-12-24T04:11:59Z  
项目目录：`/home/user/Doubao/chats/38461728159424770/phase4/`  
核心原则：只使用公开、免费、真实观测数据；不申请内部权限；不模拟数据、不插值缺失、不修改原始观测值、不为通过统计检验改数据；保留已验证的生成算法。

## 0. 结论摘要与限制先行

- **算法与接口保持不变**：沿用 `sha256_counter_whiten_v2` 与 `generate_dice`，输入编码保持 IEEE-754 binary64 小端（`<f8`, 8 字节/值）；仅完善状态管理、输入源管理和无效值过滤。
- **生成器一致性测试通过**：五源 × 1000/10000 共 10 组“一次性输入 vs 分批输入”逐字符完全一致；独立子进程状态恢复后计数器连续（420 → 1260）且输出一致；算法等价于原 `sha256_counter_whiten_v2` / `generate_dice`；`all_pass = true`。
- **NMDB 实时采集**：本时段实际连续轮询 **29.9 分钟**（59 次请求，HTTP 200 率 100.0%），不是 24 小时连续实时轮询。基线 1 小时窗口已单独保存并标记为历史；期间三站分别新增 **28 / 26 / 28** 条真实新观测（OULU / NAIN / APTY）；旧记录重复下载只计数、不进入新数据。
- **24 小时真实观测窗口的说明**：另从 NMDB NEST 下载了完整 24 小时真实历史观测（2026-12-23 03:00 → 2026-12-24 03:00 UTC，三站 Original）。这是真实的 24 小时观测记录，但**不是**本次实时轮询连续运行 24 小时。受单次会话环境时长限制，实时轮询仅完成了上述分钟级时段；脚本状态可恢复，可后续分段继续累计。本报告不宣称已达到 24 小时连续实时监测。
- **NMDB 数据质量**：OULU、APTY 在 24h 与 7d 窗口均无缺失；NAIN 24h 缺 10 分钟（4 个缺口），7d 缺 3982 分钟（16 个缺口、17 个连续段）。24h 窗口的 Revised Original 与 Original 三站逐值完全相同（差异数 0）。所有缺失均未插值。三站 countrate 均为 3 位小数，重复值较多（例如 OULU 24h distinct/valid=516/1441）。
- **GOES XRS-B**：仅把 GOES-18/19 XRS-B（0.1–0.8 nm）作为 XRS 来源；GOES-19 出现 **1435** 行 `flux == 0`（其中 1434 行 `electron_contaminaton=true` 且 `observed_flux==0`；另有 1 行为 2026-12-21T04:30Z 未标记零值）。这些行全部按无效/缺失排除、不插值、不进入生成器；GOES-18 无零值。
- **物理熵**：只做了初步描述性评估。raw 数据有明显时间相关、量化和分布漂移；例如 GOES-18/19 lag-1 约 0.992/0.991，按 AR(1) 启发式有效独立观测约 39/36（7 天原始 10077/8641 行）；NMDB 7d 也呈强自相关。**未计算 min-entropy 或 entropy rate，不能把 float64 的 64 位表示长度或 SHA-256 的 256 位输出长度当作物理熵；统计检验通过也不等于物理真随机性或不可预测性已证明。**

## 1. 四类内容的明确区分

| 类别 | 本实验中的具体对象 | 说明 |
|---|---|---|
| 真实物理观测数据 | NMDB 三个监测站（OULU、NAIN、APTY）1 分钟宇宙射线中子计数率；GOES-18/19 XRS-B 仪器辐射通量测量 | 原始观测来自公开台站/卫星；本实验未修改任何原始值 |
| 业务/科研处理数据产品 | NMDB NEST `Original`（uncorrected）与 `Revised Original`；NOAA SWPC 业务 JSON 1 分钟平均 XRS-B | `Original` 仍可能经实时 QC 修订；SWPC JSON 是业务 1 分钟平均产品，**不是** NCEI 科学级 1 秒 L2 数据；Revised 只作为对照 |
| 计算机生成的派生数字 | `*_dice_*.txt`、状态文件、统计表、图表、测试结果 | 由真实观测经白化与拒绝采样派生；统计均匀性是后处理输出性质，不证明源熵 |
| 尚未验证的物理熵 | 各源可用独立观测数量、熵率、min-entropy、不可预测性 | 本报告只给描述性指标与启发式 N_eff；**未验证物理熵数量，未证明不可预测性** |

## 2. 数据来源、下载时间与更新延迟

- **NMDB NEST**：`https://www.nmdb.eu/nest/draw_graph.php`，`tabchoice=ori`（Original，`dtype=uncorrected`）或 `revori`（Revised Original 对照）；7d 窗口 `2026-12-17 03:00 → 2026-12-24 03:00 UTC`；24h 窗口 `2026-12-23 03:00 → 2026-12-24 03:00 UTC`；输出 ASCII、`yunits=0`。9 个请求全部成功；原始 HTML 保存在 `NMDB/raw/`。
- **NMDB realtime**：`https://www.nmdb.eu/rt/realtime.txt`，每 30 秒请求一次，UTC 时间戳；原始快照 gzip 保存在 `NMDB/live/raw/`。
- **GOES SWPC**：`https://services.swpc.noaa.gov/json/goes/primary/xrays-7-day.json`（GOES-18）与 `.../secondary/xrays-7-day.json`（GOES-19），2026-12-24 重新下载当前 7 天业务产品；原始 JSON 保存在 `GOES/raw/`。产品说明见 `https://www.swpc.noaa.gov/products/goes-x-ray-flux`（SWPC 页面说明 6 小时/3 天图包含 1 分钟平均，并说明校准/卫星食期间可能出现 dropout）。

### 2.1 原始文件与下载时延迟

| 数据对象 | 文件 | 最新观测时间 (UTC) | 下载/文件时间 (UTC) | 观测时间到下载的延迟 |
|---|---|---|---|---|
| NMDB NEST OULU 24h_original | `NMDB/historical/OULU_24h_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:52Z | 2512.9 s（约 41.9 分钟） |
| NMDB NEST OULU 24h_revised_original | `NMDB/historical/OULU_24h_revised_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:53Z | 2514.0 s（约 41.9 分钟） |
| NMDB NEST OULU 7d_original | `NMDB/historical/OULU_7d_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:51Z | 2511.5 s（约 41.9 分钟） |
| NMDB NEST NAIN 24h_original | `NMDB/historical/NAIN_24h_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:56Z | 2516.3 s（约 41.9 分钟） |
| NMDB NEST NAIN 24h_revised_original | `NMDB/historical/NAIN_24h_revised_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:57Z | 2517.1 s（约 42.0 分钟） |
| NMDB NEST NAIN 7d_original | `NMDB/historical/NAIN_7d_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:54Z | 2515.0 s（约 41.9 分钟） |
| NMDB NEST APTY 24h_original | `NMDB/historical/APTY_24h_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:59Z | 2519.5 s（约 42.0 分钟） |
| NMDB NEST APTY 24h_revised_original | `NMDB/historical/APTY_24h_revised_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:42:00Z | 2520.4 s（约 42.0 分钟） |
| NMDB NEST APTY 7d_original | `NMDB/historical/APTY_7d_original.csv` | 2026-12-24T03:00:00Z | 2026-12-24T03:41:58Z | 2518.5 s（约 42.0 分钟） |
| GOES SWPC swpc_goes18_primary_xrays_7day.json | `GOES/raw/swpc_goes18_primary_xrays_7day.json` | 2026-12-24T03:36:00Z | 2026-12-24T03:39:48Z | 228.6 s（约 3.8 分钟） |
| GOES SWPC swpc_goes19_secondary_xrays_7day.json | `GOES/raw/swpc_goes19_secondary_xrays_7day.json` | 2026-12-24T03:36:00Z | 2026-12-24T03:39:50Z | 230.9 s（约 3.8 分钟） |

说明：NEST 下载的文件最新观测通常停在查询窗口末端前约 40–45 分钟；realtime.txt 的最新观测延迟显著更小（实时会话中位约 3–4 分钟，见第 4 节）。两类延迟不可混为一谈。

## 3. NMDB 历史数据质量审计

### 3.1 24h 与 7d 汇总（Original）

| 站点/表 | 有效行 | 缺失分钟 | 缺口数/段数 | 不同值 | 重复值超额比例 | 相邻相等比例 | 最长同值连续 | 段内 lag-1 | AR(1) 启发式 N_eff | 前/后半 KS | 分位窗口均值 Q1→Q4 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| OULU 24h_original | 1441 | 0 | 0/1 | 516 | 64.19% | 0.21% | 2 | 0.3031 | 770.6 | 0.4586 (p=0.000) | 92.75 → 93.94 → 95.82 → 95.54 |
| OULU 7d_original | 10081 | 0 | 0/1 | 1273 | 87.37% | 0.21% | 2 | 0.8209 | 991.7 | 0.2126 (p=0.000) | 101.51 → 97.46 → 102.62 → 94.27 |
| NAIN 24h_original | 1431 | 10 | 4/5 | 857 | 40.11% | 0.21% | 2 | 0.7638 | 904.6 | 0.6925 (p=0.000) | 191.31 → 186.29 → 183.37 → 178.66 |
| NAIN 7d_original | 6099 | 3982 | 16/17 | 2335 | 61.72% | 0.10% | 2 | 0.9458 | 3926.6 | 0.4977 (p=0.000) | 212.08 → 205.15 → 206.50 → 185.54 |
| APTY 24h_original | 1441 | 0 | 0/1 | 673 | 53.30% | 0.21% | 2 | 0.4275 | 577.9 | 0.5447 (p=0.000) | 171.08 → 172.55 → 175.23 → 176.71 |
| APTY 7d_original | 10081 | 0 | 0/1 | 1890 | 81.25% | 0.20% | 2 | 0.8729 | 684.0 | 0.1627 (p=0.000) | 187.67 → 177.77 → 186.98 → 176.09 |

- **缺失**：OULU、APTY 在 24h 与 7d 均 0 缺失；NAIN 24h 请求 1441 分钟槽，实际 1431 行，缺 10 分钟、4 个缺口、5 个连续段；NAIN 7d 请求 10081 槽，实际 6099 行，缺 3982 分钟、16 个缺口、17 个连续段。没有任何插值。
- **修订对照**：24h Original 与 Revised Original 三站均为相同时间戳、相同取值；差异数 0，最大绝对差 0。
- **量化与重复**：三站 countrate 全部为 3 位小数字符串；最小正步长约 0.016 / 0.010 / 0.017 counts/s（OULU/NAIN/APTY），反映计数率舍入/量化。重复值超额比例 24h 为 40%–64%，7d 为 62%–87%；相邻完全相同比例很低（≈0.2% 或更低），最长同值连续仅 2（24h/7d 均如此）。
- **时间相关与分布变化**：24h 窗口 OULU 有上升趋势、NAIN 持续下降、APTY 上升；前后半 KS 均显著；7d 四段分位均值也不同（例如 OULU 101.5/97.5/102.6/94.3）。这说明原始计数率非平稳、存在日变化/天气/仪器响应等影响，单一窗口的统计量不能外推为稳定熵源。
- **N_eff 说明**：表中 `N_eff = Σ段内 n*(1-r1)/(1+r1)` 只是线性 AR(1) 近似；对非平稳、趋势、量化的真实数据并非严格有效样本量，更不是熵位数。例如 NAIN 7d 的 N_eff（3926.6）甚至高于其不同取值数（2335），正说明该启发式不能当作物理熵估计，仅作描述性参考。

![NMDB 24h Original](../NMDB/output/plots/nmdb_24h_original.png)

![NMDB 7d Original](../NMDB/output/plots/nmdb_7d_original.png)

![NMDB quartile distributions](../NMDB/output/plots/nmdb_quartile_distributions.png)

### 3.2 NAIN 缺失分段（不填充）

NAIN 24h 的缺口：

| 缺口前 UTC | 缺口后 UTC | 间隔秒 | 缺失分钟 |
|---|---|---:|---:|
| 2026-12-23T05:39:00Z | 2026-12-23T05:41:00Z | 120 | 1 |
| 2026-12-23T07:22:00Z | 2026-12-23T07:26:00Z | 240 | 3 |
| 2026-12-23T17:58:00Z | 2026-12-23T18:02:00Z | 240 | 3 |
| 2026-12-23T23:52:00Z | 2026-12-23T23:56:00Z | 240 | 3 |

7d 的 16 个缺口完整列表见 `NMDB/output/nmdb_history_gaps.csv`；生成器始终按缺口切分独立段，绝不跨缺口拼接时间序列。24h NAIN 5 段长度见 `NMDB/output/nmdb_history_segments.csv`。

## 4. NMDB 实时长期采集实测（30 秒轮询）

### 4.1 采集协议与分类规则

1. 首次启动先完整保存滚动 1 小时 `realtime.txt` 作为**基线**（`origin=baseline`），全部标记为历史记录，不计入本次新观测。
2. 之后每 30 秒请求；只有 `observation_timestamp > run_start_utc` 且此前从未在基线/新数据中出现过的时间戳，才写入 `NMDB/live/new/<站点>.csv`（`origin=new`）。
3. 同一时间戳再次下载到，或时间戳 ≤ `run_start_utc` 的行，只计入 `*_old_rows_in_file`，绝不追加到新数据，也不进入生成器。
4. 每个站点独立文件，不跨站拼接；缺失分钟不插值、不补行；每 poll 记录 HTTP 状态、请求时间、字节数、sha256、最新观测时间、延迟；状态原子保存到 `live_state.json`，支持重启续采与 `--fresh` 归档后新开会话。

### 4.2 本时段实际采集结果

- 会话：`S1_20261224`；开始 `2026-12-24T03:41:30Z`；首个请求（基线）约 `2026-12-24T03:41:30Z`；最后请求 `2026-12-24T04:11:27Z`；实际跨度 **29.95 分钟**（会话目标 45.0 分钟；状态中记录的实际秒数 1817.969 s）。
- 请求：`polling_log.csv` 共 59 行；HTTP 状态计数 `{'200': 59}`；HTTP 200 率 100.0%；请求延迟 min/median/max = 0.713 / 0.862 / 1.465 s；轮询间隔中位数 31.00 s。

| 站点 | 基线行数（1h 窗口） | 基线时间范围 UTC | 本次新观测数 | 新观测时间范围 UTC | 重复旧记录下载累计 | 每次 poll 新行分布 | 新观测首次发现年龄 中位/范围 (s) | 新时间戳重复数 |
|---|---:|---|---:|---|---:|---|---|---:|
| OULU | 69 | 2026-12-24T02:31:00Z → 2026-12-24T03:39:00Z | 28 | 2026-12-24T03:42:00Z → 2026-12-24T04:09:00Z | 4043 | {'0': 31, '1': 28} | 145.1 / 131.2–161.1 | 0 |
| NAIN | 67 | 2026-12-24T02:31:00Z → 2026-12-24T03:37:00Z | 26 | 2026-12-24T03:42:00Z → 2026-12-24T04:07:00Z | 3952 | {'0': 35, '1': 22, '2': 2} | 241.9 / 198.2–260.7 | 0 |
| APTY | 69 | 2026-12-24T02:31:00Z → 2026-12-24T03:39:00Z | 28 | 2026-12-24T03:42:00Z → 2026-12-24T04:09:00Z | 4063 | {'0': 31, '1': 28} | 127.1 / 111.2–140.7 | 0 |

说明：
- 基线文件 `NMDB/live/baseline/<站点>.csv` 是首轮下载的滚动 1 小时真实观测（OULU 69 行、NAIN 67 行、APTY 69 行），仅作历史基线，不进入 live-new 生成实验。
- 每轮下载的 `total_rows` 约 2 千行（三站合计）；其中绝大多数是重复旧记录，累计重复旧行下载量见上表；它们只计数、不重复处理。
- 本次新观测的“首次发现年龄”（观测时间到首次被本次轮询发现）中位数约 2–4 分钟；每站每 poll 通常 0 或 1 条新行，符合 1 分钟产品 + 30 秒轮询 + 数据发布延迟的预期。
- **未达到 24 小时连续实时轮询**：本时段实际只有上述 29.9 分钟。`live_state.json` 保留了 `seen_timestamps`、轮询计数与会话记录，可再次执行 `live_collect.py` 续采并累计；没有用任何模拟数据填补没有新记录的时间段。

![NMDB live progress](../NMDB/output/plots/nmdb_live_progress.png)

![NMDB live observation age](../NMDB/output/plots/nmdb_live_observation_age.png)

### 4.3 仅真实新增观测的 live-new 生成实验

使用独立状态目录 `common/state_live_new/`，设置 `PHASE4_NMDB_DATA_MODE=live_new_only`，加载器只读取 `NMDB/live/new/<站点>.csv`；基线、7d 历史数据、重复旧下载均不参与。按每个 poll 首次发现的新观测组成批次，按时间顺序逐批 `ingest_source_queue`（count=0，仅入队/白化），记录每批物理输入量、哈希块数；最后仅生成白化池实际可支持的数字数量，不足 1000/10000 时不补齐、不重复输入、不循环。

| 站点 | 新观测输入量 | 含新观测的批次 | 新建段数 | 哈希块总数 | 白化字节总量 | 剩余白化池字节 | 可支持并已生成数字数 | 是否达到 1000/10000 | 输出文件 |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| NMDB_OULU | 28 | 28 | 1 | 3 | 96 | 0 | 95 | 1000: False / 10000: False | `NMDB/output/NMDB_OULU_live_new_dice_95.txt` |
| NMDB_NAIN | 26 | 24 | 1 | 3 | 96 | 0 | 93 | 1000: False / 10000: False | `NMDB/output/NMDB_NAIN_live_new_dice_93.txt` |
| NMDB_APTY | 28 | 28 | 1 | 3 | 96 | 0 | 95 | 1000: False / 10000: False | `NMDB/output/NMDB_APTY_live_new_dice_95.txt` |

每批详情见 `NMDB/output/live_new_batches.csv` 与 `NMDB/output/live_new_generation_summary.json`；若某站新观测不足 64 字节（1 个白化输入块），剩余字节明确留在 pending raw 状态，生成数字数为 0，不把不足一字节块的观测伪装成输出。由于本时段新观测只有几十条，三站均远不足以生成 1000 或 10000 个数字；这正是“新观测不足不得重复输入补齐”的直接体现。

## 5. GOES XRS-B 专项质量检查与 GOES-19 零值定义

### 5.1 产品性质与零值业务含义

- 使用 NOAA SWPC 业务 JSON 7 天 XRS 产品（GOES-18 primary、GOES-19 secondary），是 **operational 1-minute averages**，**不标记为科学级 1 秒数据**。SWPC 页面明确 6 小时/3 天图含 1 分钟平均，并说明校准与卫星食期间会有 dropout。
- 当前 SWPC JSON 每行包含 `flux`、`observed_flux`、`electron_correction`、`electron_contaminaton`（原文拼写如此）。GOES-19 XRS-B 共 10076 行，其中 1435 行 `flux==0.0`：1434 行同时 `electron_contaminaton=true` 且 `observed_flux==0.0`；余下 1 行为 `2026-12-21T04:30:00Z`，`flux=observed_flux=electron_correction=0`、flag=false（未标记的零值/掉线哨兵）。
- **判定**：所有 `flux <= 0` 或 `electron_contaminaton=true` 的行均视为无效/缺失业务值，不进入生成器、不插值；GOES-19 的 4 段零值块为 2026-12-21 02:02–04:05（124 分钟，全部 flagged）、2026-12-21 04:30（1 分钟，未 flagged）、2026-12-22 02:02–21:47（1186 分钟，全部 flagged）、2026-12-23 02:02–04:05（124 分钟，全部 flagged）。GOES-18 同窗口零值为 0。
- **证据边界**：上述字段级解释基于 SWPC 公开产品页的 1 分钟平均/dropout 说明 + 实际 JSON 中 `observed_flux`、`electron_correction`、`electron_contaminaton` 与 `flux` 的对应关系（前 5000 行 `flux -(observed_flux - electron_correction)` 最大绝对差约 5.15e-14）；未在公开文档中找到专门逐字段定义该 JSON schema 的官方说明，因此报告不把字段含义夸大为正式标准条文。

### 5.2 质量统计

| 指标 | GOES-18 XRS-B | GOES-19 XRS-B |
|---|---:|---:|
| XRS-B 总行数 | 10077 | 10076 |
| 有效正值且未标记行数 | 10077 | 8641 |
| 缺失时间戳槽（首尾之间） | 1 | 2 |
| 零值行数 | 0 | 1435 |
| 负值行数 | 0 | 0 |
| electron_contaminaton=true 行数 | 0 | 1434 |
| 零值且 flag=true | 0 | 1434 |
| 零值且 flag=false | 0 | 1 |
| 正值但 flag=true | 0 | 0 |
| 缺口数/连续段数 | 1 / 2 | 6 / 7 |
| 不同有效取值数 | 10072 | 8638 |
| 重复值超额比例 | 0.05% | 0.03% |
| 相邻相等比例 | 0.00% | 0.00% |
| 最长同值连续 | 1 | 1 |
| 段内 lag-1 | 0.9923 | 0.9910 |
| 段内 lag-60 | 0.7947 | 0.8217 |
| 最小正值 | 8.5124e-08 | 7.0833e-08 |
| 最大正值 | 8.0574e-07 | 7.8739e-07 |
| 最小非零绝对步长 | 2.4158e-13 | 5.9686e-13 |
| 前/后半 log10 KS | 0.3824 | 0.2427 |
| 前/后半 log10 KS p | 0.000 | 0.000 |
| top10% 均值 / 其余90% 均值 | 2.31× | 2.58× |

- GOES-18：10077 行全部有效，1 个时间槽缺失，分为 2 段（最长 9083、最短 994 值）；有效取值 10072 个，仅 5 次重复值超额；相邻相等 0；lag-1=0.9923，lag-60=0.7947；前后半 log10 KS=0.382（p≈0）。
- GOES-19：10076 行中 1435 行零值无效、8641 行有效正值；另有 2 个缺失时间槽；共 7 段；有效取值 8638 个，重复值超额 0.035%；相邻相等 0；lag-1=0.9910，lag-60=0.8217；前后半 log10 KS=0.243（p=3.03e-112）。
- 两星通量分布都受太阳活动强烈影响：top10% 均值是其余 90% 的 2.31×（GOES-18）和 2.58×（GOES-19）；时间窗口/日间均值变化明显（日统计见 `GOES/output/goes_xrsb_daily_stats.csv`，6 小时窗口见 `goes_xrsb_time_windows.csv`）。这说明原始 GOES 通量高度平滑且非平稳，尽管几乎每个浮点值都不同，也不代表每个值提供独立熵。

![GOES XRS-B quality](../GOES/output/plots/goes_xrsb_flux_quality.png)

### 5.3 GOES 网络请求与数据延迟

- 30 秒连续监测时长（首末请求跨度）：14.6 分钟；共 58 行请求记录（每轮两星各一次）。

| 来源 | 请求数 | HTTP 200 率 | 失败数 | 请求延迟 中位/min/max (s) | 最新观测年龄 min/median/max (s) | 轮询末最新 time_tag |
|---|---:|---:|---:|---|---|---|
| GOES18_XRSB | 29 | 100.0% | 0 | 0.473 / 0.440–2.665 | 144.3 / 228.2 / 261.5 | 2026-12-24T03:53:00Z |
| GOES19_XRSB | 29 | 100.0% | 0 | 0.453 / 0.409–0.603 | 158.2 / 237.8 / 275.0 | 2026-12-24T03:52:00Z |

- 监测期间请求全部成功；业务数据最新时间戳通常落后请求时刻约 3–5 分钟，与 SWPC “图每分钟动态更新”的 1 分钟业务产品节奏一致；没有用插值或模拟数据填补延迟。

![SWPC request monitor](../GOES/output/plots/swpc_request_monitor.png)

## 6. 物理熵初步评估（描述性；非熵证明）

| 来源 | 数据集 | 有效观测 N | 不同取值 | 重复值超额 | 相邻相等 | lag-1 | lag-60 | AR(1) 启发式 N_eff | N_eff/N | 有数据小时桶（约） | 最小正步长 | 前后半 KS |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| NMDB_OULU | NMDB 24h Original | 1441 | 516 | 64.19% | 0.21% | 0.3031 | — | 770.6 | 53.5% | 25 | 1.60e-02 | 0.459 |
| NMDB_OULU | NMDB 7d Original | 10081 | 1273 | 87.37% | 0.21% | 0.8209 | — | 991.7 | 9.8% | 169 | 1.60e-02 | 0.213 |
| NMDB_NAIN | NMDB 24h Original | 1431 | 857 | 40.11% | 0.21% | 0.7638 | — | 904.6 | 63.2% | 25 | 1.00e-02 | 0.692 |
| NMDB_NAIN | NMDB 7d Original | 6099 | 2335 | 61.72% | 0.10% | 0.9458 | — | 3926.6 | 64.4% | 104 | 1.00e-02 | 0.498 |
| NMDB_APTY | NMDB 24h Original | 1441 | 673 | 53.30% | 0.21% | 0.4275 | — | 577.9 | 40.1% | 25 | 1.70e-02 | 0.545 |
| NMDB_APTY | NMDB 7d Original | 10081 | 1890 | 81.25% | 0.20% | 0.8729 | — | 684.0 | 6.8% | 169 | 1.70e-02 | 0.163 |
| GOES18_XRSB | GOES SWPC 1-minute operational XRS-B | 10077 | 10072 | 0.05% | 0.00% | 0.9923 | 0.7947 | 39.1 | 0.4% | 169 | 2.42e-13 | 0.382 |
| GOES19_XRSB | GOES SWPC 1-minute operational XRS-B | 8641 | 8638 | 0.03% | 0.00% | 0.9910 | 0.8217 | 38.9 | 0.4% | 149 | 5.97e-13 | 0.243 |

**解读与警告：**

1. **不同取值数量**：NMDB 因 3 位小数舍入与 1 分钟计数率动态范围有限，24h distinct 仅 516–857（有效行 1431–1441），7d distinct 1273–2335（有效行 6099–10081）；GOES 几乎每个值都不同（distinct≈N），但这只是双精度浮点表示与平滑变化的自然结果，不等于独立信息量。
2. **时间相关**：GOES lag-1≈0.99，AR(1) 启发式独立观测仅约 39（GOES-18）与 36（GOES-19）个/7 天；NMDB 7d lag-1 0.82–0.95，N_eff 启发式 684–3927，但受趋势/非平稳影响不能作为严格值；24h N_eff 577–905。若用最粗略“每小时一个块”的保守视角，各数据集的独立时间桶只有 24/25（24h）或 104–169（7d/GOES），仍是数量级参考，不是熵位数。
3. **固定值与量化**：NMDB 原始值固定 3 位小数，重复值超额 40%–87%，说明有大量舍入重复；GOES 原始 JSON 浮点代表校准后的 1 分钟平均，几乎无完全相等值，但存在平滑太阳活动变化和有效数字精度限制。两者都不应把“float64 8 字节=64 bit 表示”误当作 64 bit 物理熵。
4. **窗口变化**：KS 检验均显示前后半分布显著不同（NMDB p 极小，GOES p≈0/3e-112），说明分布随太阳活动/台站环境漂移；不存在用单一固定分布描述整个源的前提。
5. **未做与不能声称的内容**：本阶段未做 min-entropy 估计、未做熵率估计、未做不可预测性证明。SHA-256 输出 256 位是密码学压缩/白化输出长度，不是源提供的 256 位熵；固定公开盐 + 固定公开数据可被任何人复现。基本统计检验（卡方、游程、自相关等）通过只说明后处理输出没有明显粗差，**不能证明物理真随机性**。

![Entropy overview](../entropy/plots/entropy_overview.png)

## 7. 生成器统一接口、状态管理与生产输出

### 7.1 保留的算法与改善的输入管理

- 统一接口：`generate_from_source(source, start_time, end_time, count)`，支持 `NMDB_OULU`、`NMDB_NAIN`、`NMDB_APTY`、`GOES18_XRSB`、`GOES19_XRSB`。
- 核心白化逐块函数保持 phase3 验证版本：`SHA256(domain_sep || raw_chunk_64B || salt || counter_be64)`；公开可复现盐 `SHA-256('icecube-random-experiment:v1:reproducible-salt')`，十六进制 `433c482f7fe5278c3fab5028e552d7f6300d66179e531d37127148c6f5e6b249`；`generate_dice` 原拒绝采样保持不变。
- 输入编码保持不变：`<f8`（IEEE-754 binary64 小端，8 字节/值）；每个数据段按 60 秒相邻间隔切分，段内每 64 字节成块，段尾不足 64 字节不跨段拼接、留在 pending raw；每个来源独立状态文件 `common/state/<SOURCE>.json`；`next_counter` 跨批次/跨重启连续递增；`processed_timestamps` 严格去重；不把站点名、时间戳、文件名作为哈希输入，只作为输入筛选与 provenance。
- 输入管理改进：NMDB 状态默认加载 7d Original + `live/new`（基线排除）；`live_new_only` 模式只加载 `live/new`；GOES 显式剔除 `flux<=0` 或 `electron_contaminaton=true` 的行，且不插值。

### 7.2 五源生产输出（1000 与 10000 位）

| 来源 | 累计输入时间戳 | 段数 | 累计哈希块数 | 第二次调用(10000位)白化字节 可用/消耗/剩余 | 累计计数器区间 | 输出位数 | 输出文件 | SHA-256（10000 位文件） |
|---|---:|---:|---:|---|---|---:|---|---|
| NMDB_OULU | 10081 | 1 | 1260 | 39301 / 10121 / 29180 | 0–1260 | 1000 + 10000（连续流两段） | `common/output/NMDB_OULU_dice_10000.txt`（另有 `_1000.txt`） | `9c61086c4cc05a11b4bd017736c3a385f44a909921d5fa999ee4f0fe5d44364b` |
| NMDB_NAIN | 6099 | 17 | 755 | 23144 / 10131 / 13013 | 0–755 | 1000 + 10000（连续流两段） | `common/output/NMDB_NAIN_dice_10000.txt`（另有 `_1000.txt`） | `fd83d2f5628cd391beddb8a4aa76f9b6493b1c50c30c66358e7e0680185bb80a` |
| NMDB_APTY | 10081 | 1 | 1260 | 39305 / 10175 / 29130 | 0–1260 | 1000 + 10000（连续流两段） | `common/output/NMDB_APTY_dice_10000.txt`（另有 `_1000.txt`） | `9a71e7e4b91ae367461957bb0a3e3edfc9fedc6cd086e35cb4bfa86919b6da2b` |
| GOES18_XRSB | 10077 | 2 | 1259 | 39272 / 10145 / 29127 | 0–1259 | 1000 + 10000（连续流两段） | `common/output/GOES18_XRSB_dice_10000.txt`（另有 `_1000.txt`） | `2c917d3e6b175308e25a01fe54512630dae43f5c076675e8536e63cd039f11f0` |
| GOES19_XRSB | 8641 | 7 | 1078 | 33482 / 10138 / 23344 | 0–1078 | 1000 + 10000（连续流两段） | `common/output/GOES19_XRSB_dice_10000.txt`（另有 `_1000.txt`） | `9bb90e460460c27bb0c7c066f1bfb07c5bc130111774e5fe02f2b51dc0acdfee` |

注：生产状态处理顺序为“先生成 1000 位，再在同一状态上继续生成 10000 位”，两次调用之间不重启状态、不新摄入时间戳；因此计数器在 1000 位后保持连续，10000 位不再消耗新物理观测（第二次 `new_timestamps_this_call=0`、`blocks_hashed_this_call=0`，只从第一次剩余的白化池继续取数）。全部 10 个 TXT 文件均通过长度 1000/10000 与字符 ∈ {1..6} 断言，实际数字序列已保存在 `common/output/`。

### 7.3 输出数字的统计表现（仅描述后处理输出，不是源熵证明）

| 来源 | 位数 | 计数 1–6 | 卡方 p（均匀性） | 最长同值连号 | 最长重复子串 | lag-1 自相关 | 前后半 TVD |
|---|---:|---|---:|---:|---:|---:|---:|
| NMDB_OULU | 1000 | 163 / 157 / 157 / 163 / 175 / 185 | 0.5910 | 5×6 | 7 | -0.0002 | 0.0660 |
| NMDB_OULU | 10000 | 1630 / 1674 / 1712 / 1637 / 1672 / 1675 | 0.7524 | 4×6 | 11 | -0.0053 | 0.0170 |
| NMDB_NAIN | 1000 | 179 / 167 / 154 / 168 / 158 / 174 | 0.7522 | 3×4 | 8 | -0.0411 | 0.0360 |
| NMDB_NAIN | 10000 | 1650 / 1576 / 1638 / 1682 / 1719 / 1735 | 0.0703 | 5×6 | 10 | -0.0026 | 0.0196 |
| NMDB_APTY | 1000 | 175 / 155 / 162 / 179 / 173 / 156 | 0.6692 | 3×4 | 7 | 0.0231 | 0.0920 |
| NMDB_APTY | 10000 | 1608 / 1711 / 1638 / 1640 / 1712 / 1691 | 0.3311 | 2×7 | 11 | -0.0092 | 0.0222 |
| GOES18_XRSB | 1000 | 152 / 177 / 185 / 176 / 153 / 157 | 0.2917 | 6×6 | 8 | -0.0240 | 0.0380 |
| GOES18_XRSB | 10000 | 1664 / 1629 / 1664 / 1701 / 1707 / 1635 | 0.6777 | 3×6 | 10 | 0.0033 | 0.0086 |
| GOES19_XRSB | 1000 | 170 / 146 / 165 / 160 / 174 / 185 | 0.3859 | 3×4 | 7 | -0.0499 | 0.0480 |
| GOES19_XRSB | 10000 | 1554 / 1677 / 1733 / 1610 / 1692 / 1734 | 0.0090 | 2×5 | 9 | -0.0020 | 0.0106 |

- 10 组输出全部字符合法；lag-1 绝对值均小于 0.05，未见强一阶相关；卡方 p 大多不显著；**例外如实报告：GOES19_XRSB 10000 位卡方 p=0.00896（计数 1 偏少 1554、6 偏多 1734），幅度有限**，在 10 组多重比较下属边缘偏离；按任务原则不修改原始观测值、不为通过检验调整输出或算法，原样保留并记录。
- 这些统计仅描述白化后数字序列的均匀性/短程相关等表现；不能推出物理熵或不可预测性。

![Digits 10000 distribution](../common/output/plots/digits_10000_distribution.png)

## 8. 分段一致性、状态恢复与去重测试

测试汇总文件：`common/logs/consistency_and_state_tests.json`，`all_pass = True`。

- **算法等价性**：新状态化块函数与 phase3 原 `sha256_counter_whiten_v2` 对同一 800 值（100 块）产出的白化字节 SHA-256 完全相同（`f7412c48…`）；用原 `generate_dice` 对原白化字节生成 1000 位与状态化接口 1000 位相同（`851b366e…`）。
- **一次性 vs 分批**：五源 × 1000/10000 共 10 组；每组一次性输入 vs 分 3 批（例如 300/300/400 行）输入，输出数字逐字符完全相等；状态核心字段（计数器、pending raw/whitened、已处理时间戳、段边界）相等；批次计数器严格单调且不重叠（0→420→840→1260）；`batch_consistency_results.csv` 记录每组哈希。
- **子进程重启恢复**：两个独立 Python 子进程串行调用同一来源状态；进程 1 后计数器 `420`，进程 2 后 `1260`；最终输出与一次性输入完全相同。
- **时间戳去重 / 重叠范围**：首次摄入 80 条，重复范围再调用新增 0 条；重叠窗口仅摄入新增的 40 条（期望 40）；旧时间戳不会重新进入计数器。
- **既有程序缺陷检查**：此前 phase3 已修复的分段逻辑（每段尾字节丢弃、不跨段拼块、计数器 JSON 持久化）在 phase4 状态化管理中延续；测试确认分批调用不会重置计数器、不会重复同一输入块。

## 9. 数据缺失、重复与延迟汇总

| 项目 | 结果 |
|---|---|
| NMDB 24h 缺失 | OULU 0、NAIN 10 分钟/4 缺口/5 段、APTY 0；不插值 |
| NMDB 7d 缺失 | OULU 0、NAIN 3982 分钟/16 缺口/17 段、APTY 0；不插值 |
| NMDB 24h 修订对照 | 三站 Original vs Revised 逐值完全相同（0 差异） |
| NMDB 实时重复下载 | 每 poll 旧记录约数十至千行（累计见 4.2 表）；只计数不追加；live new 时间戳重复数 0 |
| NMDB 实时缺失 | 新观测按真实时间戳记录，poll 间没有新行的时间段不补、不插值；基线和新数据分文件 |
| GOES 无效/缺失 | GOES-19 1435 行零值（1434 flagged + 1 unflagged 04:30）+ 2 个缺失槽 + 7 段；GOES-18 1 个缺失槽、2 段 |
| GOES 延迟 | 下载时文件最新观测延迟约 229–231 s；30s 轮询期间最新观测年龄中位约 4 分钟；HTTP 请求全部成功（见 5.3） |
| NMDB NEST 延迟 | 最新观测到下载约 42 分钟（见第 2 节）；realtime.txt 首次发现年龄中位约 2–4 分钟 |

## 10. 诚实限制与后续可继续事项

1. **实时监测时长限制**：本环境单次会话无法连续等待 24 小时；本次仅完成上述约 29.9 分钟连续实时轮询并保留了可恢复状态和脚本。另下载的真实 24 小时 NEST 历史观测（2026-12-23 03:00→2026-12-24 03:00 UTC）是**历史观测窗口**，不能冒充 24 小时实时采集。后续可在新的会话/时段继续执行 `python3 phase4/NMDB/code/live_collect.py --duration-minutes ...`（不传 `--fresh` 即续接状态），累计各时段真实新增观测。
2. **不承诺无限运行**：30 秒轮询只覆盖实际运行窗口；没有新观测的时间段不使用定时模拟数据填补；采集器不使用 `--fresh` 时会从状态恢复，`--fresh` 会归档旧状态并开启新会话，报告中明确区分会话。
3. **产品级限制**：SWPC 业务 1 分钟产品不是 NCEI 科学级 1 秒 L2；NMDB NEST Original 可能受实时 QC 修订（24h 对照恰好一致，但未来可能变化）。
4. **零值定义证据边界**：GOES-19 零值判据来自实际 JSON 字段（`electron_contaminaton`、`observed_flux`、`electron_correction`）与 SWPC 产品页对 1 分钟平均/dropout 的说明；未找到对该 JSON 字段逐项定义的公开标准文档，报告不虚构条款。
5. **物理熵限制**：本报告只提供初步描述性评估和 AR(1) 启发式有效样本量；未估算 min-entropy/entropy rate，不宣称物理真随机性或不可预测性；固定公开盐、公开数据和确定性白化仍可被他人复现。
6. **GOES19 10000 位卡方边缘 p=0.00896**：已如实报告并保留原输出；未修改数据或算法；不因单次边缘偏离调整原始观测。

## 11. 交付文件索引 / 复现入口

- 最终报告：`reports/phase4_final_report.md`；文件清单与 SHA-256：`MANIFEST.json`；打包：`phase4_deliverables.zip`。
- 完整 Python 代码入口：`code/README.md`；核心生成器 `common/generator/stateful_generator.py`；生产运行 `common/generator/run_production.py`；测试 `common/generator/test_state_and_batch.py`；绘图 `common/generator/make_plots.py`。
- NMDB：历史下载 `NMDB/code/fetch_history.py`；历史分析 `NMDB/code/analyze_history.py`；实时采集 `NMDB/code/live_collect.py`；实时分析 `NMDB/code/analyze_live.py`；live-new 生成 `NMDB/code/run_live_queue.py`。
- GOES：质量检查 `GOES/code/check_quality.py`；请求监测 `GOES/code/monitor_swpc.py`；请求汇总 `GOES/code/analyze_requests.py`；原始元数据 `GOES/code/raw_metadata.py`。
- 熵评估：`entropy/assess_entropy.py`，输出 `entropy/entropy_initial_assessment.{csv,json}` 与 `entropy/plots/entropy_overview.png`。
- 原始数据与结果：`NMDB/raw/`、`NMDB/historical/`、`NMDB/live/`、`GOES/raw/`、`GOES/output/`、`common/output/`、`common/state/`、`common/state_live_new/`、`common/logs/`。
- 复现命令（在 `phase4/` 根目录执行）：

```bash
python3 NMDB/code/analyze_history.py
python3 NMDB/code/analyze_live.py
python3 NMDB/code/run_live_queue.py
python3 GOES/code/check_quality.py
python3 GOES/code/analyze_requests.py
python3 entropy/assess_entropy.py
python3 common/generator/test_state_and_batch.py  # 测试用临时状态，不污染生产状态
python3 common/generator/make_plots.py
python3 reports/build_report.py
```

（注：`run_production.py` 已执行并生成当前 1000/10000 输出；若在当前状态上重跑，会沿同一计数器继续推进而不复现已完成快照，因此不要用它复现生产快照；需要复现请先在副本中归档/清空 `common/state/`。）

