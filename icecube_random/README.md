# IceCube DOM 物理信号随机数生成实验

本目录是独立实验项目：下载并解析 IceCube 官方公开的 ODF 真实数据，将其中的
DOM 光电子探测信号（光电子电荷 `q` 与到达时间 `t`）接入现有脉冲星随机数生成器
的 SHA-256 白化与拒绝采样流程，生成 1–6 骰子数字。

所有结果均来自真实下载文件和实际代码运行；**没有模拟数据、没有合成随机数、
没有人工降噪或按统计结果挑选数据**。

## 目录结构

```text
icecube_random/
├─ raw/                         # 官方下载的原始数据、工具包、解压后的 test-data 与 SHA256SUMS
├─ tools/odf_tools/             # 官方 odf_tools（未改动）+ Python 3 移植说明
├─ code/
│  ├─ odf_parser.py             # ODF 官方格式的 Python 3 解析器
│  ├─ analyze_odf.py            # 全量解析三份观测样本，生成统计 JSON/CSV
│  ├─ icecube_generator.py      # q,t → 字节流 → 现有 SHA-256 白化 → 1..6 拒绝采样
│  └─ run_checks.py             # 基础检查、逐 DOM 检查与图表
├─ output/
│  ├─ parsed_summary.json       # 数据解析总览（事件/Hit/DOM/时间跨度/q,t 统计/异常值）
│  ├─ dataset_stats.csv
│  ├─ q_t_samples.csv           # 每个 Hit 的 q,t 样例
│  ├─ per_dom_stats.csv         # 各 DOM 的 q/t 统计
│  ├─ icecube_dice_1000.txt     # 1000 个 1..6 数字
│  ├─ icecube_dice_10000.txt    # 10000 个 1..6 数字
│  ├─ generation_report.json    # 生成参数、实际输入字节/Hit 数、输出哈希
│  ├─ basic_checks.json
│  ├─ face_counts.csv / autocorr.csv / dom_dice_stats.csv
│  ├─ data_update_assessment.md # 数据更新能力评估
│  └─ source_pages/             # 官方页面快照与抓取时间
├─ figures/                     # 实验图表
├─ report/实验报告.md            # 完整中文实验报告
└─ requirements.txt
```

## 复现命令

要求原脉冲星项目 `pulsar_entropy` 位于本目录的上一级（即与 `icecube_random/`
同级），因为本实验直接复用原有 `pulsar_entropy.core.whiten` /
`pulsar_entropy.core.map_digits` 与生成预算函数。

```bash
python3 -m pip install -r requirements.txt
python3 code/analyze_odf.py
python3 code/icecube_generator.py
python3 code/run_checks.py
```

## 数据真实性说明

- 实际下载并解析的观测文件：3 个（IC59 test-data、LargeNChSample_122252、
  neutrinos_run_121585），合计 **9,748 个事件、2,271,686 个 DOM Hit**。
- ODF 是**校准、触发、筛选后的 DOM 光电子命中记录**，不是未经处理的 PMT 原始
  模拟电压波形，也不是已完成物理重建的中微子星表。
- 生成主输出实际使用 `LargeNChSample_122252.odf.gz` 的真实前缀：
  - 1000 个数字：6,144 原始字节，383 个 Hit（382 个完整 + 1 个跨截断）
  - 10000 个数字：24,448 原始字节，1,523 个 Hit（1,522 个完整 + 1 个跨截断）
- 重新读取同一文件不会产生新的物理熵；本实验使用公开固定可复现盐，使相同输入
  产生相同输出，以便审计。

更详细的数据来源、格式确认、算法接入、检查结果与更新能力评估见
`report/实验报告.md`。