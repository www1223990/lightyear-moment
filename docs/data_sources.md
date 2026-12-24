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

纪念模式优先尝试 ATNF Pulsar Catalogue / `psrqpy`（若环境联网且已安装）；无外网或未安装时使用离线真实条目（共 10 条）。其中只有前两条随仓库附带真实观测文件、可作为熵源；其余 8 条为 **catalog-only** 天空排名参考条目，`source_paths` 为空、不会被用于生成数据：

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
| PSRFITS `.rf` / `.fits` | 是 | ✅ 两份真实 Parkes 文件解析与切片 |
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