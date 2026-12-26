# 光年一瞬 / Lightyear Moment

> “尽管宇宙有 138 亿年，尽管脉冲星向我们发射了无数次信号，但是唯有那一次跨过数亿光年，见证了我们相遇。”

**光年一瞬（Lightyear Moment）** 是一个实验型物理熵随机数生成器：它直接读取**一手脉冲星原始观测数据**（Parkes 64 m PSRFITS `.rf`，**不是**计时残差、不是合成数据、不是普通随机文件），经过净化、SHA-256/HKDF 白化、拒绝采样，输出十进制数字、骰子点数、任意整数区间值，以及基于时间与天空位置的时间锚定/纪念数字（Anchor / Anniversary Mode）。

- 英文仓库名：`lightyear-moment`
- Python 主包：`lightyear_moment`（旧包名 `pulsar_entropy` 保留为兼容导入与 CLI 别名）
- 当前版本：`1.0.0`

---

## 项目理念与处理链路

```
真实原始脉冲星观测数据（PSRFITS / 可选 .fil / SigMF 适配器）
        │  identity / hash 溯源、不做任何数据伪造
        ▼
净化 purification：去均值 → 一阶差分 → MAD 截尾 → 量化字节
        │  默认 legacy_int16_clip（兼容旧管道）；可选 mod16_wrap / int32_diff_low8 无裁剪口径
        ▼
多源融合（sequential / interleave / hash_mix）
        ▼
SHA-256 计数器白化（direct_extract）或 HKDF/HMAC 扩展（csprng_expand）
        │  私密盐仅存在于内存，不落盘、不打印
        ▼
无偏拒绝采样：十进制 0–9 / 骰子 1–6 / 任意区间 [min,max]
        ▼
十进制随机性验证套件 · urandom 对照组 · 时间锚定纪念模式
```

时间/长度切片严格落在真实观测覆盖窗口内；多源融合的每个融合块都记录源文件 SHA-256、切片 UTC 窗口、块索引与字节范围，形成可复核的多源溯源链。

### 保熵量化口径与 SP 800-90B 复测（v2）

默认 `legacy_int16_clip` 保持历史管道逐字节兼容（圆整后裁剪到 signed int16，每个残差 2 字节小端）。在对真实 PSRFITS 折叠计数残差做统计评估时发现该默认量化会把约 2.32% 残差裁剪到 int16 边界；这是**量化偏置**，不是物理信号本身。

`core.purify.purify_payload(..., quantization_mode=...)` 新增可选无裁剪口径（默认不变）：

- `legacy_int16_clip`：旧默认，int16 裁剪 + 小端 2 字节/残差；
- `int32_diff_low8`：残差圆整后在 int32 范围保存，取小端低 8 位（1 字节/残差，裁剪数 0）；
- `mod16_wrap`：残差按 `2^16` 取模回绕为 uint16 不裁剪；`mod16_output="low8"` 取低 8 位（1 字节/残差），`mod16_output="u16le"` 输出完整小端 uint16（2 字节/残差）。

对同一组整数残差，`mod16_wrap` 的 low8 与 `int32_diff_low8` 数学上都等于 `residual mod 256`，因此两条流相同；完整 `u16le` 流是额外复核流。v2 评估（`python -m lightyear_moment.entropy_assessment_v2`）复用官方 NIST SP 800-90B 非 IID 工具复测，并输出到独立路径 `entropy_assessment_v2/` 与 `reports/entropy_assessment_v2.json`，不覆盖 v1 产物。该评估对象是**折叠 PSRFITS 观测计数的差分涨落**，不是未折叠基带 IQ 或原始望远镜电压；无裁剪量化只消除 int16 饱和造成的派生字节流偏置，不增加物理熵，统计最小熵也不是物理熵绝对下界证明。

CLI 可选口径（默认 `legacy_int16_clip` 不变）：

```bash
python -m lightyear_moment purify --source data_raw/paf_241017_160822_B02.rf \
  --mode mod16_wrap --mod16-output low8 --out outputs/v2_mod16_low8.bin --stats-out outputs/v2_mod16_low8_stats.json
```

`--mode` 可选 `legacy_int16_clip | int32_diff_low8 | mod16_wrap`；`--mod16-output` 可选 `low8 | u16le`。该子命令只写统计摘要与所选字节流，不输出私有盐、内部种子或原始载荷文本；主 `generate` 仍默认使用旧口径以保持历史兼容。

---

## 快速开始

要求 Python ≥ 3.10，核心运行依赖 `numpy` 与 `scipy`。

```bash
python -m pip install -r requirements.txt
# 可选：以可编辑方式安装命令行入口 lightyear-moment
python -m pip install -e .
```

所有示例都可直接在仓库根目录离线运行（两份真实 `.rf` 原始观测已随仓库保留）：

```bash
# 查看真实观测元数据与可切片时间窗口
python -m lightyear_moment inspect-sources \
  --sources data_raw/paf_241017_160822_B02.rf

# 查看离线星表（2 颗带本地真实观测文件 + 8 颗历史参考 + 127 颗公开在线来源条目 = 137 颗）
python -m lightyear_moment catalog

# 生成 1000 位十进制随机数字（direct_extract，不使用 CSPRNG 扩展）
python -m lightyear_moment generate \
  --sources data_raw/paf_241017_160822_B02.rf \
  --output-digits 1000 --format decimal --expand-mode direct_extract \
  --out outputs/release_demo_decimal_1000.txt --report reports/release_demo_decimal_1000.json

# 生成 100 个 1..100 区间随机数
python -m lightyear_moment generate \
  --sources data_raw/paf_241017_160822_B02.rf \
  --output-digits 100 --format range --range-min 1 --range-max 100 \
  --out outputs/demo_range_1_100.txt --report reports/demo_range_1_100.json

# 从十进制流第 520 位起取 8 位（1-based）
python -m lightyear_moment generate \
  --sources data_raw/paf_241017_160822_B02.rf \
  --take-from-index 520 --take-count 8 --format decimal \
  --out outputs/demo_take_520_8.txt --report reports/demo_take_520_8.json

# 多源融合（真实 J0437-4715 + 真实 J1022+1001）
python -m lightyear_moment generate \
  --sources data_raw/paf_241017_160822_B02.rf \
            pulsar_entropy/data/downloads/paf_241013_233305_B01.rf \
  --merge-mode hash_mix --output-digits 300 --format decimal \
  --out outputs/demo_multisource.txt --report reports/demo_multisource.json

# 十进制验证套件（100,000 位脉冲星流 vs os.urandom 对照）
python -m lightyear_moment validate-decimal \
  --pulsar-digits outputs/stage2_decimal_100000.txt \
  --control-digits outputs/decimal_control_urandom.txt \
  --report reports/release_decimal_validation.json

# 纪念模式：覆盖窗口内 → observed_window
python -m lightyear_moment anniversary \
  --anchor-time 2024-10-17T16:08:40Z \
  --anchor-lat -32.998 --anchor-lon 148.263 \
  --start-index 520 --take-count 8 --digit-mode decimal \
  --allow-phase-extrapolation false \
  --out outputs/release_anniversary_observed.txt \
  --report reports/release_anniversary_observed.json

# 纪念模式：覆盖窗外默认严格报错；显式允许时标记 phase_extrapolated
python -m lightyear_moment anniversary \
  --anchor-time 2024-10-18T16:08:40Z \
  --anchor-lat -32.998 --anchor-lon 148.263 \
  --start-index 520 --take-count 8 --digit-mode decimal \
  --allow-phase-extrapolation true \
  --out outputs/release_anniversary_phase_extrapolated.txt \
  --report reports/release_anniversary_phase_extrapolated.json

# 核对两份真实原始观测的大小与 SHA-256（可选：从可信 URL 重新下载并校验）
python scripts/verify_observations.py

# 一条命令自动任务：联网查找/下载/校验真实观测 → 生成 → 输出文件夹
python -m lightyear_moment run --mode generate --count 1000
python -m lightyear_moment run --mode anniversary --pulsar J0437-4715 \
  --time 2024-10-17T16:08:40Z --count 8 --start-index 1

# 数据源目录 / 缓存 / 断点续传下载（辅助校验与缓存管理；run 默认联网优先）
python -m lightyear_moment acquire --list
python -m lightyear_moment acquire --target all            # 自动重试 + Range 续传 + 校验
python -m lightyear_moment acquire --target all --offline  # 仅校验本地/缓存副本
python -m lightyear_moment acquire --target primary --install  # 校验后安装到项目 data_raw/（不覆盖受保护文件）

# 分块流式生成（只读取需要的 PSRFITS phase-bin 行，不把完整原始载荷载入内存）
python -m lightyear_moment generate \
  --sources data_raw/paf_241017_160822_B02.rf \
  --output-digits 1000 --streaming on \
  --out outputs/demo_streaming_1000.txt --report reports/demo_streaming_1000.json

# TOML 配置默认值 + 批处理任务（支持 --resume 跳过已完成任务）
python -m lightyear_moment batch --config examples/batch.toml --resume

# 第五阶段统一多源持久状态接口（10 个真实来源：NMDB 三站 / GOES 两星 / Parkes 两星 / IceCube ODF 三样本）
python -m lightyear_moment multisource --list-sources
python -m lightyear_moment multisource \
  --source NMDB_OULU --start 2026-12-17T03:00:00Z --end 2026-12-24T04:09:00Z \
  --count 100 --state-dir .cache/ms_state \
  --out outputs/phase5_nmdb_oulu_100.txt --report reports/phase5_nmdb_oulu_100.json
# 近实时在线模式（NMDB OULU/APTY/NAIN 与 GOES-18/19 XRS-B 可在线刷新最新公开快照；Parkes/IceCube 仅归档）
python -m lightyear_moment multisource \
  --source NMDB_OULU --start 2026-12-24T00:00:00Z --end 2026-12-25T00:00:00Z \
  --count 10 --online --online-cache-dir .cache/ms_online_cache \
  --state-dir .cache/ms_state_online
# 统一多源接口支持 --format decimal|dice|range（默认 dice），例如：
python -m lightyear_moment multisource \
  --source NMDB_OULU --start 2026-12-17T03:00:00Z --end 2026-12-24T04:09:00Z \
  --count 100 --format range --range-min 10 --range-max 99 \
  --state-dir .cache/ms_state --out outputs/phase5_range_100.txt
python scripts/verify_multisource_integration.py   # 八源真实数据冒烟验证与报告

# 打包分发
python scripts/build_dist.py --all   # wheel + sdist + PyInstaller 单文件 exe（输出到 dist/）
docker build -t lightyear-moment .   # 可选容器镜像
lightyear-moment --version           # 安装后主入口

# 兼容旧包名/旧命令
python -m pulsar_entropy --help
pulsar-entropy --help        # 安装后提供的兼容 console script
lightyear-moment --help      # 主 console script
```

> 说明：`outputs/` 与 `reports/` 根目录包含已封存的历史受保护文件副本。CLI 默认输出带 UTC 时间戳的新文件名；若显式指定的 `--out` / `--report` / `--csv-dir` 命中受保护历史产物路径，会默认拒绝写入，必须显式加 `--force`。请优先使用新文件名或在临时目录中试验。
>
> `.gitattributes` 将原始 `.rf` 标为 binary，并将 `outputs/**`、`reports/**` 与阶段 0 受保护文本标为 `-text`，防止 Windows 换行转换改变受保护文件 SHA-256。

---

## 模块结构

```
lightyear-moment/
├─ README.md / LICENSE / DATA_LICENSE.md / NOTICE / CITATION.cff / PROVENANCE.md / CHANGELOG.md
├─ pyproject.toml / requirements.txt / .gitignore / .gitattributes
├─ Dockerfile / .dockerignore   # 可选容器镜像
├─ packaging/                   # PyInstaller spec 与入口（单文件 exe 构建）
├─ docs/
│  ├─ architecture.md
│  ├─ data_sources.md
│  ├─ honesty_boundaries.md
│  └─ phase5_integration.md     # 第五阶段多源统一接入说明与诚实边界
├─ lightyear_moment/            # 主包（v1.0.0）
│  ├─ config.py                 # 路径、受保护产物哈希、v1 域分离标签
│  ├─ cli.py                    # lightyear-moment / python -m 入口
│  ├─ pipeline.py               # 净化→融合→白化→拒绝采样→报告
│  ├─ anchor.py                 # 时间锚定 / 纪念模式
│  ├─ final_summary.py          # 阶段三汇总构造
│  ├─ configfile.py             # TOML 配置加载 / 批处理 / --resume 状态缓存（不保存盐）
│  ├─ streaming.py              # 分块流式生成（单源 PSRFITS + direct_extract）
│  ├─ automation.py             # 高层自动任务 run_job：联网查找→校验→生成→输出文件夹
│  ├─ compat_pulsar_entropy.py  # 旧包名兼容注册
│  ├─ sources/                  # PSRFITS / .fil / SigMF / CTPA .npz / registry / online / china（CSIRO + 南山 + CTPA）/ fast_public（FAST 单脉冲）
│  ├─ multisource/              # 第五阶段统一多源持久状态接口（NMDB/GOES/Parkes/IceCube + ODF 解析）
│  ├─ timeaxis/                 # 时间/长度切片
│  ├─ core/                     # purify / whiten / map_digits
│  └─ validators/               # 十进制随机性验证套件与双样本比较
├─ pulsar_entropy/              # 兼容 shim + 历史受保护 data/outputs/reports 归档
│  ├─ __init__.py / __main__.py
│  ├─ data/downloads/           # 第二颗真实脉冲星 J1022+1001 原始观测
│  ├─ outputs/                  # 历史受保护输出（原路径不变）
│  └─ reports/                  # 历史受保护报告（原路径不变）
├─ phase4/                      # 云主机阶段四快照（五源原始数据/状态/输出/日志/报告）
├─ icecube_random/              # 云主机 IceCube ODF 代码、真实原始文件与历史输出/报告
├─ audit/                       # 第五阶段前置审计表、证据、脚本与 reports/ 中文报告
├─ tests/                       # 139 项 unittest（含多源接口 10 项与 README/CLI/中国来源/FAST 单脉冲测试）
├─ data_raw/                    # 主真实观测 J0437-4715 PSRFITS `.rf` + 元数据型 provenance sidecar
├─ outputs/                     # 公开输出树（含历史受保护文件副本 + release_demo）
├─ reports/                     # 公开报告树（含 release_demo 报告、phase5 多源验证与 repo_manifest.json）
├─ scripts/                     # build_repo_manifest.py / verify_observations.py / verify_multisource_integration.py / build_dist.py
├─ examples/                    # TOML 配置与批处理示例
├─ legacy/stage0/               # 阶段 0 实验脚本与辅助 CSV 的只读归档
```

---

## 一键自动任务与独立 Web UI

- **核心自动任务 `run`**：`python -m lightyear_moment run --mode generate --count 1000` 会按“联网优先查找真实观测 → 下载到本地缓存并校验 → 生成 → 输出文件夹”自动完成。输出目录默认 `~/LightyearMoment/outputs/`，每次任务生成一个独立子目录，里面固定包含 `result.txt`、`report.json`、`provenance.json`。常用参数：`--mode generate|anniversary`、`--pulsar auto|星名`、`--time`、`--count`、`--format decimal|dice|range`、`--range-min/--range-max`、`--start-index`、`--allow-phase-extrapolation`、`--output-dir`、`--offline`（仅离线辅助模式）。 
- **联网优先、本地/缓存辅助**：`sources/online.py` 对已登记的两份真实源按注册文件名/大小/SHA-256 查询 CSIRO DAP 并下载校验；对星表中其他真实脉冲星按 `online_sources` 顺序尝试公开档案：CSIRO DAP 原始 PSRFITS、新疆天文台南山 25 m 公开 `.FTp`（`sources/china.py`，多文件聚合 PSRFITS 头校验）、国家天文科学数据中心 CTPA DR1 积分偏振轮廓 `.npz`（`sources/ctpa.py`，处理后产品且无时间轴），以及 ScienceDB 上 FAST 单脉冲 PSRFITS 归档 `J1922+3745`（`sources/fast_public.py`：每次在线列出公开文件树后只下载 1 个选中的 `.pazi` 单脉冲文件，约 16.9 MB，**不下载整个 4.27 GB 数据集**）。下载后本地计算 SHA-256 并写入 provenance（不声称哈希由上游提供）。只有在线查询失败或用户显式 `--offline` 时，才回退到已验证本地副本/缓存，并在 `source_status` 中如实标注。预签名下载链接不会写入任何报告、provenance 或日志。
- **其他物理来源的在线最新快照**：多源接口中的 `NMDB_OULU`、`NMDB_APTY`、`NMDB_NAIN` 与 `GOES18_XRSB`、`GOES19_XRSB` 标记为 `near_real_time`，可加 `--online` 匿名获取公开近实时/业务数据（NMDB `realtime.txt`、NOAA SWPC `xrays-1-day.json`）。每次下载的原始字节与标准化数据作为不可变快照缓存在 `~/LightyearMoment/multisource_online_cache/`（可用 `--online-cache-dir` 或 `LIGHTYEAR_MULTISOURCE_ONLINE_CACHE_DIR` 修改），附 SHA-256 与 `online-snapshot/v1` manifest；相同内容复用且不重复落盘。在线请求失败会直接报错，**不回退到本地快照**、不创建状态或空缓存目录。`PARKES_J0437_PSRFITS`、`PARKES_J1022_PSRFITS`、`ICECUBE_ODF_QT`、`ICECUBE_ODF_IC59_RUN115150`、`ICECUBE_ODF_RUN121585` 明确为 `archive` 归档来源，请求在线模式会被拒绝；不加 `--online` 时继续使用原有本地真实快照与全部既有校验。IceCube 三个 ODF 源共用同一事件帧协议，分别绑定各自的 ODF 文件 SHA-256 与事件身份：`ICECUBE_ODF_QT` 默认 2013 run 122252 大样本，`ICECUBE_ODF_IC59_RUN115150` 为 2010 IC59 样本，`ICECUBE_ODF_RUN121585` 为 2013-01 小样本。
- **独立 Web UI 项目**：`lightyear-moment-studio` 是单独仓库的本地轻量 Web UI，只依赖核心包，不复制处理逻辑。启动后自动打开浏览器：选模式、选脉冲星、填位数/时间 → 点击“开始生成” → 自动跑完并把文件放进输出文件夹，界面提供“打开文件夹”和文件下载；`observed_window` / `phase_extrapolated` 诚实标签直接可见。运行方式：在核心仓库执行 `pip install -e .`，在 UI 仓库执行 `pip install -e . && lightyear-moment-studio`（或 `python -m lightyear_moment_studio`）。

## 数据源自动获取、流式生成与批处理

- **内置源目录与下载缓存**：`acquire` 读取内置 `SOURCE_CATALOG`（主源 `paf_241017_160822_B02.rf` 与第二真实源 `paf_241013_233305_B01.rf` 的期望字节数、SHA-256、CSIRO DAP 查询信息），下载前先查项目本地路径与缓存（默认 `.cache/lightyear-moment/`，可用 `--cache-dir` 或环境变量 `LIGHTYEAR_CACHE_DIR` 覆盖）。下载支持 HTTP Range 断点续传、有限重试、每次落盘后强制校验大小与 SHA-256；遇到 401/403/404 时不会盲目循环重试，而是给出明确的手动下载与 CSIRO 回退说明。`--offline` 只做本地/缓存校验；`--install` 仅在校验通过且不覆盖既有受保护文件时安装到项目路径。
- **配置与批处理**：TOML 配置支持 `[defaults]` 与 `[[jobs]]`，示例见 `examples/lightyear-moment.toml`、`examples/batch.toml`；`batch --resume` 通过 `.cache/.../batch_state.json` 校验配置哈希、报告与输出存在后跳过已完成任务。状态缓存和报告中绝不写入盐/种子。
- **分块流式与内存控制**：`--streaming auto|on|off`（默认 `auto`，单源 PSRFITS + `direct_extract` + `sequential` 且规划数据量达到阈值 64 MiB 时自动启用；`--streaming on` 可强制，不支持的组合会明确报错）。流式路径先做无载荷切片规划，再按 `phase_bins` 行对齐分块读取、逐块净化并增量白化 `SHA256(domain_sep || raw_chunk || salt || counter_be64)`，与批式实现同公式；报告记录 `streaming.enabled`、`full_raw_payload_loaded_in_memory=false`，仍保留 `salt_persisted=false`。
- **打包分发**：`pip install .` 安装后可运行 `lightyear-moment` / `pulsar-entropy` console scripts；`python scripts/build_dist.py --all` 生成 wheel、sdist 与 PyInstaller 单文件 exe（Windows 示例；exe 内置真实观测与受保护记录，可直接运行 `catalog`/`generate`）。wheel/sdist 只包含代码与元数据，不内置大体积 `.rf`，可用 `acquire` 自动获取。另提供 `Dockerfile`（容器入口 `lightyear-moment`，可挂载 `/cache` 持久化下载缓存）。

---

## 支持的数据格式与诚实标注

| 格式 | 状态 | 说明 |
|---|---|---|
| Parkes PSRFITS `.rf` / `.fits` | ✅ 真实文件验证 | 本仓库两份真实观测均为该格式：J0437-4715（主源）与 J1022+1001（第二真实源） |
| SIGPROC `.fil` | ⚠️ 仅测试夹具验证 | 仅由合成解析夹具验证解析逻辑，**未下载/未使用真实 `.fil` 脉冲星观测** |
| SigMF `.sigmf-data` + `.sigmf-meta` | ⚠️ 仅测试夹具验证 | 仅由合成解析夹具验证解析逻辑，**未下载/未使用真实 SigMF 脉冲星观测** |

任何 `.fil` / SigMF 解析夹具在流程中都会被标注为 `synthetic_parser_fixture_NOT_real_observation`，绝不冒充一手原始观测。

### 时间与长度切片规则

- 每个源独立按其真实观测覆盖窗口切片；`start_time` 缺省时从该源最早块开始。
- `end_time`、`data_length`（samples）、`duration_seconds` 三选一控制长度；显式窗口超出真实覆盖会报错，不会静默外扩。
- 输出长度驱动的 `direct_extract` 在真实覆盖内按几何增长进行 dynamic refill，但绝不越过显式窗口、绝不用其他源替代缺失源。
- 输出索引 `--take-from-index` 为 **1-based**，作用于白化后接受符号流。

### `direct_extract` vs `csprng_expand`

- **`direct_extract`**：每个白化输出块消耗独立净化原始字节，不使用 CSPRNG 扩展；需要更多输出时只能在真实观测覆盖内扩大切片。
- **`csprng_expand`**：用真实物理熵承载的最小样本量经 HKDF-Extract 得到 PRK，再以 HMAC-SHA256 计数器模式扩展输出。报告显式标注 `expand_mode="csprng_expand"`、`one_raw_byte_per_output_byte=false`，避免误认为“一字节原始样本对一字节输出”。

### 十进制拒绝采样

对白化后的字节流采用拒绝采样：仅接受 `b < 250`，取 `b % 10` 得到 0–9；被拒绝的字节计数写入报告。骰子采用 `b < 252 → b % 6 + 1`。该过程无偏，且与 `os.urandom` 对照组使用同一映射规则。

### 隐私盐与敏感数据

每次白化在内存中用 `os.urandom(32)` 生成私密盐，仅用于本次运行的域分离哈希；**不写入任何输出文件、报告、日志或终端**，也不输出内部种子或原始观测载荷内容。报告中仅记录盐长度、来源说明和 `salt_persisted=false`。

---

## 统计验证与对照组

`validators/decimal_validator.py` 对 100,000 位十进制序列（阶段二脉冲星流与同长度 `os.urandom` 对照）执行：

1. 0–9 频数卡方（df=9，α=0.05 临界值由 SciPy 计算）；
2. 2-gram 10×10 整体卡方（df=99）与逐行卡方（df=9）；
3. 3-gram 仅在样本量 ≥ 500,000 时运行；本次 100,000 位注明“样本量不足，仅保留 2-gram”；
4. 10 段 × 10,000 位分段稳定性、Bonferroni 校正（α=0.005，df=9，SciPy 精确临界值）、均值/方差范围与线性趋势 p 值；
5. 十进制 Gap 检验（几何分布 p=0.1，理论均值 9、方差 90，合理分箱卡方）；
6. 相邻自相关（lag 1–10）、Ljung-Box 与二值化（≥5 vs <5）Wald–Wolfowitz 游程检验；
7. 双样本比较：2×10 列联表卡方、双样本 KS、2-gram 转移矩阵组间 2×100 卡方。

关键 p 值与结论见 `reports/decimal_validation.json` 和 `reports/repo_manifest.json`。**统计检验未拒绝均匀性/不可区分性只表示“未检出显著差异”，不等于证明真随机**；多重检验还会放大族系假阳性风险。

---

## 时间锚定 / 纪念模式（Anchor / Anniversary Mode）

纪念模式把某个 UTC 时刻与观测者经纬度映射到真实脉冲星原始观测：

1. 候选目录优先尝试 ATNF Pulsar Catalogue / `psrqpy`；离线时使用项目内**137 条已知真实脉冲星**目录：J0437-4715、J1022+1001 有本地真实 PSRFITS 观测文件，其余 135 条为仅星表/在线获取参考条目（其中 8 条历史参考条目，127 条来自新疆天文台南山、CTPA DR1 与 ScienceDB FAST 单脉冲公开数据源，带 `online_sources` 与坐标来源），逐条记录 `coordinate_source`；也支持用户传入的本地目录文件。不伪造星表条目。仅带本地真实观测文件的条目可作离线熵源；仅星表条目参与天空高度排名但会被跳过并在报告中披露，联网 `run --source auto` 时按登记来源在线获取真实观测。
2. 由锚点时间（UTC/MJD）与经纬度计算当地恒星时 LST，将候选脉冲星 J2000 赤道坐标转换到地平坐标（高度角/天顶角），在**具备本地真实观测文件**的候选中选出地平高度最高的脉冲星。
3. 查找该星对应的真实本地原始观测文件：
   - 锚点落在文件真实观测块覆盖窗口内：按真实时间轴切片，标记 `anchor_mode="observed_window"`。
   - 锚点不在覆盖窗口内：
     - 默认 `--allow-phase-extrapolation false`：**明确报错**并列出该星可用真实观测窗口，不生成输出文件；
     - 显式 `true`：基于自转周期/相位做说明性外推，强制标记 `anchor_mode="phase_extrapolated"`、`observed_waveform_at_anchor=false`，并在报告中写明**“非该时刻实时原始观测信号”**。
4. 使用阶段二白化 + 十进制拒绝采样流，定位 1-based 第 `start-index` 位并取 `take-count` 位。
5. 终端仅简洁打印这 `take-count` 位数字；详细报告写入 `reports/anniversary_*.json`，含星名、RA/Dec、高度角、源文件与 SHA-256、实际或外推窗口、索引、消耗/拒绝字节数与输出 SHA-256，不含盐。

> 诚实边界：Parkes PSRFITS 的 SUBINT 是折叠/积分数据块；`observed_window` 表示所选真实观测块覆盖锚点时间，不代表在锚点瞬间实时录到了原始时间序列。`phase_extrapolated` 更绝非实时观测。

---

## 诚实边界与密码学定位

- 本项目是**实验型物理熵随机数生成器**，**不是**经过剩余哈希引理（leftover hash lemma）形式化证明的生产级密码学原语。
- 已对真实 PSRFITS 折叠观测计数的差分残差运行 NIST SP 800-90B 非 IID 统计最小熵评估（v1/v2），但该结果只是特定净化与量化口径下的统计估计，**不是物理熵绝对下界证明**，也未应用 leftover-hash-lemma 形式化证明；同样未建模物理层/望远镜链路攻击、篡改或选择输入攻击。
- 统计测试通过不等于密码学证明；`os.urandom` 对照未检出差异只说明在本套检验中不可区分。
- 严禁使用计时残差、合成数据或普通随机文件冒充脉冲星一手原始观测；`.fil` 与 SigMF 适配器仅经测试夹具验证，已在报告与文档中如实标注。
- 私密盐/内部种子/原始观测载荷不落盘、不打印。CLI 每次生成都会在内存中使用新的随机盐，因此同一命令不同次运行得到的数字流不同、不能跨运行复现；历史封存输出是当时运行结果的快照。
- 历史受保护文件（阶段 0–3 封存产物）路径与 SHA-256 保持不变；v1.0.0 新生成默认使用带版本的白化域标签 `lightyear-moment:v1:*`，历史封存输出仍对应旧的 `pulsar-entropy:v2:*` 标签，不回溯篡改。

更多细节见 [`docs/honesty_boundaries.md`](docs/honesty_boundaries.md)。

## 熵评估严谨化 v3（独立评估目录）

在不修改历史报告/受保护文件的前提下，新增 `lightyear_moment/entropy_rigor_v3.py`，对两份真实 Parkes 折叠 PSRFITS（J0437-4715 基准、J1022+1001 确认性留出）运行无裁剪量化、逐 SUBINT 分段 NIST SP 800-90B、IID、重启代理、健康测试原型、压缩率、跨源异质性与对抗控制；报告写入 `reports/entropy_assessment_v3.json`，输入与 NIST 原始输出在 `entropy_assessment_v3/`。

- 预注册协议：[`docs/entropy_protocol_v3.md`](docs/entropy_protocol_v3.md)
- 噪声源/基带数据边界：[`docs/noise_source_model_v3.md`](docs/noise_source_model_v3.md)
- 白化/提取器严谨性分析：[`docs/extractor_security_argument.md`](docs/extractor_security_argument.md)
- 威胁模型与声明矩阵：[`docs/threat_model_v3.md`](docs/threat_model_v3.md)
- 验证脚本：`python scripts/verify_rigor_v3.py`

v3 仍只评估**折叠观测计数差分残差**，不是未折叠基带 IQ/原始电压；不是物理熵绝对下界证明，也不是 NIST 认证。

---

## 数据来源与致谢

- **CSIRO Data Access Portal / Parkes 64 m PSRFITS**（原始观测来自 CSIRO Data Access Portal, `data.csiro.au`）。
- 第二真实源 `paf_241013_233305_B01.rf`（J1022+1001）：CSIRO DAP collection `csiro:77994`，`dataObjectId` `2981037v001`，landing URL `https://data.csiro.au/collection/csiro:77994`；完整 provenance 见 `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json` 与 `PROVENANCE.md`。
- 主真实源 `paf_241017_160822_B02.rf`（J0437-4715）：Parkes PAF/Boreas PSRFITS，project `P737`，4 个 SUBINT blocks，元数据来自 PSRFITS 头部与阶段一报告；项目内未保存独立 CSIRO sidecar provenance，故不编造 collection/dataObjectId。
- 星表坐标参考：ATNF Pulsar Catalogue 及文献来源（详见 `lightyear_moment/anchor.py` 内逐条 `coordinate_source` 与 `PROVENANCE.md`）。

完整来源、大小、SHA-256 与声明见 [`PROVENANCE.md`](PROVENANCE.md) 与 [`docs/data_sources.md`](docs/data_sources.md)。

---

## 测试与打包

```bash
python -m unittest discover -s tests -t . -v
python scripts/build_repo_manifest.py
```

测试套件保留阶段 1–3 的全部 62 项测试，并新增仓库结构、旧包名兼容导入/CLI、v1 域标签、受保护输出防覆盖、.gitattributes、provenance、manifest、星表扩展与 `catalog`、源目录/缓存/断点续传下载、TOML 配置/批处理/`--resume`、流式白化与流式生成、联网数据源解析（CSIRO / 南山 / CTPA / FAST 单脉冲）、自动任务 `run_job` 与中国来源测试；当前 **139 项**测试本地离线通过（联网解析测试使用本地模拟服务或临时夹具，不依赖外网）。独立 Web UI 项目另有 16 项测试。发布压缩包 `lightyear-moment-v1.0.0.tar.gz` 及 `.sha256` 位于仓库目录旁，不包含 `__pycache__`、`.git` 内部对象或临时文件；wheel/sdist/exe 构建产物输出到 gitignored 的 `dist/`。

---

## 许可证

- **代码与文档**：MIT License，版权归 **光年一瞬 / lightyear-moment contributors**（2026），详见 [`LICENSE`](LICENSE)。
- **原始观测数据**：不随 MIT 重新许可，归属与再分发边界见 [`DATA_LICENSE.md`](DATA_LICENSE.md) 与 [`NOTICE`](NOTICE)。