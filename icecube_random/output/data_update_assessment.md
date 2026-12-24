# IceCube 数据更新能力评估（截至 2026-12-24 检索）

所有判断仅基于本次实际访问的官方页面快照（保存在 `output/source_pages/`，含
`fetch_metadata.json`）以及实际下载的 ODF 样本。未把实时中微子警报当作原始 DOM 数据。

## 结论速览

| 问题 | 结论 |
|---|---|
| 1. IceCube 是否持续采集 DOM 信号？ | **是**。探测器由 5,160 个深冰 DOM（86 条 string）及 IceTop 组成，持续触发并记录 DOM 命中；官方 PublicData 页面把 Season III 标为 `May 2, 2013 - ongoing`（该页面最后更新 2024-10-17）。 |
| 2. 公众能否获取实时 DOM 原始数据？ | **本次检索的官方公开入口中未发现实时原始 DOM 光电子数据流**。PublicData 提供的是少量样本 ODF 下载，页面明确称当前只是 “a very small fraction of the data”，完整数据集说明仍写着未来替换。 |
| 3. 是否存在公开实时数据接口？ | **有公开的实时中微子警报接口**：GCN Kafka topic `gcn.notices.icecube.gold_bronze_track_alerts`；但它不是 DOM 原始数据接口。PublicData 是静态文件，不是实时流。 |
| 4. 实时 GCN / Kafka 警报是否包含底层光电子信号？ | **不包含**。GCN IceCube Gold/Bronze schema 字段是警报元数据与重建结果（event_name、run/event id、alert_datetime、ra、dec、ra_dec_error、p_astro、FAR、多阶天图等），没有逐 DOM 的 q/t 命中流。 |
| 5. 历史公开数据与实时数据区别？ | 本实验用的历史 ODF 是**校准、触发、筛选后的 DOM hit 事件流**（q、t、x、y、z）；GCN 实时警报是**触发后重建的中微子候选事件元数据**，延迟约 0.5–1 分钟；`science/data-releases` 页面上的 IceTracks-DR2 等是**已完成重建/筛选的研究级中微子事件数据**，不是原始 DOM 波形或光电子流。 |
| 6. 公众无法获取实时原始数据时有无官方申请途径？ | **未发现面向公众的原始 DOM 数据申请表单/接口**。PublicData 页面仅写明完整数据集获取说明“将来替换”；GCN 页面给出的 `roc@icecube.wisc.edu` 是实时警报联系人，不等同于原始 DOM 数据申请通道。若需完整原始数据，现实做法是关注 PublicData 更新并通过 IceCube Collaboration 正式合作/数据管理渠道询问；本报告不编造未公开的申请流程。 |

## 逐项证据

### 1) 持续采集与探测器规模

官方探测器页面（`https://icecube.wisc.edu/science/icecube/`，快照
`output/source_pages/icecube_detector.txt`）说明：深冰部分有 5,160 个 DOM，
分布在 86 条 string 上，埋深 1,450–2,450 m；另有 IceTop 表面阵列。
PublicData 页面写有 `Season III May 2, 2013 - ongoing`。GCN 页面说明 IceCube
自 2016 年起运行实时警报系统，且 “End of Operations: No specific requirement”，
说明探测器仍在长期运行。

### 2) 公开可下载数据的范围

PublicData 页面（`https://icecube.umd.edu/PublicData/`，快照
`output/source_pages/publicdata.txt`）原文：

> “Accessing the Data - Here is a link to a very small fraction of the data and a
> geometry file. In the future this will be replaced with instructions on how to
> get the full dataset.”

页面仅直接链接了 `test-data.tgz`、`odf_tools.tgz`、
`LargeNChSample_122252.odf.gz`、`neutrinos_run_121585.odf.gz`。这些是本次实际
下载并解析的文件（2010/2013 年真实运行数据），不是实时数据流。

### 3) 公开实时接口：GCN Kafka

GCN IceCube 页面（`https://gcn.nasa.gov/missions/icecube`，快照
`output/source_pages/gcn_icecube.txt`）描述 Gold/Bronze track alert schema，
实时通知通过 GCN Kafka 分发；GCN Circular 43419（2026-01-15）也宣布
`topic = gcn.notices.icecube.gold_bronze_track_alerts` 用于 Gold/Bronze
high-energy track alerts。GCN 新闻页面说明 Gold/Bronze 警报平均每年约
10/16 次，检测到事件后延迟约 0.5–1 分钟。

### 4) 实时警报字段不包含 DOM 光电子流

GCN schema 列出的关键字段包括：

- `event_name`、`id`（RUNID_EVENTID，仅事件标识）
- `alert_datetime`、`alert_type`、`alert_tense`、`alert_topology`
- `ra`、`dec`、`ra_dec_error`
- `p_astro`（原 signalness）、`far`
- 修订重建的多阶天图（MOC/HEALPix）

上述字段用于天体物理后续观测，**不包含**每个 DOM 的 q、t 命中记录，因此
不能拿来做本实验所需的逐 hit 物理熵输入。

### 5) 历史公开 vs 实时/数据发布

| 数据类别 | 内容 | 是否有逐 DOM q/t | 更新方式 |
|---|---|---|---|
| ODF 样本（本实验使用） | 校准、触发、筛选后的 DOM hit 事件流（run/year/startTime/trigger + hits 的 q,t,x,y,z） | **有** | 静态文件；PublicData 页面最后更新 2024-10-17；当前仍为小样本 |
| PublicData ODF 工具 | 读取 ODF 的官方 Python 工具 | 否（解析器） | 静态压缩包 |
| GCN Gold/Bronze 实时警报 | 高能 track 候选事件的方向、误差、p_astro、FAR、天图 | **无** | Kafka/邮件通知，约 0.5–1 分钟延迟 |
| IceCube Data Releases（如 IceTracks-DR2） | 经分析/重建的中微子事件样本与点源数据 | **无**（不是原始 DOM hit 流） | 按研究分析完成并发表后发布，静态数据发布 |

### 6) 官方申请/获取完整原始数据的现实途径

- PublicData 页面当前**没有**公开完整数据集申请表格或 API；其原文写明将来会
  用获取完整数据集的说明替换当前小样本链接。
- GCN 页面公开的 `roc@icecube.wisc.edu` 是实时警报联系邮箱；未说明其负责
  原始 DOM 数据申请，不能把它当作原始数据申请接口。
- Data Releases 页面介绍了数据使用政策和按分析发布的数据集，但同样没有
  面向公众的实时原始 DOM 数据流。
- 因此，对“持续数据来源”的诚实评估是：**IceCube 物理上持续采集 DOM 信号，
  但截至本次检索，公众可直接、实时获取的只有警报级重建信息；原始 DOM
  q/t 数据目前只能通过公开静态样本获取，持续批量获取需等待/联系官方合作渠道，
  本实验不做无依据的承诺。**

## 对本项目随机数生成器的含义

- 当前可稳定复现的实验输入是**有限的历史真实 ODF 样本**（本实验实际使用
  `LargeNChSample_122252.odf.gz` 前缀中的真实 hit）。
- 重新读取同一文件不会产生新的物理熵；固定盐下的输出可复现，但属于同一份
  历史观测。
- 若未来得到更多官方 ODF 发布，可直接复用 `icecube_random/code/odf_parser.py`
  和 `icecube_generator.py`，无需改变现有 SHA-256 白化与拒绝采样映射逻辑。