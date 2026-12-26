# 内置脉冲星星表在线可达性检查（只读）

- 生成时间（UTC）：2026-12-26T12:36:10Z
- 星表条目总数：**137**
- 实际可访问：**137**
- 非可访问：**0**
- 状态计数：实际可访问（本地文件） 2，实际可访问（首选源） 135
- 可用来源计数：csiro 7，ctpa 54，fast 1，local 2，nanshan 73

## 探测口径

- 只读元数据/文件清单查询 + 极小 HTTP Range 探针；不把观测文件下载到项目目录。
- CTPA DR1 的 11.9 MB 归档下载到临时目录一次，用于核对每个目标 `.npz` 成员后可读；结束后删除临时目录。
- CSIRO 以默认 300 MB 上限查找最小 raw PSRFITS 候选并对其 presigned 链接做 Range 探针；不把 presigned 链接写入报告。
- 仅当首选源不可用时才检查后备源；`online_sources` 中的后备源未被逐一加压测试。

## 非可访问条目

无。

## 全部逐颗清单

| 脉冲星 | 首选源 | 可用来源 | 状态 | 说明 |
|---|---|---|---|---|
| J0437-4715 | local | local | 实际可访问（本地文件） | 本地真实观测文件存在：paf_241017_160822_B02.rf(9.5 MB) |
| J1022+1001 | local | local | 实际可访问（本地文件） | 本地真实观测文件存在：paf_241013_233305_B01.rf(7.2 MB) |
| J0835-4510 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 52 个（扫描 5 页），最小探针 paf_241117_234652_B00.rf 约 11.9 MB，HTTP 206 |
| J0534+2200 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_203746.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1921+2153 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 16 个（扫描 2 页），最小探针 s100205_014407.rf 约 2.2 MB，HTTP 206 |
| J1713+0747 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 9 个（扫描 5 页），最小探针 n2003-02-07-21:06:48.rf 约 1.1 MB，HTTP 206 |
| J2145-0750 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 11 个（扫描 5 页），最小探针 b140414_223810.rf 约 130.7 MB，HTTP 206 |
| J0737-3039A | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 2 个（扫描 5 页），最小探针 p190327_060056.rf 约 71.7 MB，HTTP 206 |
| J1909-3744 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 24 个（扫描 5 页），最小探针 paf_240925_075246_B04.rf 约 23.8 MB，HTTP 206 |
| J2124-3358 | csiro | csiro | 实际可访问（首选源） | CSIRO DAP 可访问：候选 9 个（扫描 5 页），最小探针 uwl_210802_143054.rf 约 109.7 MB，HTTP 206 |
| J0023+0923 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0023+0923_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0030+0451 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0030+0451_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0034-0534 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0034-0534_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0034-0721 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 299 个，探针 u000104_160925.FTp HTTP 206（列表 payload 约 153.1 kB） |
| J0139+5814 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_165321.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0141+6009 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_183021.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0154+1833 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0154+1833_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0332+5434 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_110441.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0340+4130 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0340+4130_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0358+5413 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_171110.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0406+3039 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0406+3039_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0452-1759 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_173223.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0454+5543 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_191834.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0509+0856 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0509+0856_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0528+2200 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_201847.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0543+2329 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_205550.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0605+3757 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0605+3757_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0612+3721 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_211433.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0613-0200 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0613-0200_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0621+1002 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0621+1002_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0630-2834 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_175008.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0636+5129 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0636+5129_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0645+5158 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0645+5158_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0732+2314 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0732+2314_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0738-4042 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_180725.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0742-2822 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_185526.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0751+1807 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0751+1807_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0814+7429 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_215504.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0820-1350 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_221749.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0824+0028 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J0824+0028_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J0826+2637 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_074335.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0837-4135 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 286 个，探针 u000104_194045.FTp HTTP 206（列表 payload 约 146.4 kB） |
| J0846-3533 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_195827.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0922+0638 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_231346.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J0953+0755 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_234839.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1012+5307 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1012+5307_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1024-0719 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1024-0719_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1136+1551 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_002523.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1239+2453 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_004414.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1327+3423 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1327+3423_CPTADR1_polprof.npz (164.9 kB)；处理后积分偏振轮廓、无时间轴 |
| J1453+1902 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1453+1902_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1509+5531 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_010832.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1630+3734 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1630+3734_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1640+2224 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1640+2224_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1643-1224 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1643-1224_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1645-0317 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_025530.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1703-3241 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_031348.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1705-1906 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 299 个，探针 u000105_033117.FTp HTTP 206（列表 payload 约 153.1 kB） |
| J1707-4053 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 290 个，探针 u000105_034910.FTp HTTP 206（列表 payload 约 148.5 kB） |
| J1709-1640 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_062829.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1710+4923 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1710+4923_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1721-3532 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 291 个，探针 u000105_065352.FTp HTTP 206（列表 payload 约 149.0 kB） |
| J1722-3207 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 291 个，探针 u000105_071243.FTp HTTP 206（列表 payload 约 149.0 kB） |
| J1738+0333 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1738+0333_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1740-3015 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_074756.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1741+1351 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1741+1351_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1741-3927 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 284 个，探针 u000106_034633.FTp HTTP 206（列表 payload 约 145.4 kB） |
| J1744-1134 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1744-1134_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1745+1017 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1745+1017_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1745-3040 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 287 个，探针 u000106_040353.FTp HTTP 206（列表 payload 约 146.9 kB） |
| J1752-2806 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 288 个，探针 u000106_042109.FTp HTTP 206（列表 payload 约 147.5 kB） |
| J1757-2421 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 287 个，探针 u000106_043840.FTp HTTP 206（列表 payload 约 146.9 kB） |
| J1803-2137 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 292 个，探针 u000106_051454.FTp HTTP 206（列表 payload 约 149.5 kB） |
| J1807-0847 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 285 个，探针 u000106_053225.FTp HTTP 206（列表 payload 约 145.9 kB） |
| J1818-1422 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 284 个，探针 u000106_064906.FTp HTTP 206（列表 payload 约 145.4 kB） |
| J1820-0427 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 284 个，探针 u000106_070612.FTp HTTP 206（列表 payload 约 145.4 kB） |
| J1824-1945 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 286 个，探针 u000106_072513.FTp HTTP 206（列表 payload 约 146.4 kB） |
| J1825-0935 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 293 个，探针 u000106_074228.FTp HTTP 206（列表 payload 约 150.0 kB） |
| J1829-1751 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 289 个，探针 u000107_071552.FTp HTTP 206（列表 payload 约 148.0 kB） |
| J1832-0827 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 286 个，探针 u000107_073332.FTp HTTP 206（列表 payload 约 146.4 kB） |
| J1832-0836 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1832-0836_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1833-0827 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000107_075127.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1835-1106 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000107_082634.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1836-1008 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 289 个，探针 u000107_090509.FTp HTTP 206（列表 payload 约 148.0 kB） |
| J1840+5640 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000105_012734.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1843-1113 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1843-1113_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1847-0402 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 287 个，探针 u000107_092255.FTp HTTP 206（列表 payload 约 146.9 kB） |
| J1848-0123 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 288 个，探针 u000107_094055.FTp HTTP 206（列表 payload 约 147.5 kB） |
| J1853+1303 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1853+1303_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1857+0943 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1857+0943_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1900-2600 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000130_063540.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1903+0327 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1903+0327_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1910+1256 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1910+1256_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1911+1347 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1911+1347_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1911-1114 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1911-1114_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1913-0440 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 287 个，探针 u000107_103117.FTp HTTP 206（列表 payload 约 146.9 kB） |
| J1917+1353 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 285 个，探针 u000106_124931.FTp HTTP 206（列表 payload 约 145.9 kB） |
| J1918-0642 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1918-0642_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1922+3745 | fast | fast | 实际可访问（首选源） | ScienceDB FAST 单文件探针成功：00007_20250811_SP_0001_sub007.pazi 16.9 MB；formal_snr6 232 个，总 .pazi 238 个 |
| J1923+2515 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1923+2515_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1932+1059 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000107_113812.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1935+1616 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 299 个，探针 u000107_115521.FTp HTTP 206（列表 payload 约 153.1 kB） |
| J1944+0907 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1944+0907_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1946+1805 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000106_132519.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J1946+3417 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1946+3417_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1948+3540 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 281 个，探针 u000106_134332.FTp HTTP 206（列表 payload 约 143.9 kB） |
| J1955+2908 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J1955+2908_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J1955+5059 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000106_140145.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2002+4050 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 296 个，探针 u000106_141928.FTp HTTP 206（列表 payload 约 151.6 kB） |
| J2010-1323 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2010-1323_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2013+3845 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000106_143638.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2017+0603 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2017+0603_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2018+2839 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000106_145450.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2019+2425 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2019+2425_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2022+2534 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2022+2534_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2022+2854 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_113045.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2022+5154 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 282 个，探针 u000104_132256.FTp HTTP 206（列表 payload 约 144.4 kB） |
| J2033+1734 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2033+1734_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2043+1711 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2043+1711_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2048-1616 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 283 个，探针 u000104_114812.FTp HTTP 206（列表 payload 约 144.9 kB） |
| J2108+4441 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_133455.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2113+4644 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_140025.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2150-0326 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2150-0326_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2157+4017 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_141755.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2214+3000 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2214+3000_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2219+4754 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 297 个，探针 u000106_151003.FTp HTTP 206（列表 payload 约 152.1 kB） |
| J2229+2643 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2229+2643_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2234+0611 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2234+0611_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2234+0944 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2234+0944_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2257+5909 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_144450.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2302+4442 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2302+4442_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2313+4253 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 283 个，探针 u000104_150233.FTp HTTP 206（列表 payload 约 144.9 kB） |
| J2317+1439 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2317+1439_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2321+6024 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_151548.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2322+2057 | ctpa | ctpa | 实际可访问（首选源） | CTPA DR1 归档可访问且含有效轮廓成员 J2322+2057_CPTADR1_polprof.npz (83.0 kB)；处理后积分偏振轮廓、无时间轴 |
| J2326+6113 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_153302.FTp HTTP 206（列表 payload 约 153.6 kB） |
| J2354+6155 | nanshan | nanshan | 实际可访问（首选源） | XAO 公开 .FTp 可访问：候选 300 个，探针 u000104_155004.FTp HTTP 206（列表 payload 约 153.6 kB） |
