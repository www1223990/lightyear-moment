# Honesty Boundaries & Threat Model / 诚实边界与威胁模型

**光年一瞬 / Lightyear Moment** 是一个**实验型物理熵随机数生成器**，不是经过剩余哈希引理（leftover hash lemma）形式化证明的生产级密码学原语，也不应未经独立评估直接用于高风险密钥生成。

## 1. 数据来源诚实边界

- **只用一手原始观测**：脉冲星熵源必须是真实原始观测文件（当前为两份 Parkes PSRFITS `.rf`），不得用计时残差、合成数据、普通随机文件冒充。
- **`.fil` 与 SigMF 仅测试夹具验证**：仓库没有真实 `.fil` 或 SigMF 脉冲星观测；对应解析器只经合成夹具测试，报告中必须继续如实标注。任何夹具传入流程时标记 `synthetic_parser_fixture_NOT_real_observation`。
- **不编造 provenance / 星表**：主源没有原始 CSIRO sidecar provenance，因此只记录 PSRFITS 头与阶段一报告可核实字段，并在元数据 sidecar 中将 CSIRO collection/dataObjectId 留空为 `null`；第二源 provenance 以既有 sidecar JSON 为准；离线星表条目来自真实文献/ATNF 坐标并逐条注明来源。不虚构 collection/dataObjectId/星表条目。

## 2. 密码学定位与限制

- **剩余哈希引理未形式化应用**：虽然使用 SHA-256/HKDF/HMAC 与私密盐做白化和域分离，但项目没有给出 leftover-hash-lemma 参数证明。已对真实 PSRFITS 折叠观测计数的差分残差进行 NIST SP 800-90B 非 IID 统计最小熵评估（v1/v2 报告），但该评估受净化/量化/符号化口径约束，是统计估计而非物理熵绝对下界，也不是对未折叠基带 IQ 或原始望远镜电压的评估。
- **量化口径与保熵边界**：默认 `legacy_int16_clip` 对超出 int16 范围的残差做饱和裁剪并保留历史兼容；在真实 J0437-4715 源上约 2.32% 残差被裁剪，低字节在 `0x00/0xFF` 出现堆积。`mod16_wrap` 与 `int32_diff_low8` 是可选无裁剪量化口径（裁剪数 0），只消除这一量化偏置，不增加物理熵；同一整数残差的两种 low8 流数学上相同，`mod16_wrap` 的完整 `u16le` 流也不是 16 位独立符号。
- **物理层攻击未纳入**：未考虑望远镜/接收机/后端链路篡改、电磁干扰、数据重放、文件替换、侧信道、供电/时钟故障、供应链攻击等。实际部署需增加可信采集、签名、远程证明与独立熵评估。
- **统计测试不是密码学证明**：十进制频数卡方、2-gram、分段稳定性、Gap、自相关、Ljung-Box、游程、KS 与 2×10 列联表检验通过，只能说明“在本套检验下未检出显著差异”。多重检验会增加族系假阳性率；Gap 检验最差 p 值等边缘结果在报告中如实保留，不做选择性隐瞒。
- **样本量限制**：100,000 位十进制小于 3-gram 所需的 500,000 位门槛；报告明确写明“样本量不足，仅保留 2-gram”，不得声称已做 3-gram。
- **`direct_extract` vs `csprng_expand`**：前者一个白化块消耗独立净化原始字节；后者用 HKDF/HMAC 扩展物理熵种子，输出不是一字节对一字节，报告中必须保留 `expand_mode="csprng_expand"` 与 `one_raw_byte_per_output_byte=false` 的诚实标注。
- **私密盐/内部种子不泄露**：盐只在每次运行的内存中生成和使用，不写入输出、报告、日志或终端；报告只记录盐长度、来源与 `salt_persisted=false`，也不输出原始观测载荷内容。流式生成与批处理的 TOML 批处理状态缓存同样不保存盐/种子；`acquire` 只下载/校验公开原始观测文件。
- **流式生成不改变诚实边界**：`--streaming` 只是按 `phase_bins` 行对齐分块读取并要求行对齐的净化块边界，仍使用相同的净化和 SHA-256 计数器白化公式，报告如实记录 `streaming.enabled` 与 `full_raw_payload_loaded_in_memory=false`；它不会把不支持的格式、融合模式或外推状态改标为受支持。
- **自动下载不是真实性外推**：`acquire` 只信任内置源目录中写明的期望大小与 SHA-256；CSIRO DAP 响应仅用于获取临时下载链接，不做超出可核实字段的来源推断。403/需登录时诚实失败并给出人工回退步骤。
- **在线优先解析的诚实规则**：主流程联网查询 CSIRO DAP，本地/缓存仅作辅助后备并明确标注 `source_status`；对动态查询到的任意星表脉冲星，CSIRO 搜索响应没有提供期望校验和，因此 SHA-256 只声明为“完整下载后本地计算”，绝不冒充 CSIRO 发布的校验和；collection、dataObjectId、projectId、obsDate 等字段逐项取自实际查询响应，不编造；预签名下载链接为短时效凭证类 URL，不写入任何文件或日志。宿主的 `run`/UI 任务输出保证 `salt_persisted=false` 与 `private_salt_present=false`。

## 3. 纪念模式（Anchor / Anniversary Mode）诚实边界

- **`observed_window`**：锚点时间落在所选真实 PSRFITS SUBINT/观测块覆盖窗口内。注意 PSRFITS SUBINT 为折叠/积分数据块（phase bins），不是亚块时间采样波形；`observed_window` 表示真实观测块覆盖锚点时间，不声称是锚点瞬间的实时连续时间序列。
- **默认严格拒绝**：锚点不在真实观测覆盖窗口内时，`allow_phase_extrapolation=false`（默认）必须明确报错并列出该星可用真实观测窗口，不生成输出文件，绝不假装是锚点时刻实时录到的原始波形。
- **`phase_extrapolated`**：仅在显式 `--allow-phase-extrapolation true` 时允许基于自转周期/相位做说明性外推；结果与报告强制标记 `anchor_mode="phase_extrapolated"`、`observed_waveform_at_anchor=false`，并写明**“非该时刻实时原始观测信号”**。数字仍来自真实历史观测块的白化流，锚点只通过示意的自转相位周期建立联系。
- **星表诚实性**：优先尝试在线 ATNF/`psrqpy`；离线星表共 10 条真实脉冲星（2 条带本地真实观测、8 条 ATNF v2.9.0 catalog-only 参考条目），坐标与周期逐条注明来源。仅带本地真实观测文件的条目可作为熵源；若更高高度的候选仅为 catalog-only，报告会在 `selected_pulsar.catalog_only_entries_skipped_above` 中披露并跳过。不编造星表数据，也不把没有观测文件的星表条目冒充观测源。

## 4. 完整性与溯源性

- 阶段 0–3 的 33 个历史受保护文件（`PROTECTED_ARTIFACTS`）路径与 SHA-256 保持不变；`protected_artifacts.all_unchanged` 必须为 `true`。
- v1.0.0 新生成默认使用带版本域标签 `lightyear-moment:v1:*`；历史封存输出使用旧 `pulsar-entropy:v2:*` 标签，其文件与哈希不回溯修改。
- 仓库根 `outputs/`、`reports/` 保留公开副本，`pulsar_entropy/` 保留原路径归档；校验通过才可发布。
- 原始观测文件与历史输出会随仓库公开，但其中**不包含**私有盐、内部种子或任何运行时私密材料。

## 5. 威胁模型摘要

| 威胁 | 是否覆盖 | 说明 |
|---|---|---|
| 观测文件被替换 | 部分 | SHA-256 与受保护清单可检测仓库内历史文件变化；不防供应链上游 |
| 物理链路/硬件攻击 | 否 | 未建模 |
| 多源融合被部分篡改 | 部分 | 溯源映射可定位源哈希/窗口，但无认证签名 |
| 侧信道（缓存/功耗/时序） | 否 | 未评估 |
| 统计非随机性（一阶/二阶/Gap） | 实验性检测 | 仅限测试套件覆盖范围，非证明 |
| 纪念模式时间误标 | 已强制 | 覆盖窗外默认报错；外推强制 `phase_extrapolated` |
| 私密盐/种子泄露到产物 | 已约束 | 盐仅内存、报告审计与测试断言不落盘 |

If you need a production cryptographic RNG, use a vetted OS CSPRNG or a formally analyzed entropy source with independent assessment; treat this project as an educational/experimental, provenance-rich physical-entropy toolkit.