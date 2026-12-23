# PROVENANCE — 原始观测数据来源与完整性

本文件记录仓库内**两份真实脉冲星一手原始观测文件**的来源、格式、大小与 SHA-256，并声明哪些适配器只经过测试夹具验证。**严禁把测试夹具、计时残差、合成数据或普通随机文件冒充真实原始观测。**

## 1. 真实原始观测清单

| 角色 | 本地路径 | 目标脉冲星 | 大小（bytes） | SHA-256 |
|---|---|---|---:|---|
| 主源（Primary） | `data_raw/paf_241017_160822_B02.rf` | J0437-4715 | 9,529,920 | `5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d` |
| 第二真实源（Extra） | `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf` | J1022+1001 | 7,156,800 | `99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239` |

两份文件合计 16,686,720 bytes（约 16.6 MB），刻意保留在仓库中以保证离线可运行测试与演示。

历史受保护元数据/报告（只读，SHA-256 不变）：

- `pulsar_entropy/reports/stage1_sources.json` = `b6a06fa82d929c3964716d55830079e3e7913c7bd6633c82d07e291566adb25b`
- `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json` = `2417f20827c509e66123cc9473c2b58233f3e43f0ad6d4e41f7507b0cdcd6ac2`
- `data_raw/paf_241017_160822_B02.rf.provenance.json`：v1.0.0 新增的**元数据型 sidecar**（仅记录 PSRFITS 头/阶段一报告可核实字段；明确标注原仓库无原始 CSIRO DAP sidecar，`collection`/`dataObjectId` 为 `null`，不编造）
- 数据再分发与归属边界见 `DATA_LICENSE.md` 与 `NOTICE`；`scripts/verify_observations.py` 可按大小与 SHA-256 核验两份真实观测。

## 2. 主源 `paf_241017_160822_B02.rf`（J0437-4715）

- 格式：PSRFITS（FITS binary table + SUBINT extension），HDRVER `6.7`，由本地真实文件头部解析得到。
- 望远镜/项目/后端：Parkes / `P737` / Boreas（frontend CRYOPAF）。
- 观测模式：`PSR`；目标：`J0437-4715`。
- 覆盖时间（UTC）：`2024-10-17T16:08:22.010Z` — `2024-10-17T16:09:42.145Z`（约 80.136 s）。
- 结构：4 个 SUBINT rows/blocks；288 channels × 4 pols × 1024 phase bins；大端 `>i2`；每块 payload 2,359,296 bytes。
- 星表/头部坐标：`RA 04:37:00.000`, `Dec -47:15:00.000`（PSRFITS 头部）；纪念模式离线坐标使用 ATNF/文献 J2000 坐标并在 `lightyear_moment/anchor.py` 注明来源。
- CSIRO 溯源说明：该文件在阶段 0/1 作为本地真实 PSRFITS 观测引入；原仓库**没有**对应的独立 CSIRO DAP sidecar provenance JSON。v1.0.0 在 `data_raw/paf_241017_160822_B02.rf.provenance.json` 增加的仅是**仓库元数据 sidecar**，字段来自 PSRFITS 头与阶段一报告，并显式将 CSIRO `collection` / `dataObjectId` 留空为 `null`；**不编造**任何 CSIRO 集合号、对象号或下载 URL。若后续从 CSIRO DAP 重新下载，可在不改动历史文件的前提下增补原始 sidecar。

## 3. 第二真实源 `paf_241013_233305_B01.rf`（J1022+1001）

- 格式：PSRFITS（Parkes PAF/Boreas 原始观测）。
- 覆盖时间（UTC）：`2024-10-13T23:33:05.005Z` — `2024-10-13T23:34:04.098Z`（约 59.093 s）。
- 结构：3 个 SUBINT blocks；288 channels × 4 pols × 1024 phase bins；大端 `>i2`。
- CSIRO Data Access Portal provenance（来自既有 sidecar JSON）：
  - archive: CSIRO Data Access Portal (`https://data.csiro.au/`)
  - collection: `csiro:77994`
  - landing URL: `https://data.csiro.au/collection/csiro:77994`
  - dataObjectId: `2981037v001`
  - filepath: `/raw/paf_241013_233305_B01.rf`
  - projectId: `P737`；backend: `Boreas`；frontend: `CRYOPAF`
  - obsMode: `PSR`；source: `J1022+1001`；obsDate: `2024-10-13T23:33:05`
  - query URL: `https://data.csiro.au/dap/ws/v2/domains/pulsarObservations/search?pulsarName=J1022%2B1001&p=1&r=25`
- 既有 sidecar：`pulsar_entropy/data/downloads/paf_241013_233305_B01.rf.provenance.json`（完整字段以此文件为准）。

## 4. 星表与坐标来源

纪念模式优先尝试在线 ATNF Pulsar Catalogue / `psrqpy`；离线环境使用项目内**已知真实脉冲星**条目（`lightyear_moment/anchor.py::BUILTIN_PULSARS`，共 10 条）：

- **J0437-4715**：J2000 `RA 04:37:15.883`, `Dec -47:15:09.03`；来源标注 ATNF Pulsar Catalogue / Verbiest et al. 2008 (MNRAS 427, 664) / arXiv:0808.1594；带本地真实 PSRFITS 观测文件，可作为熵源。
- **J1022+1001**：J2000 `RA 10:22:57.9957`, `Dec +10:01:52.765`；来源标注 Deller et al. 2016 (arXiv:1604.02367v3, Table 2) / ATNF Pulsar Catalogue；带本地真实 PSRFITS 观测文件，可作为熵源。
- **8 条 catalog-only 参考条目**（无本地原始观测文件，不参与熵源生成）：J0835-4510（Vela）、J0534+2200（Crab）、J1921+2153、J1713+0747、J2145-0750、J0737-3039A、J1909-3744、J2124-3358。坐标与周期取自 ATNF Pulsar Catalogue v2.9.0 `psrcat.db`（下载于 2026-12-24；`P0(ms)=1000/F0(Hz)`），逐条 `coordinate_source` 记录在 `lightyear_moment/anchor.py`。可通过 `python -m lightyear_moment catalog` 查看本地观测可用性标注。

不编造任何星表条目、坐标或 CSIRO 溯源字段；用户传入本地目录文件时以用户文件为准并在报告中记录来源。

## 5. 测试夹具与格式支持声明

- `.fil`（SIGPROC）与 SigMF（`.sigmf-data` + `.sigmf-meta`）：**仅通过合成解析夹具进行代码路径测试**，未使用真实 `.fil` / SigMF 脉冲星观测文件；任何夹具在流水线中会标注 `synthetic_parser_fixture_NOT_real_observation`。
- 计时残差、合成数据、普通随机文件**绝不**作为脉冲星原始观测熵源。
- 所有历史受保护输出的原始 SHA-256 由 `lightyear_moment/config.py::PROTECTED_ARTIFACTS` 与 `reports/repo_manifest.json` 校验。