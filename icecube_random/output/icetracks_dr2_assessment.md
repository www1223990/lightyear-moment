# IceTracks-DR2 候选源评估（2026-12-26）

## 结论

IceTracks-DR2 是 IceCube 目前最新、样本量最大的公开 track 数据发布，可以作为“较新的真实观测数据源”候选；但它属于**重建/筛选后的事件级数据产品**，不是原始 DOM q/t 命中流。它与现有三个 ODF 源不在同一物理层，不能混称原始 DOM 数据，也不能把其事件目录当作物理熵绝对下界证明。

本次已尝试下载并核查；由于 Harvard Dataverse 在 2026-12-26 处于冬歇期停服，未能取得数据文件和字段清单，因此**尚未接入代码，也没有伪造适配器或本地数据**。

## 已核实的发布信息

- 发布页（已保存 HTML 快照）：`source_pages/icetracks_dr2_release_2026-12-26.html`
  - IceCube 官方 Data Releases 页面发布日期：2026-05-21
  - 页面指向 Harvard Dataverse 数据发布记录，并给出论文与联系邮箱 `analysis@icecube.wisc.edu`
- 论文：arXiv:2605.19040（v1 2026-05-18，v2 2026-11-17），ApJS 287, 55 (2026-11-23)，DOI `10.3847/1538-4365/aeb3e9`
- 覆盖时间：2008-04-06 至 2022-05-23，共 14 年
- 事件量：约 1,643,355 个 muon-track candidate 候选事件（各 season 合计）
- 探测器配置：IC40、IC59、IC79、IC86；IC79–IC86-2018 使用更新后的 Pass2 校准与处理
- 配套内容：binned instrument response functions / effective areas，用于稳态与瞬态点源搜索
- 数据存放：Harvard Dataverse，DOI `10.7910/DVN/MMIIZA`
- 论文摘要明确说明该发布应优先于此前 10 年版本（IceTracks-DR1）

## 下载尝试记录

| 时间（UTC+8） | 操作 | 结果 |
|---|---|---|
| 2026-12-26 | 访问 `https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:10.7910/DVN/MMIIZA` | 本地请求返回 HTTP 403；网页抓取返回 Harvard Dataverse 状态页 |
| 2026-12-26 | 查看 Harvard Dataverse 状态页 | 页面显示 “Service Temporarily Unavailable”，因 Harvard winter break 停服，预计 2027-01-04 当周逐步恢复（页面最后更新 2026-12-24 12:05） |
| 2026-12-26 | 访问 IceCube 发布页和 arXiv 论文 | 成功；发布信息与论文摘要已核实，快照保存在 `source_pages/` |

因此当前没有 IceTracks-DR2 的原始文件、文件列表或事件字段 schema，不能声称已完成数据下载、解析或统计评估。

## 候选接入边界（恢复后仍需复核）

- 建议来源类别：`processed_reconstructed_event_catalog`（处理后/重建事件目录），不要复用 `ICECUBE_ODF_QT` 的 ODF 原始帧口径。
- 预计包含事件级重建量（如方向、能量代理、角误差、时间、run/event 标识等）；**具体字段、格式、单位、缺失标记需等 Dataverse 恢复后以实际文件为准**，本文不预填。
- 选择效应明确：该样本是 track-like 候选事件，经过触发、质量筛选和 BDT 选择；数据分布受探测器响应和筛选影响，不能把“通过均匀性统计检验”当成物理熵证明。
- 与 ODF 关系：同属 IceCube 观测，但一个是 DOM hit 流，一个是重建事件目录；应独立状态、独立来源 ID、独立来源说明，不混合成同一段输入。
- 下载要求：文件必须计算 SHA-256 并记录 DOI、文件名、版本与下载时间；若后续用于生成器，必须通过独立适配器和独立熵评估，明确标注为处理后产品。
- 暂不建议为 IceTracks-DR2 接入在线刷新：它是静态数据发布，更新由 IceCube 按版本发布，不支持近实时。

## 恢复后的下一步

1. 重新查询 Dataverse API，取得 dataset metadata 与文件清单（文件名、大小、校验和、格式）。
2. 优先下载 README/数据字典和最小的一个事件文件，核实字段 schema、事件数、时间范围与缺失值。
3. 判断可用字节量、字段质量与选择偏差，形成正式评估报告。
4. 如果确认纳入，再新增独立来源 ID（例如 `ICECUBE_TRACKS_DR2`）与适配器、单元测试、来源边界说明；在此之前保持现有 3 个真实 ODF 源不变。