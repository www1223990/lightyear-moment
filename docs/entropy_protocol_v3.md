# 熵评估试验协议 v3（冻结版）

生成时间：2026-12-24（UTC）。本协议在查看第二真实源 J1022+1001 的 NIST 确认性结果之前冻结；评估实现与报告见 `lightyear_moment/entropy_rigor_v3.py`、`reports/entropy_assessment_v3.json`。

## 1. 目标与问题

本试验回答三个有限的问题：

1. 在无裁剪量化口径（`mod16_wrap low8`）下，两份真实 Parkes PSRFITS 折叠观测计数差分残差流的 NIST SP 800-90B 非 IID 最小熵估计是否稳定？
2. 分段（真实 SUBINT 观测块）之间的估计波动多大？
3. 简单健康测试原型、IID 检验、压缩率、周期性对照和跨源异质性检查能提供哪些证据，又**不能**证明什么？

本试验**不**回答“脉冲星物理熵的绝对下界”或“已通过 NIST 熵源认证”，因为评估对象是折叠观测计数，而不是未折叠基带 IQ/原始电压；且统计估计器不是形式化安全证明。

## 2. 数据与角色冻结

| 角色 | 源文件 | 目标 | 真源 SHA-256 | 说明 |
|---|---|---|---|---|
| `baseline_exploratory` | `data_raw/paf_241017_160822_B02.rf` | J0437-4715 | `5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d` | 主基准源（4 SUBINT） |
| `confirmatory_holdout` | `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf` | J1022+1001 | `99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239` | 独立目标/独立观测；确认性留出源（3 SUBINT） |

两份文件都是 Parkes 折叠 PSRFITS 观测计数（`SUBINT × pol × channel × phase_bin`），不是未折叠基带 IQ 或原始望远镜电压。

## 3. 净化与量化口径（固定）

顺序固定为：

1. 每个 `(SUBINT, pol, channel)` 行沿 `phase_bin` 去均值；
2. 沿 `phase_bin` 一阶差分；
3. 每行 median/MAD 尖峰剔除，`k=4.0`、`sigma_factor=1.4826`；
4. 量化：
   - **主口径** `mod16_wrap low8`：残差取整后模 \(2^{16}\)，取低 8 位（等价于精确整数残差 `mod 256`，1 字节/残差）；
   - **完整流** `mod16_wrap u16le`：完整小端 uint16（2 字节/残差；不视为 16 位独立符号）；
   - **历史对照** `legacy_int16_clip`：圆整后饱和裁剪到 signed int16，再取低字节。

不调参、不按结果剔除子积分块或数据源；缺失估计器或工具失败必须如实报错，不跳过。

## 4. NIST 评估计划

官方工具：`usnistgov/SP800-90B_EntropyAssessment`，commit `87c104d0ed4cbc96103e7b8b38d6f2c7e0a6b289`，`toolVersion=1.1.8`；本地编译 `cpp/ea_non_iid`、`cpp/ea_iid`、`cpp/ea_restart`。命令固定为 `-i -vv -o <json> <file> 8`。

| 运行类别 | 范围 | 目的 |
|---|---|---|
| `low8_full` | 两源完整流 | 主估计 |
| `low8_block_i` | 两源各自每个 SUBINT 块（均 >1,000,000 保留符号） | 真实分段敏感性 |
| `legacy_low8_full` | 两源完整流 | 历史量化对照 |
| `u16le_full` | 两源完整流 | 完整 16 位字节流对照 |
| `profile_periodic_control` | 两源各一条合成周期轮廓流 | 负对照（非物理熵） |
| `ea_iid` | 两源主低 8 位完整流 | IID 检验（辅助证据） |
| `ea_restart` | 两源主低 8 位流前 1,000,000 字节的 1000×1000 行代理 | 仅工具链/流程代理；**不是真实重启数据** |

## 5. 预注册指标与判定规则

- 主指标：全局最小熵（bits/byte）、最紧估计器、缺失估计器列表；
- 分段指标：每个真实 SUBINT 块的全局最小值及 min / max / median / range；不做置信区间声称；
- 健康测试原型：Repetition Count Test（\(\alpha=2^{-20}\)）与简化非重叠窗 Adaptive Proportion Test（区分单次和 Bonferroni 256 阈值）；
- 压缩率交叉验证：zlib level 9、lzma preset 9；
- 跨源检查：字节直方图卡方/全变差、±8 lag 互相关（仅作异质性证据，不证明物理独立）；
- 对抗控制：重放 1024 字节块、常量流、周期轮廓、窄带正弦、打乱直方图对照，仅检验原型检测器响应；
- 所有缺失/失败按失败报告，不挑选“好看”的结果。

## 6. 解释与停止边界

- 每个 SUBINT 块是真实独立观测段，不是 bootstrap 重采样；min/max 是经验敏感性，不是统计置信区间。
- `profile_periodic_control` 与对抗攻击流为合成对照，不纳入物理熵结论。
- 跨源 J0437/J1022 的观测日期不同、无共同时钟对齐；低相关性只是异质性证据，不能排除共享后端/RFI 效应。
- 本协议不声称 leftover-hash-lemma 证明；SHA-256/HKDF 白化的形式化限制见 `docs/extractor_security_argument.md`。
- 原始基带 IQ/电压数据不在本仓库，获取需外部台站申请；见 `docs/noise_source_model_v3.md` 与 v3 报告中 `baseband_availability`。