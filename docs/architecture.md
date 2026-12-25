# Architecture / 架构与流程

## 1. 高层数据流

```mermaid
flowchart TD
    A[Raw pulsar observations<br/>PSRFITS .rf / .fil / SigMF] --> B[Source adapters<br/>sources/psrfits.py, fil.py, sigmf.py]
    B --> C[Time / length slicer<br/>timeaxis/slicer.py]
    C --> D[Purification<br/>core/purify.py]
    D --> E[Multi-source fusion<br/>sources/merge.py<br/>sequential / interleave / hash_mix]
    E --> F[Whitening<br/>core/whiten.py<br/>SHA-256 CTR or HKDF/HMAC expand]
    F --> G[Unbiased rejection mapping<br/>core/map_digits.py<br/>decimal / dice / range / 1-based index]
    G --> H[Outputs + JSON reports<br/>outputs/, reports/]
    H --> I[Decimal validator + urandom control<br/>validators/decimal_validator.py]
    C --> J[Anchor / Anniversary Mode<br/>anchor.py]
    F --> J
    J --> K[observed_window or phase_extrapolated<br/>never mislabeled]
```

## 2. 模块职责

| 路径 | 职责 |
|---|---|
| `lightyear_moment/config.py` | 仓库路径、版本、受保护历史产物 SHA-256 注册表、v1 域分离标签 |
| `lightyear_moment/configfile.py` | TOML 配置校验、批处理顺序执行、`--resume` 状态缓存（不保存盐/种子） |
| `lightyear_moment/streaming.py` | 单源 PSRFITS + `direct_extract` 分块流式规划/读取/净化/白化，报告记录 `streaming.enabled` |
| `lightyear_moment/sources/registry.py` | 内置源目录、CSIRO DAP 查询、缓存、Range 续传、有限重试、大小/SHA-256 校验、403 回退与安全安装 |
| `lightyear_moment/sources/online.py` | 在线优先数据源解析：按文件名或 `pulsarName` 查询 CSIRO DAP、筛选真实原始 PSRFITS、下载/缓存/哈希校验与辅助本地回退；不持久化预签名链接 |
| `lightyear_moment/automation.py` | 高层自动任务 `run_job`：联网解析 → 校验 → 生成/纪念模式 → 输出独立任务文件夹（result/report/provenance）；供 CLI `run` 与独立 UI 项目调用 |
| `lightyear-moment-studio`（独立项目） | 本地轻量 Web UI（标准库 HTTP 服务 + 单页表单）：填参数、后台任务、进度、打开结果文件夹；只依赖核心包，不复制处理逻辑 |
| `lightyear_moment/sources/base.py` | 数据源抽象、MJD/UTC 工具、SHA-256 文件与时间格式 |
| `lightyear_moment/sources/psrfits.py` | PSRFITS（`.rf` / `.fits`）SUBINT 解析、头部与覆盖块元数据 |
| `lightyear_moment/sources/fil.py`, `sigmf.py` | SIGPROC `.fil` 与 SigMF 解析适配器（**仅合成测试夹具验证**） |
| `lightyear_moment/timeaxis/slicer.py` | 按时间窗/时长/样本数切片，越界严格报错；可选相位外推仅显式启用 |
| `lightyear_moment/cli.py` | CLI 入口；新增 `purify` 子命令可选 `--mode legacy_int16_clip|int32_diff_low8|mod16_wrap` 与 `--mod16-output low8|u16le`，默认仍为 legacy |
| `lightyear_moment/core/purify.py` | 去均值 → 一阶差分 → MAD 截尾 → 量化；默认 `legacy_int16_clip`（int16 小端，历史兼容），可选无裁剪 `mod16_wrap`（low8 / u16le）与 `int32_diff_low8` |
| `lightyear_moment/entropy_assessment_v2.py` | 保熵量化口径生成与 SP 800-90B 非 IID 复测；只写独立 `entropy_assessment_v2/` 与 `reports/entropy_assessment_v2.json`，不覆盖 v1 |
| `lightyear_moment/sources/merge.py` | 单源/多源融合、字节预算、逐块溯源映射 |
| `lightyear_moment/core/whiten.py` | 域分离 SHA-256 计数器白化（direct_extract）与 HKDF/HMAC 扩展（csprng_expand）；私密盐仅内存 |
| `lightyear_moment/core/map_digits.py` | 拒绝采样：十进制、骰子、任意区间、1-based 索引 |
| `lightyear_moment/pipeline.py` | 端到端生成入口 `generate_entropy`、报告、受保护哈希校验 |
| `lightyear_moment/validators/decimal_validator.py` | 十进制频数/2-gram/分段/Gap/自相关/Ljung-Box/游程与双样本比较 |
| `lightyear_moment/anchor.py` | LST、地平坐标、离线/在线星表、纪念模式诚实边界 |
| `lightyear_moment/final_summary.py` | 阶段三汇总构造器（历史兼容） |
| `lightyear_moment/cli.py` | `inspect-sources`, `slice-test`, `slice`, `generate`, `validate-decimal`, `catalog`, `anniversary`, `final-summary`, `acquire`, `batch`, `run`（一键自动任务）；全局 `--version`/`--config` |
| `scripts/build_dist.py` | 构建 wheel/sdist（`--all` 另构建 PyInstaller 单文件可执行程序） |
| `Dockerfile`, `packaging/lightyear-moment.spec` | 可选容器镜像与单文件 exe 打包定义 |
| `lightyear_moment/compat_pulsar_entropy.py` | 旧包名 `pulsar_entropy` 内存别名注册 |
| `pulsar_entropy/` | 兼容包入口 + 历史受保护 data/outputs/reports 原路径归档 |
| `scripts/build_repo_manifest.py` | 校验 33 个受保护文件并生成 `reports/repo_manifest.json` |

## 3. 核心接口

- `generate_entropy(paths, *, out_path, report_path, merge_mode, start_time, end_time, data_length, duration_seconds, output_digits, out_format, range_min, range_max, expand_mode="direct_extract", take_from_index=None, take_count=None, allow_phase_extrapolation=False, ...)`
- `anchor.generate_anniversary(...)` / CLI `anniversary`
- `run_decimal_validation(...)`、`compare_two_samples(...)` / CLI `validate-decimal`
- 兼容别名：`import pulsar_entropy`、`python -m pulsar_entropy`、`pulsar-entropy`（安装后）均转发至 `lightyear_moment`。

## 4. 切片与索引语义

1. 每个输入源独立解析真实覆盖窗口；`start_time` 缺省使用该源最早块。
2. `end_time` / `data_length` / `duration_seconds` 控制切片终点；显式窗口越界时报错，不静默扩张。
3. `direct_extract` 输出长度不足时仅在真实覆盖内按几何步进 dynamic refill，不跨源替代。
4. `--take-from-index` 是白化流中已接受符号的 1-based 位置；`--take-count` 是随后连续符号数量。
5. `csprng_expand` 用真实物理熵经 HKDF-Extract 得 PRK，再由 HMAC-SHA256 计数器扩展；报告强制标注非一字节对一字节。

## 5. 流式生成路径

`generate --streaming auto|on|off`（默认 `auto`）仅在单源 PSRFITS、`direct_extract`、`sequential` 且估算需要读取的原始数据量 ≥ 阈值（默认 64 MiB）时自动启用；`on` 可强制，不支持的组合明确报错，`off` 始终走批式路径。流式路径先通过 `slice_source(..., read_data=False)` 不加载载荷完成覆盖/块规划，再按 `phase_bins` 行对齐逐块读取 SUBINT 数据、净化、送入 `StreamingSHA256CounterWhiten`；其输出与批式 `sha256_counter_whiten_v2` 同公式并可逐字节对照。报告 `streaming` 段记录 `enabled`、`chunk_rows`、`blocks_used` 与 `full_raw_payload_loaded_in_memory=false`。该优化只改变读取/内存方式，不改变数据来源、白化公式或诚实标注。

## 6. 自动任务与独立 UI 的边界

```
Web UI (lightyear-moment-studio, separate repo)
        │  POST /api/jobs  (params only)
        ▼
lightyear_moment.automation.run_job
  ├─ 1. 在线优先 source resolver (sources/online.py)
  │      ├─ 已登记源：CSIRO DAP 精确记录 → 下载/缓存 → SHA-256 校验
  │      ├─ 其他星表星：pulsarName 查询 → 筛选原始 PSRFITS → 下载 → 本地算 SHA-256
  │      └─ 在线失败/显式离线：已验证本地副本或缓存（source_status 如实标注）
  ├─ 2. generate_entropy 或 run_anniversary
  └─ 3. 导出独立文件夹：result.txt / report.json / provenance.json
```

- UI 项目不包含解析、白化、校验或数据源逻辑，仅收集参数、启动后台任务、轮询进度与展示/打开结果文件夹；核心包不依赖 UI。
- 任务参数与 provenance 不保存私有盐、内部种子或预签名下载链接。

## 7. 域分离与兼容性

- v1.0.0 新生成默认标签：
  - `lightyear-moment:v1:whiten:sha256-ctr`
  - `lightyear-moment:v1:csprng-expand:hkdf-sha256`
  - `lightyear-moment:v1:merge:hash-mix`
- 历史阶段 2/3 封存输出使用 `pulsar-entropy:v2:*` 标签，其文件与 SHA-256 原样保留，不重算、不回溯修改。
- 所有报告记录 `domain_label_version_note`，避免把新旧域标签混为一谈。