# Data Sources / 数据源与格式支持

## 1. 真实原始观测（仓库内，离线可用）

| 路径 | 脉冲星 | 大小 | SHA-256 | 覆盖窗口（UTC） |
|---|---|---:|---|---|
| `data_raw/paf_241017_160822_B02.rf` | J0437-4715 | 9,529,920 B | `5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d` | `2024-10-17T16:08:22.010Z` — `2024-10-17T16:09:42.145Z` |
| `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf` | J1022+1001 | 7,156,800 B | `99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239` | `2024-10-13T23:33:05.005Z` — `2024-10-13T23:34:04.098Z` |

两份均为 Parkes 64 m PSRFITS 真实原始观测（project `P737`, backend `Boreas`, frontend `CRYOPAF`），并非计时残差或合成文件。

### 1.1 J0437-4715 主源

- 来源：阶段 0/1 引入的本地真实 PSRFITS `.rf`；头部元数据：`FITSTYPE=PSRFITS`, `HDRVER=6.7`, `TELESCOP=Parkes`, `PROJID=P737`, `BACKEND=Boreas`, `FRONTEND=CRYOPAF`, `SRC_NAME=J0437-4715`, `OBS_MODE=PSR`, `OBSFREQ=1413.6`, `OBSBW=230.4`, `OBSNCHAN=288`。
- 结构：4 个 SUBINT rows（覆盖 80.136 s），每 row 288 channels × 4 pols × 1024 phase bins，`>i2` 大端，DATA 列 2,359,296 bytes。
- 溯源边界：原仓库没有该文件的独立 CSIRO DAP sidecar JSON，因此不编造 `collection` / `dataObjectId`；可核实元数据来自 FITS 头与 `pulsar_entropy/reports/stage1_sources.json`。v1.0.0 新增的 `data_raw/paf_241017_160822_B02.rf.provenance.json` 是仓库元数据 sidecar，明确将 CSIRO 字段留空为 `null`，仅记录可核实头部字段与数据哈希。

### 1.2 J1022+1001 第二真实源

- CSIRO Data Access Portal provenance（由随附 sidecar 记录）：
  - collection `csiro:77994`，dataObjectId `2981037v001`
  - landing: `https://data.csiro.au/collection/csiro:77994`
  - query: `https://data.csiro.au/dap/ws/v2/domains/pulsarObservations/search?pulsarName=J1022%2B1001&p=1&r=25`
  - filepath `/raw/paf_241013_233305_B01.rf`；obsDate `2024-10-13T23:33:05`；obsType `raw`；obsMode `PSR`；projectId `P737`
- 结构：3 个 SUBINT blocks，288 channels × 4 pols × 1024 phase bins，`>i2` 大端。
- Sidecar：`pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json`（只读保留）。
- 该文件是**独立真实观测**（不同脉冲星），不是主源文件的分片。

## 2. 星表候选来源

纪念模式优先尝试 ATNF Pulsar Catalogue / `psrqpy`（若环境联网且已安装）；无外网或未安装时使用离线真实条目（共 137 条 = 2 条本地真实观测 + 8 条历史参考 + 127 条公开在线来源条目）。其中只有 `J0437-4715` 与 `J1022+1001` 随仓库附带真实观测文件、可作为离线熵源；其余 135 条为 **catalog-only** 天空排名/在线获取参考条目，`source_paths` 为空、不会被用于离线生成数据。扩展条目存放在 `lightyear_moment/data/pulsar_catalog_extra.json`，每条记录均带 `online_sources`、坐标来源与可核实的公开来源说明（ATNF v2.9.0 / 文献），不含编造数据；在线文件按需下载，不随仓库分发。

- J0437-4715：`RA 04:37:15.883`, `Dec -47:15:09.03`（ATNF / Verbiest et al. 2008, MNRAS 427, 664, arXiv:0808.1594）— 本地真实观测文件可用
- J1022+1001：`RA 10:22:57.9957`, `Dec +10:01:52.765`（Deller et al. 2016, arXiv:1604.02367v3 Table 2 / ATNF）— 本地真实观测文件可用
- J0835-4510（Vela，B0833-45）：`RA 08:35:20.61149`, `Dec -45:10:34.8751`, `P0=89.328385 ms`（ATNF Pulsar Catalogue v2.9.0 `psrcat.db`，访问日期 2026-12-24；`F0=11.1946499395 Hz` 换算）
- J0534+2200（Crab，B0531+21）：`RA 05:34:31.93357`, `Dec +22:00:52.1927`, `P0=33.392412 ms`（同上，`F0=29.9469230 Hz`）
- J1921+2153（B1919+21）：`RA 19:21:44.815`, `Dec +21:53:02.25`, `P0=1337.302160 ms`（同上，`F0=0.7477741603725 Hz`）
- J1713+0747：`RA 17:13:49.5331917`, `Dec +07:47:37.49258`, `P0=4.570137 ms`（同上，`F0=218.8118404171605 Hz`）
- J2145-0750：`RA 21:45:50.457730`, `Dec -07:50:18.52879`, `P0=16.052424 ms`（同上，`F0=62.29588783082522 Hz`）
- J0737-3039A：`RA 07:37:51.248419`, `Dec -30:39:40.71431`, `P0=22.699379 ms`（同上，`F0=44.054069392744 Hz`）
- J1909-3744：`RA 19:09:47.4335785`, `Dec -37:44:14.51579`, `P0=2.947108 ms`（同上，`F0=339.31568712988951 Hz`）
- J2124-3358：`RA 21:24:43.847830`, `Dec -33:58:44.9196`, `P0=4.931115 ms`（同上，`F0=202.7938936996200 Hz`）

也支持用户传入本地目录文件；报告中记录星表模式与坐标来源。不编造星表或来源。`python -m lightyear_moment catalog` 可查看每条目是否带本地真实观测文件。

## 3. 支持格式与验证状态

| 格式 | 支持 | 真实验证状态 |
|---|---|---|
| PSRFITS `.rf` / `.fits` / `.pazi` | 是 | ✅ 两份真实 Parkes 原始文件解析与切片；`.FTp` 折叠轮廓（XAO 南山）真实文件在线获取与 PSRFITS 头校验；FAST `J1922+3745` 单脉冲 `.pazi` 真实文件在线按需获取与生成 |
| CTPA DR1 `.npz`（`I/L/V/psi/psi_err`） | 是 | ✅ 真实 CTPA DR1 `.npz` 下载、适配器解析与生成（**处理后积分偏振轮廓，不是原始时间序列，无时间轴**） |
| SIGPROC `.fil` | 是 | ⚠️ 仅合成解析夹具（`tests/test_fil_sigmf.py`），**没有真实 .fil 观测** |
| SigMF `.sigmf-data` + `.sigmf-meta` | 是 | ⚠️ 仅合成解析夹具，**没有真实 SigMF 观测** |

`.fil` 与 SigMF 合成夹具始终标记为测试夹具，不能作为生产/发布中的真实脉冲星观测依据。多源融合与切片溯源记录每个源的 SHA-256、实际 UTC 窗口、块索引与融合字节区间；对 `hash_mix` 每个融合块列出全部贡献源。

## 4. 数据完整性保护

- 33 个阶段 0–3 历史受保护产物的路径与 SHA-256 记录在 `lightyear_moment/config.py::PROTECTED_ARTIFACTS`，由 `tests/test_protected.py`、`tests/test_repo.py` 与 `scripts/build_repo_manifest.py` 校验。
- 仓库根 `outputs/`、`reports/` 保存历史受保护文件的公开副本，`pulsar_entropy/` 内保留原路径归档；测试校验两者字节一致。
- 原始 `.rf` 文件刻意保留在仓库中（合计约 16.6 MB），以确保离线可跑。若未来需要轻量化版本，应从 CSIRO DAP 原始来源获取，而不能用合成数据替代。

## 5. 在线优先的自动获取、缓存与校验

- **主路径（在线）**：`lightyear-moment run` 与独立 Web UI 通过 `sources/online.py` 查询 CSIRO DAP。已登记的两份真实源（`J0437-4715` / `J1022+1001`）使用内置源目录中的精确文件名、大小和 SHA-256 校验；星表中的其他真实脉冲星（如 `J0835-4510`）按 `pulsarName` 查询 CSIRO DAP，在大小上限内选择可下载的原始 PSRFITS `.rf/.fits` 文件，下载到缓存后由本地计算 SHA-256，并如实标注“CSIRO 搜索响应未提供校验和，哈希为下载后本地计算”。CSIRO 搜索每页最多返回 25 条，解析器默认扫描前 5 页（最多 125 条记录）、跨页去重后按文件大小全局排序；若原始文件名包含 Windows 非法字符（例如 `:`），缓存使用确定性的安全文件名并记录 `local_filename`，provenance 与报告仍保留原始文件名。
- **辅助回退**：只有在线查询失败、下载失败或用户显式 `--offline` / 勾选离线模式时，才回退到已验证的仓库本地副本或缓存；结果与 provenance 用 `source_status` 明确区分 `downloaded_online`、`cache_hit_online_checked`、`local_repository_fallback`、`cache_fallback`。
- **预签名链接安全**：CSIRO 返回的 presigned URL 仅保存在内存中用于本次下载，不写入 provenance、报告、缓存 sidecar、UI 任务记录或日志。
- **`acquire` 辅助命令**：`python -m lightyear_moment acquire --list` 列出内置源目录（`SOURCE_CATALOG`），包含文件名、期望字节数、SHA-256 与 CSIRO DAP 查询参数；可用于手动校验或缓存管理。
- 下载顺序：先校验项目内既有路径，再查缓存（默认 `.cache/lightyear-moment/`，可用 `--cache-dir` 或 `LIGHTYEAR_CACHE_DIR` 指定）；缓存缺失或校验失败时通过 CSIRO DAP `pulsarObservations` 查询接口解析短时效 presigned URL 下载。下载使用 `.part` 文件 + HTTP Range 续传，有限重试，每次完成后强制校验字节数与 SHA-256；校验失败不会当成成功文件使用。
- 遇到 HTTP 401/403/404 时不做盲目重试，CLI 返回非零并给出明确回退说明（collection `csiro:77994`、对应 `dataObjectId`/文件名，手动下载后用 `scripts/verify_observations.py` 校验）。
- `--offline` 仅校验本地/缓存副本；`--install` 仅在哈希通过且目标不是受保护历史文件（除非显式允许）时安装到项目路径，绝不覆盖既有受保护文件。下载器不携带/不猜测任何账号凭据，也不做登录绕过。

## 6. 中国公开脉冲星来源（匿名 HTTPS）

`lightyear-moment run --source auto|csiro|nanshan|ctpa|fast` 选择优选的公开档案（默认 `auto` 按星表 `online_sources` 顺序尝试；`csiro` 为原始 PSRFITS 优先来源）。所有来源均只使用匿名公开入口，不申请科研内部权限，不绕过登录/授权。在线下载失败时仍按 `source_status` 明确标记 `cache_fallback`，并重新校验缓存文件大小与 SHA-256。

### 6.1 新疆天文台南山 25 m 公开 `.FTp`（`nanshan`）

- 公开入口：XAO 数据表单 `https://data.xao.ac.cn/pulsar/pulsar/q/form`、信息页 `https://data.xao.ac.cn/pulsar/pulsar/q/info`、匿名 TAP `https://data.xao.ac.cn/tap/sync`（表 `pulsar.pulsar`，字段含 `accref/object/accsize/date_obs/id`）。
- 星表覆盖：公开 TAP 当前按 `object` 去重并排除元数据异常的 `1115+5030`/单条 `J1935+1616` 后，有 **74 个有效公开对象、合计 31,161 个 `.FTp` 文件**；其中 2 个对象（`J0534+2200`、`J1921+2153`）已与原有核心星表重叠，故扩展 JSON 新增 72 条南山对象条目（含核心 `J0534+2200` 蟹状星云脉冲星的南山来源）。
- 校验与选择：只接受 `accref` 位于 `/public/` 且大小为 `>= 34,000` 字节的 `.FTp`；按 `date_obs ASC, accref ASC` 排序去重。每个文件下载后以 PSRFITS 适配器校验 `TELESCOP`/`SRC_NAME` 与请求对象一致、`NBIN=256`、`NPOL=1`、`NCHAN=1`。单文件约 40 kB，单次 `SUBINT` DATA payload 512 字节；为满足目标原始字节预算，下载多个真实历史观测文件（最多 900 个、4 线程并发），累计 payload 达到预算约 2 倍后停止，最终不少于所需约 1.25 倍，否则明确报错，不重复使用同一文件、不伪造数据。
- 缓存与溯源：缓存文件位于 `downloads/nanshan__<object>__<原文件名>.FTp`，sidecar 位于 `provenance/nanshan__<object>.nanshan-provenance.json`，记录每个文件的公开 URL、大小、SHA-256、MJD/UTC 窗口、块数与 payload 字节数。结果 `source_kind="nanshan"`、`has_time_axis=true`、`paths` 为全部聚合文件列表，`sha256` 是排序后逐文件 SHA-256 行的复合哈希（逐文件哈希见 `files[]`）。
- 模式限制：因为聚合了多个历史观测文件，`--mode anniversary` 拒绝伪装为单一时间锚定观测并提示改用 `--mode generate`；`generate` 模式按 `merge_mode="sequential"` 使用全部文件。

### 6.2 国家天文科学数据中心 CTPA DR1（FAST，`ctpa`）

- 页面与下载：`https://nadc.china-vo.org/res/r103117/?lang=zh_CN`（子数据集 `r103116`）；匿名压缩包下载入口 `https://nadc.china-vo.org/res/file_upload/download?id=51445`，文件 `CPTADR1_polarization_profile.tar.gz` 大小 11,917,959 字节，包含 56 颗毫秒脉冲星的 `.npz` 积分偏振轮廓。页面标注许可为 **CC BY 4.0**；NADC 页面未提供逐文件校验和，归档与成员 SHA-256 为下载后本地计算。
- 星表覆盖：扩展星表中新增 54 条 CTPA 条目（另外 2 条 `J1713+0747`、`J2145-0750` 已在原有核心星表），合计 56 颗；`J0636+5129` 在 ATNF 中别名 `J0636+5128`，已按 GBNCC 文献坐标核对并记录别名。
- 数据性质：每份 `.npz` 含 `I/L/V/psi/psi_err` 五个长度 2048 的 `float64` 数组，是**频率坍缩、时间积分的处理后偏振轮廓**，不是原始 PSRFITS 时间序列，头部没有 UTC/MJD 时间轴。适配器 `CTPAProfileSource` 将其作为 5 个 phase-bin block 暴露，`has_time_axis=false`、时间窗口标为 `unknown`，报告明确标注 `data_level="processed integrated polarization profile (NOT raw time series)"`。
- 容量与限制：五个数组按 phase bin 一阶差分后的 int16 残差理论上限为 `5 × (2048-1) × 2 = 20,470` 字节，MAD 裁剪后实际可用更少（真实 `J1946+3417` 实测约 6,622 字节）；因此需要约 10,000 位十进制输出（原始预算 24,576 字节）时会明确拒绝并建议减少输出位数或改用原始 PSRFITS 来源。`--mode anniversary` 亦因无时间轴而拒绝，只支持 `generate` 模式。
- 缓存与溯源：压缩包缓存于 `downloads/CPTADR1_polarization_profile.tar.gz`；只提取目标 `<profile>_CPTADR1_polprof.npz`（跳过 AppleDouble `._` 元数据条目），写入 `profiles/<安全文件名>.npz` 与 `provenance/ctpa__<profile>.ctpa-provenance.json`，并记录归档/成员 SHA-256、许可与数据级别。`--offline` 时仅当缓存文件大小与 SHA-256 都与 sidecar 一致才作为 `cache_fallback` 使用。

### 6.3 ScienceDB FAST 单脉冲 PSRFITS（`J1922+3745`，`fast`）

- 页面与数据：ScienceDB 数据集 *A Sensitive Single-pulse Study of the First Tentatively Identified Open-Cluster Pulsar J1922+3745*，dataset id `d2e2ae5b66574223b8e7d70cdc4b0bc8`，DOI `10.57760/sciencedb.o00138.00019`，页面标注许可 **CC BY 4.0**。数据集共 238 个 `.pazi` 单脉冲 PSRFITS 归档（232 个 `formal_snr6` + 6 个 `below_snr6`），每个约 16.9 MB，含一次旋转的完整 Stokes I/Q/U/V、1024 个频率通道和 2048 个相位 bin；整个数据集约 4.27 GB。
- 按需单文件获取：`sources/fast_public.py` **不会下载整个数据集或压缩包**。每次在线生成先请求公开文件树 API `https://www.scidb.cn/api/gin-sdb-filetree/getAllUrl?...`，只筛选 `/formal_snr6/archives/` 下的 `.pazi`，按文件名排序选择第一个，再通过 `Range: bytes=0-0` 小探测获取单文件大小后只下载该文件到缓存。`download.scidb.cn` 不支持 HEAD（会返回 404），下载使用 GET；每文件下载后本地计算 SHA-256（文件树 API 不提供逐文件校验和），并用 PSRFITS 适配器验证 `SRC_NAME=J1922+3745`、`TELESCOP=FAST`、1 个 SUBINT、4 个 Stokes、1024 通道、2048 相位 bin。
- 星表条目：新增 `J1922+3745`（别名 `J1922+37`），坐标与自转周期取自 Liu et al. 2026 的 FAST 相位相干计时解（arXiv:2603.16145，RA `19:22:00.31`、Dec `+37:45:42.18`、P=1918.089805539 ms），`online_sources=["fast","csiro"]`。`.pazi` 自带真实 UTC/MJD 时间轴，可用于普通生成，也可在锚点位于其约 1.9 s 观测窗口内时用于纪念模式。
- 缓存与溯源：缓存位于 `downloads/fast__<target>__<原文件名>.pazi`，sidecar 位于 `provenance/fast__<target>.fast-provenance.json`，记录 dataset id/DOI、fileId、archive path、所属 `formal_snr6` 分组、大小、SHA-256、选择策略与数据级别。`--offline` 时仅当缓存大小、SHA-256 与 PSRFITS 结构校验都通过才作为 `cache_fallback` 使用。

### 6.4 之前未接入的核心星表对象

`J2145-0750` 与 `J2124-3358` 原有星表条目现已接入在线解析（`J2145-0750` 优先 CSIRO、后备 CTPA；`J2124-3358` 通过 CSIRO DAP 动态查询原始 PSRFITS）；`J0534+2200` 优先使用南山公开 `.FTp` 多文件聚合（CSIRO 原始文件最小约 548 MB，超过默认 300 MB 上限时自动走已登记的南山来源）。这些对象仍标记为 `catalog_only`（不随仓库附带文件），但可在 `--source` 或 `auto` 下联网获取真实观测。扩展星表还包含 `J0636+5129`、`J0332+5434` 等 127 颗新增公开来源脉冲星，使离线星表达到 137 颗。