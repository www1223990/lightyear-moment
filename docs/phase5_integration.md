# 第五阶段整合说明：多源物理观测 → 统一持久状态接口

本阶段不新增候选数据源，也不修改已验证的核心算法。目标是把项目里**已经有真实文件、已有代码证据**的四类物理观测（NMDB、GOES、Parkes、IceCube）接入同一个持久状态协议，并继续区分：

1. **物理观测 / 业务数据产品**：真实输入及其质量限制；
2. **生成器状态与派生数字**：计数器、待处理字节、哈希输出、骰子序列；
3. **物理熵估计与不可预测性**：需要独立评估，不能被“输出看起来均匀”或“SHA-256 长度”替代。

## 1. 从云电脑整合到本仓库的内容

| 路径 | 内容 | 处理方式 |
|---|---|---|
| `phase4/` | 云主机阶段四状态机、五源数据/输出/状态/日志/报告/图 | 原样保留快照，不覆盖旧文件 |
| `icecube_random/` | IceCube ODF 代码、3 个真实 ODF 原始文件、报告与统计 | 保留真实原始文件与证据；旧 1000 位/10000 位输出保留作历史对照 |
| `audit/` | 第五阶段前置审计 CSV/JSON/脚本/证据，`audit/reports/` 为四份中文报告 | 原样保留；审计表里的 `/home/user/...` 路径是云主机采集位置记录 |
| `audit/reports/` | 项目资产总览、数据源可用性、生成器兼容性、后续建议 | 从云主机根 `reports/` 迁入，避免覆盖本地 `reports/` |
| `lightyear_moment/multisource/` | 新增统一多源持久状态接口 | 本阶段新增代码 |
| `tests/test_multisource.py` | 8 项新增集成/回归测试 | 本阶段新增测试 |
| `scripts/verify_multisource_integration.py` | 八源真实数据冒烟验证脚本 | 生成本地验证报告 |

云主机交接包 SHA-256：`b4c6858deed502ef47667fcf40ba047b24d3e3db72ec9cbbcbd6433e1334a20a`。  
84 组重复文件未删除、未移动；前置审计的 `M2 三比特映射` 仍按“缺少本地实现证据”处理，不列为已验证来源。

## 2. 统一接口支持的真实来源

| 分级 | 来源 ID | 类别 | 身份键（去重） | 分段规则 |
|---|---|---|---|---|
| A 主力 | `NMDB_OULU` | 1 分钟时间序列 | UTC 分钟时间戳 | 相邻 60 s 连续才同段，缺口即切段 |
| A 主力 | `NMDB_APTY` | 1 分钟时间序列 | UTC 分钟时间戳 | 同上 |
| A 主力 | `GOES18_XRSB` | 1 分钟业务产品 | UTC 分钟 `time_tag` | 同上；过滤电子污染、非有限值、`flux <= 0` |
| B 历史 | `PARKES_J0437_PSRFITS` | PSRFITS SUBINT 流 | 文件 SHA-256 + `subint:<row>` | 每个 SUBINT 独立成段，尾字节丢弃 |
| B 历史 | `PARKES_J1022_PSRFITS` | PSRFITS SUBINT 流 | 文件 SHA-256 + `subint:<row>` | 同上 |
| B 历史 | `ICECUBE_ODF_QT` | ODF 事件流 | 文件 SHA-256 + `event:<index>:<start_ticks>` | 每个事件独立成段，尾字节丢弃 |
| B 历史 | `ICECUBE_ODF_IC59_RUN115150` | ODF 事件流 | 文件 SHA-256 + `event:<index>:<start_ticks>` | 同上；2010 IC59 本地 ODF 样本（8,348 事件） |
| B 历史 | `ICECUBE_ODF_RUN121585` | ODF 事件流 | 文件 SHA-256 + `event:<index>:<start_ticks>` | 同上；2013-01 本地 ODF 小样本（71 事件 / 15,975 DOM hit） |
| C 有限 | `NMDB_NAIN` | 1 分钟时间序列 | UTC 分钟时间戳 | 60 s 连续才同段 |
| C 有限 | `GOES19_XRSB` | 1 分钟业务产品 | UTC 分钟 `time_tag` | 过滤电子污染、非有限值、`flux <= 0`；零值业务定义继续监测 |

数据定位（2026-12-24 增补）：`NMDB_OULU`、`NMDB_APTY`、`NMDB_NAIN`、`GOES18_XRSB`、`GOES19_XRSB` 为 `near_real_time`，支持在线获取最新公开快照（见第 8 节）；`PARKES_J0437_PSRFITS`、`PARKES_J1022_PSRFITS`、`ICECUBE_ODF_QT`、`ICECUBE_ODF_IC59_RUN115150`、`ICECUBE_ODF_RUN121585` 为 `archive` 归档来源，明确不提供在线最新模式。不启用在线模式时，上表全部 10 个来源继续读取原有本地真实快照。

2026-12-26 增补：把 `icecube_random/raw/` 已有的另外两份公开 ODF 样本（`test-data/Level1_IC59_data_Run00115150_Part00000000.odf.gz` 与 `neutrinos_run_121585.odf.gz`）接入统一接口，分别登记为 `ICECUBE_ODF_IC59_RUN115150` 与 `ICECUBE_ODF_RUN121585`；原 `ICECUBE_ODF_QT` 保持默认指向 `LargeNChSample_122252.odf.gz` 不变。三者都是校准/触发/筛选后的真实 DOM hit 流，不是原始 PMT 波形；都仍属于历史归档样本，不能提供更新观测。

关键约束：

- 不插值、不填充缺失时间段；时间窗口内没有真实新观测时不会用其他数据凑数。
- 只有与持久状态中 `processed_identities` 不重复的真实观测才进入输入流。
- 新观测不足时抛出 `InsufficientSourceData`，**不写入新状态**，并在异常明细和日志中给出本批观测数、哈希块数、哈希输出字节数与当前最多可映射骰子数。
- 时间序列按真实时间顺序摄取；新观测早于已提交段末尾会抛出 `OutOfOrderIngestError`。
- 静态/事件来源不捏造毫秒/微秒级时间：PSRFITS 使用真实 SUBINT `start_utc`，IceCube 使用真实事件起始 tick 转换的 UTC；身份键仍绑定文件 SHA-256 与索引。

## 3. 核心算法与状态格式

未修改：

- `lightyear_moment/core/whiten.py::sha256_counter_whiten_v2` 的块公式；
- `lightyear_moment/core/map_digits.py::generate_dice` 的拒绝采样；
- 本地主生成管线的域分离标签 `lightyear-moment:v1:whiten:sha256-ctr`。

多源接口使用显式常量复现旧 phase3/phase4 的域标签 `pulsar-entropy:v2:whiten:sha256-ctr` 与固定公开盐 `SHA-256("icecube-random-experiment:v1:reproducible-salt")`，原因仅是：

1. 保持与云主机 phase4 状态计数器及待消费白化字节的连续性；
2. 已验证 `NMDB_OULU` 1000 位骰子输出与 `phase4/common/output/NMDB_OULU_dice_1000.txt` 完全一致（SHA-256 `851b366ee485f5592e14e46e4e77311763551cda16f3e993f49cbd66b341ea21`）。

固定公开盐只用于可复现实验，**不是私密盐，也不能增加物理熵**。

状态文件 `state_version = 4`，默认目录 `~/LightyearMoment/multisource_state/`（可用 `--state-dir` 或 `LIGHTYEAR_MULTISOURCE_STATE_DIR` 覆盖），包含：

- `next_counter`、`blocks_hashed_total`、`segments_started_total`；
- `pending_raw_b64`、`whitened_pending_b64`（跨批次/重启保留未消费字节，不重复使用旧观测）；
- `processed_identities`（真实观测身份集合）；
- `segments`（每段真实时间起止、观测数、输入量、哈希块、计数器区间、丢弃尾字节）；
- 输入/输出计量字段：`raw_values_ingested_total`（观测记录数）、`physical_units_ingested_total`、`physical_bytes_presented_total`、`framing_bytes_presented_total`、`total_digits_generated`。

已有云主机 `state_version = 3` 状态可直接加载并迁移到 v4：`processed_timestamps` 映射为 `processed_identities`，计数器、待处理字节和分段记录保持不变，迁移本身不重写文件，下一次成功调用才提交新状态。

## 4. 真实数据接入细节

### NMDB（OULU / APTY / NAIN）

- 数据：`phase4/NMDB/historical/<station>_7d_original.csv` 与 `phase4/NMDB/live/new/<station>.csv`。
- 合并时历史窗口优先，实时文件只补未出现时间戳，避免历史与实时重叠记录重复进入。
- `countrate_counts_per_s` 以 `<f8` 编码；非有限值/缺失时间戳丢弃并计数，不插值。
- 每个 60 s 缺口关闭当前段；段内不足 64 字节尾部丢弃，不跨段混合。

### GOES（GOES-18 / GOES-19 XRS-B）

- 数据：NOAA SWPC 7 天业务 JSON 快照。
- 仅保留 `energy == "0.1-0.8nm"` 且卫星编号匹配的行；
- 排除顺序：`electron_contaminaton == true` → 非有限/不可解析 `flux` → `flux <= 0` → 重复分钟时间戳；
- 本地快照实测：
  - GOES-18：10,077 条有效，0 条零值/污染；
  - GOES-19：10,076 条 XRS-B 行中，1,434 条带电子污染标记的零值 + 1 条未标记零值被排除，剩 8,641 条有效。
- 该过滤是数据质量保护，不代表剩余业务值已被证明为科学质量真值；`electron_contaminaton` 的字段含义与未标记零值需继续监测。

### Parkes（J0437-4715 / J1022+1001）

- 复用本地真实 `.rf` 文件，不新增下载。
- 每个 SUBINT 先用现有 `purify_payload`（去均值 → 一阶差分 → 逐序列 median/MAD 截尾 → int16 小端）净化，再进入统一白化。
- J0437：4 个 SUBINT，净化后 4,713,650 个残差（9,427,300 字节），MAD 剔除 334 个值；
- J1022：3 个 SUBINT，净化后 3,535,265 个残差（7,070,530 字节），MAD 剔除 223 个值。
- 每个 SUBINT 独立成段；不足 64 字节尾部丢弃，不跨 SUBINT 拼接。

### IceCube ODF

- 使用仓库中 `icecube_random/raw/` 的三份真实公开 ODF 样本（均为校准/触发/筛选后的 DOM hit 流，不是原始 PMT 波形）：
  - `ICECUBE_ODF_QT`：`LargeNChSample_122252.odf.gz`（2013-04-27 run 122252，1,329 事件 / 1,788,984 hits）；
  - `ICECUBE_ODF_IC59_RUN115150`：`test-data/Level1_IC59_data_Run00115150_Part00000000.odf.gz`（2010-01-01 IC59，8,348 事件 / 466,727 hits）；
  - `ICECUBE_ODF_RUN121585`：`neutrinos_run_121585.odf.gz`（2013-01-09～10，71 事件 / 15,975 hits，足够 10,000 骰子但不宜单独作大样本）。
- 三者共用同一帧协议：保留每个事件原始 `FRAME_START + uint64_be(n_hits) + n_hits × (raw q 8B + raw t 8B) + FRAME_END`；分别绑定各自文件 SHA-256 与事件身份，互不混用。
- 帧长常量：55 字节标记 + 8 字节计数 = 56 字节 framing（实测 `len(FRAME_START)=22`、`len(FRAME_END)=26`）；每 hit 16 字节真实载荷。
- 每个事件独立成段；默认每次最多扫描 64 个事件（`--icecube-max-events` 可调），结果明确写 `events_scan_limit` 与 `events_scan_limit_reached`，未扫描事件不会被当作“没有”。
- 旧 `icecube_dice_1000.txt` 为历史一次性流式输出，未迁移其旧计数逻辑；新接口从独立状态重新生成。

## 5. 验证结果

运行：

```bash
python -m unittest tests.test_multisource -v
python -m unittest discover -s tests -v
python scripts/verify_multisource_integration.py
```

- 主仓库全量测试：`104 tests OK`（原 96 项 + 新增 8 项多源测试）。
- 新增测试覆盖：八源真实文件可用性与质量计数、phase4 1000 位精确复现、核心白化块公式与 `generate_dice` 等价、分批/重启一致、独立 Python 子进程通过 CLI 恢复状态、新观测不足拒绝且不改写状态、NMDB 60 s 缺口分段、Parkes SUBINT 身份与新观测去重、IceCube 事件身份与增量扫描恢复、云主机 v3 状态迁移、乱序摄取拒绝。
- 八源真实数据各生成 100 位骰子并记录在 `reports/phase5_multisource_verification.json`：

| 来源 | 本次新增观测 | 哈希块 | 哈希输出字节 | 本批物理输入量 | 输出位数 |
|---|---:|---:|---:|---|---:|
| NMDB_OULU | 10,109 | 1,263 | 40,416 | 10,109 个 1 分钟值 | 100 |
| NMDB_APTY | 10,109 | 1,263 | 40,416 | 10,109 个 1 分钟值 | 100 |
| GOES18_XRSB | 10,077 | 1,259 | 40,288 | 10,077 个 1 分钟值 | 100 |
| PARKES_J0437_PSRFITS | 4 | 147,300 | 4,713,600 | 4,713,650 个净化残差 | 100 |
| PARKES_J1022_PSRFITS | 3 | 110,475 | 3,535,200 | 3,535,265 个净化残差 | 100 |
| ICECUBE_ODF_QT | 8 | 2,281 | 72,992 | 9,113 个 DOM hit（145,808 B q/t） | 100 |
| NMDB_NAIN | 6,125 | 758 | 24,256 | 6,125 个 1 分钟值 | 100 |
| GOES19_XRSB | 8,641 | 1,078 | 34,496 | 8,641 个 1 分钟值 | 100 |

注意：PARKES 哈希块数包含整个 SUBINT 净化载荷的块，但本次只消费其中 100 位骰子所需的少数字节；剩余白化字节保存在临时状态中（验证脚本结束后临时目录销毁）。IceCube 验证脚本为控制报告体积显式使用 `icecube_max_events=8`（8 个真实事件、9,113 个 hit）；统一接口与 Web Studio 默认扫描上限为 64 个事件，并明确报告 `events_scan_limit` / `events_scan_limit_reached`。实际生成数字序列见验证 JSON 的 `sources_generated[].digits`。

## 6. 使用方式

```bash
# 列出 10 个来源的可用性、覆盖范围与质量计数
python -m lightyear_moment multisource --list-sources

# 从 NMDB OULU 真实 1 分钟观测生成 100 位骰子
python -m lightyear_moment multisource \
  --source NMDB_OULU \
  --start 2026-12-17T03:00:00Z --end 2026-12-24T04:09:00Z \
  --count 100 --state-dir .cache/ms_state \
  --out outputs/phase5_nmdb_oulu_100.txt --report reports/phase5_nmdb_oulu_100.json

# 仅摄取新观测到状态队列，不输出数字
python -m lightyear_moment multisource \
  --source GOES18_XRSB --start 2026-12-17T03:39:00Z --end 2026-12-24T03:36:00Z \
  --ingest-only --state-dir .cache/ms_state

# 生成 Parkes J0437 的 100 位骰子；第二次重复同一窗口不会重复摄取旧 SUBINT
python -m lightyear_moment multisource \
  --source PARKES_J0437_PSRFITS \
  --start 2000-01-01T00:00:00Z --end 2100-01-01T00:00:00Z \
  --count 100 --state-dir .cache/ms_state
```

Python 调用：

```python
from lightyear_moment.multisource import generate_from_source

result = generate_from_source(
    "GOES18_XRSB", "2026-12-17T03:39:00Z", "2026-12-24T03:36:00Z",
    count=100, state_dir=".cache/ms_state",
)
print(result["digits_generated"], result["text"])

# 同一持久状态接口可选输出格式（默认 dice 以兼容旧调用）：
decimal = generate_from_source(
    "GOES18_XRSB", "2026-12-17T03:39:00Z", "2026-12-24T03:36:00Z",
    count=100, state_dir=".cache/ms_state", out_format="decimal",
)
bounded = generate_from_source(
    "GOES18_XRSB", "2026-12-17T03:39:00Z", "2026-12-24T03:36:00Z",
    count=100, state_dir=".cache/ms_state", out_format="range",
    range_min=10, range_max=99,
)
```

CLI 同样支持 `--format decimal|dice|range` 以及 `--range-min/--range-max`；底层仍使用既有拒绝采样函数，输入、持久状态去重和“不足不提交”规则不变。`preview_source_window` 也可传入同样的格式参数做只读容量估算。

## 7. 诚实边界

- 本阶段交付的是**统一接入、质量过滤、状态恢复、去重与计量**，不是物理熵或不可预测性的证明。
- Parkes/IceCube 是历史静态真实数据；重复运行同一状态区间不会产生“新的物理熵”，只会得到未消费的既有白化字节或明确不足。
- `physical_bytes_presented_total`、`hash_output_bytes_this_call`、`digits_generated` 是三类不同量，不能互相替代；SHA-256 输出长度和 float64 编码长度都不是物理熵。
- 低熵来源（如 GOES-19 零值风险、IceCube 触发/校准筛选）即使统计输出未检出偏差，也不能据此声称其物理熵充足。

## 8. 增补：NMDB / GOES 近实时在线模式（2026-12-24）

保持原有本地快照模式、白化块公式、拒绝采样与 `state_version = 4` 全部不变，新增可选的在线最新快照路径：

| 来源 | 上游 URL | 数据定位 | 解析与过滤 |
|---|---|---|---|
| `NMDB_OULU` / `NMDB_APTY` / `NMDB_NAIN` | `https://www.nmdb.eu/rt/realtime.txt` | `near_real_time` | 按分号解析 `YYYY-MM-DD HH:MM:SS;STA;rate`，精确筛选目标站、有限数值；同一响应内重复分钟保留最后一次并计数 |
| `GOES18_XRSB` | `https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json` | `near_real_time` | 与本地加载器相同规则：`energy == "0.1-0.8nm"`、目标卫星、非电子污染、有限且 `flux > 0`、UTC 分钟去重；原始 JSON 字节逐字保留为数据文件 |
| `GOES19_XRSB` | `https://services.swpc.noaa.gov/json/goes/secondary/xrays-1-day.json` | `near_real_time` | 同上 |
| Parkes 两源 / IceCube | — | `archive` | 无公开近实时接口，在线模式明确拒绝（CLI/API 报错） |

在线抓取与缓存（`lightyear_moment/multisource/online.py`）：

- 使用 Python 标准库 `urllib` 匿名下载，带 User-Agent/Accept、响应大小上限（NMDB 2 MB、GOES 5 MB）、默认 20 s 超时与最多额外 2 次重试（指数退避 2/4 s；429/5xx 可重试并尊重 `Retry-After`，上限 8 s）。
- 默认缓存目录 `~/LightyearMoment/multisource_online_cache/<SOURCE>/`，可用 `--online-cache-dir`、`LIGHTYEAR_MULTISOURCE_ONLINE_CACHE_DIR`、Python 参数 `online_cache_dir` 或 Web 的 `online_cache_dir` 覆盖。
- 每次新内容写入 `{UTCstamp}_{raw_sha12}_raw.txt`（NMDB 另写标准化 CSV `{snapshot_id}_realtime_{STA}.csv`，表头 `timestamp_utc,countrate_counts_per_s`）、`{snapshot_id}_manifest.json` 与 `latest.json`。文件采用 `.tmp` + `os.replace` 原子写入，写后重新读取校验 SHA-256；若目标已存在但哈希不匹配则抛出 `SourceDataError`。
- manifest schema 为 `lightyear-moment.online-snapshot/v1`，记录来源 URL、抓取/创建时间、HTTP 状态、原始/数据字节数与 SHA-256、文件路径、质量统计（原始行/数据行/目标站/其他站/畸形行/无效站/响应内重复分钟/有效行）、覆盖起止、最新观测时间与观测年龄；并声明 `no_interpolation=true`、`no_gap_fill=true`、`archive_source=false`。
- 若最新下载字节与 `latest.json` 记录的 raw SHA-256 相同且文件哈希校验通过，复用已有不可变快照（`cache_reused=true`），只更新抓取时间与观测年龄，不重复落盘。
- **网络或解析失败绝不回退本地数据**，直接抛 `SourceUnavailableError` / `SourceDataError`；失败不会创建空缓存目录，也不会写状态文件。

状态与迟到/修订策略：

- 在线路径直接解析本次不可变快照，不读写本地加载器的内存缓存，避免返回过期抓取时间；随后仍走既有 `preview_source_window` / `generate_from_source` 去重与持久状态协议，只摄取未处理的 UTC 分钟身份。
- 同一响应内重复分钟：后者覆盖前者；已经进入持久状态的分钟即使上游后续修订也永不重新摄取；跨快照迟到观测若早于已提交段末，继续触发既有 `OutOfOrderIngestError`，不会静默丢弃或改写历史状态。
- 请求在线归档来源（Parkes / IceCube）会明确报错；未指定 `online` 时行为与本地模式完全一致（`data_mode=local_snapshot` / 原 NMDB 本地模式）。

接口与 CLI：

- `load_source(..., online=False, online_cache_dir=None, online_timeout=20.0, online_retries=2, fetched_at=None)`；`preview_source_window` / `generate_from_source` 透传同名参数。结果新增 `data_mode`、`data_role`、覆盖范围与 `online_fetch`（在线时）。
- `source_summary` 与 Web `/api/multisource/sources` 新增 `data_role`、`online_supported`、`online_url`、`online_mode_note`。
- CLI：`python -m lightyear_moment multisource --source NMDB_OULU --start ... --end ... --count 10 --online [--online-cache-dir DIR] [--online-timeout 20] [--online-retries 2]`。

验证：`tests/test_multisource_online.py` 5 项（元数据/归档拒绝；NMDB 模拟快照缓存/哈希/标准化/复用/增量去重/预览一致；GOES 质量过滤与复用；网络失败不回退且不建状态/空目录；无效载荷拒绝与缓存篡改检测）通过；主仓库全量 `121 tests OK`。另做真实匿名联网 smoke（NMDB OULU 实时快照 69 行、GOES-18 XRS-B 1 日快照 1,438 条有效行）与无头 Chrome 前端端到端流程验证。GOES 在线源为 SWPC 1 分钟业务产品，不是 NCEI 1 秒科学级数据；近实时不等于实时，观测年龄由 manifest 明示。