# Hawkeye → XS-GEM5 自动实现与验证 MVP

实验结论：`subset_only_no_full_signoff`；最佳已测变体 `v2`。所有子集均为估计，未测范围不外推；独立审计通过不代表自动采纳，`agent_auto_accept=false`。

机器账本：`/nfs/home/wujiabin/work/xs-paper-flow/experiments/hawkeye/mvp_summary.json`；生成时间 `2026-12-01T19:05:35.932505+00:00`。

## 工程结构与复用边界

Python 3.11+ 标准库工程。schemas 提供五个严格 JSON 契约；db 管理独立数据库；runner 负责健康探测、SSH 槽位、唯一启动、原生 Full 与恢复；builder 固定构建身份；evaluation 执行零重复漏斗；diagnostics 桥接 xs-perf；auditor 独立核验原始证据；orchestrator/mvp 连接七阶段及四角色结构化 Agent。

xs-perf、统一数据库工具源码、warmup_fingerprint 和原 GEM5/Phase3 工作区均只读复用。原库通过 SQLite backup 复制后持久化到 data/performance.sqlite，保留原 18 表，幂等新增两张论文表。数据库不进入 Git。

本次论文研究、规格、隔离源码和构建先通过角色接口及 builder 准备；当前 MVP flow 配置的前两阶段验证规格并冻结构建身份，随后自动执行 Gate1、评估、诊断、适配和终审。

```bash
export PYTHONPATH="$PWD/src"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests -v
python3 -m xs_paper_flow query Hawkeye
python3 -m xs_paper_flow flow --config experiments/hawkeye/flow_config.json --state ~/.tmp/xs-paper-flow-mvp-20261201/flow/state.json
```

流程可断点恢复。每个正式点使用原生 20M warmup+20M ROI、seed=1、单核 DiffTest/mem-dedup/TEA/DIP ON。CPU busy≤70%、可用内存≥100GiB、每节点 GEM5≤24、任务总数≤64，编译≤32；node035 被代码拒绝。哈希准备中的 worker 同样预留槽位。每点独立 m5out/dramsim3。

## 冻结身份与默认 OFF

初始冻结记录见 baselines/registry.json；最新 xs-dev 加已验证模拟器优化的 port_manifest 记录空 cherry 和来源。全部性能分数直接配对新二进制 OFF；旧二进制只用于功能等价验证。

| 字段 | 实值 |
| --- | --- |
| git_sha | 37e343a61ce59685bcfcf874b6aa5a88f60d0e29 |
| binary_sha256 | 5a22d4b97574a64388a4680d91bfbd4c073194dc98ad6f1264df9ffbeed92263 |
| ref_sha256 | dcc1dfd52cc7bad5a308d4e94e2d77ee48640cad047cef4400dc5233f59a1e71 |
| config_script_sha256 | 82472b00819ba03e947080efe4f0bcccbaefa92a23f78c99f02cdc3456dc3fb9 |
| profile_sha256 | 1e8e850e94dba6f7903c0e28c3ff365b54b380221dc4deaf63e7d72f3596f5b7 |
| restorer_sha256 | c47750dd7acc93a664bbcd35278633d510c6ce785d63d7fca22dce00cbd8b2b6 |

| 冻结对象 | git SHA | binary SHA256 | 同点INI SHA256（hmmer_nph3/7894） |
| --- | --- | --- | --- |
| 初始Baseline | aeb5bb848d884b6fad6e978fd9a7ad2d4cda8c44 | f35fd356386a3995bc5963016805405374da6828323fab12017be89d5c5adcf4 | b44f9cf089bb4ff532bf49b8372b85e09a554c12591492bc259edddca2a41ce8 |
| 本轮同二进制OFF | 37e343a61ce59685bcfcf874b6aa5a88f60d0e29 | 5a22d4b97574a64388a4680d91bfbd4c073194dc98ad6f1264df9ffbeed92263 | b44f9cf089bb4ff532bf49b8372b85e09a554c12591492bc259edddca2a41ce8 |

| 构建证据 | 实值 |
| --- | --- |
| compiler | Ubuntu clang version 19.1.1 (1ubuntu1~24.04.2) |
| command | scons build/RISCV/gem5.fast -j32 --with-lto --linker=gold LINKFLAGS_EXTRA=-Wl,-plugin-opt,jobs=32 |
| build receipt | /nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/build_attempts/hawkeye-v1-1796144795919127401/build.json |

初次默认 CI REF 不支持 mem-dedup，烟测失败日志保留；正式运行统一使用已验证 Phase3 normal-dedup REF。该失败烟测没有性能评分。

实际配置：四个 L2 slice 原为 XSDRRIPRP，32MiB mostly-exclusive L3 原为 LRURP。不是两层均 DRRIP。原始 all profile 有 1094 点；正式采用 checkpoints_cov0.3.json 的 145 点/55 workloads/29 benchmarks。新 OFF 与初始 Baseline 的全部 145 点非 host stats 及确定性输出逐字节比较，结果见 off/functional_equivalence.json。ON 仅允许规格内 replacement_policy 对象变化。身份验证含 xs-perf audit_identity、实际 checkpoint/REF/restorer 哈希、构建补丁和启动命令。

## v1 实现、忠实范围与开销

实现 64 sampled sets、全局 2400 项 LRU sampler、8×相联度历史、quantum=4 OPTgen、三位饱和 PC Predictor，以及论文 friendly=0/averse=7、friendly insertion-only 老化和 sampler 内实际 friendly eviction 负训练。getVictim 不改变训练状态；tempBlock 不发送替换通知。

公开偏差：任务要求默认 12 位索引，原论文是 13 位；提供 13 位参数但本轮未测。使用确定性哈希和弱 averse 初值，完整 64 位 tag/PC/逻辑时间与 epoch；量化历史保留额外端点桶，过期复用不训练。缺 PC 映射 PC0；到达 accessBlock 的 Request-prefetch 共享学习。局部生成预取绕过此 hook，其 fill 仍更新替换状态；prefetchRequests 不代表全部预取流量。retry lookup 是新的观察。上述接线选择并非论文已说明的硬件细节，不能声称逐参数完全重现。

GTest 覆盖 Figure6、容量约束、饱和、previous-PC、sampler LRU、victim/老化、真实驱逐及非对齐历史边界。原先审计发现的 tentative-eviction、tempBlock 和端点覆盖问题已在正式数据前修复；构建与审计失败记录保留。

| 变体/实例 | sets | ways | occupancy buckets | 逻辑状态预算 bits |
| --- | --- | --- | --- | --- |
| v1/system.l2_wrappers.slices0.inner_cache | 1024 | 8 | 17 | 703232 |
| v1/system.l2_wrappers.slices1.inner_cache | 1024 | 8 | 17 | 703232 |
| v1/system.l2_wrappers.slices2.inner_cache | 1024 | 8 | 17 | 703232 |
| v1/system.l2_wrappers.slices3.inner_cache | 1024 | 8 | 17 | 703232 |
| v1/system.l3 | 32768 | 16 | 33 | 3062912 |
| v2/system.l2_wrappers.slices0.inner_cache | 1024 | 8 | 17 | 703232 |
| v2/system.l2_wrappers.slices1.inner_cache | 1024 | 8 | 17 | 703232 |
| v2/system.l2_wrappers.slices2.inner_cache | 1024 | 8 | 17 | 703232 |
| v2/system.l2_wrappers.slices3.inner_cache | 1024 | 8 | 17 | 703232 |

逐字段核算见 mvp_summary.json 的 hardware.instances.logical_fields_bits。此预算显式计入 sampler set/tag/PC/time/valid/LRU、occupancy、epoch/valid、clock、采样映射、RRPV/valid；采用注明的紧凑逻辑编码，不等于 C++ 容器占用或实际芯片。原论文 16,096B auxiliary 与 28,384B total payload 是其 2MiB 条件下的字段小计。完整物理开销、对 Baseline 的增量面积、功耗、时序均为 null。

## Full 漏斗实测与零重复审计

正式账本以当前 identity 为键；失败启动记录在 failed_startup：早期5个ON点因 MemorySize 字符串转换在模拟前退出，配套 OFF 队列被主动取消。保留其原始 ledger、日志、取消进程回执和旧二进制，修正后使用新源码/构建身份。取消批次不是正式结果，也不计为同一运行身份下的重复作业；其完整 CPU 成本未测，为 null。下表小时数仅统计保留的正常正式进程 elapsed。

| 启动/取消尝试 | 启动数 | 正常闭合Full点 | 状态 | 分配小时 |
| --- | --- | --- | --- | --- |
| paperflow-hawkeye-v1-c1107f48054c64e8 | 5 | 0 | startup_failed | null |
| paperflow-hawkeye-off-219721c2a956552a | 48 | 0 | cancelled_before_any_full_completion | null |

| 变体 | Tier | 点数 | 范围 | ΔSPEC06 | ΔSPECint | ΔSPECfp | 累计作业 | 重复 | 决定 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| v1 | 1 | 29 | subset_estimate | -0.708184% | -3.099476% | +1.015230% | 29 | 0 | diagnose |
| v1 | 2 | null | 未运行（目标55点） | null | null | null | 0新增 | 0新增 | 前层止损 |
| v1 | 3 | null | 未运行（目标145点） | null | null | null | 0新增 | 0新增 | 前层止损 |
| v2 | 1 | 29 | subset_estimate | -0.403057% | -1.613571% | +0.460380% | 29 | 0 | diagnose |
| v2 | 2 | null | 未运行（目标55点） | null | null | null | 0新增 | 0新增 | 前层止损 |
| v2 | 3 | null | 未运行（目标145点） | null | null | null | 0新增 | 0新增 | 前层止损 |

| 变体 | 成功点 | 失败点 | 启动数 | 重复数 | full_signoff | 单核分配小时 |
| --- | --- | --- | --- | --- | --- | --- |
| off | 145 | 0 | 145 | 0 | True | 18.324321 |
| v1 | 29 | 0 | 29 | 0 | False | 4.164123 |
| v2 | 29 | 0 | 29 | 0 | False | 4.469483 |

成功正式 Full（含初始冻结 Baseline）的单核分配时间为 46.652222 小时；这是单核进程 elapsed 求和，不是硬件 CPU utilization 或集群计费。包含取消批次的总成本未测，paper_experiments.total_core_hours=null。

计分：每点 CPI=原始 ROI cycles/实际 committedInsts；workload 内归一化 SimPoint 权重，再按完整 workload 指令量组合 benchmark，最后对 benchmark 取等权几何比值。子集采用同二进制完整 OFF 的 A-runtime 系数并在已测 benchmark 内条件归一化。逐点 signed log contribution 守恒为 log(1+ΔSPEC06)；普通 speedup 百分比不可直接相加。

Tier1 为29个 BM各一点；Tier2 仅新增26个缺失workload；Tier3 仅新增90点。Gate1点计入对应变体已完成队列。缺失层级不补造数据。Tier1严格按−0.20%且压力点无正收益止损；Tier2按预声明退化/抵消条件进入诊断。

## TEA/DIP 与预测核对

### v1（subset_estimate）

| 指标 | 预期 | before | after | matched | 统计口径 |
| --- | --- | --- | --- | --- | --- |
| system.l3.demandMisses::total | decrease | 0.009205779970758821 | 0.010626591702511018 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices0.inner_cache.demandMisses::total | decrease | 0.0016396757544975859 | 0.0016356660013236524 | True | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices1.inner_cache.demandMisses::total | decrease | 0.0015145170993458505 | 0.0015163227788392254 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices2.inner_cache.demandMisses::total | decrease | 0.0013727636256628175 | 0.001388684714888833 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices3.inner_cache.demandMisses::total | decrease | 0.0013447774213931614 | 0.00137122438543012 | False | paired_unweighted_mean_per_retired_instruction |
| system.l3.replacement_policy.sampledAccesses | nonzero | None | 58969.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.optgenHits | nonzero | None | 48868.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.optgenMisses | nonzero | None | 475.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.predFriendly | nonzero | None | 21513854.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.predAverse | nonzero | None | 2644491.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.friendlyInsertions | nonzero | None | 12689175.0 | True | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.averseInsertions | nonzero | None | 2482726.0 | True | sum_of_available_ON_raw_counts |

逐 workload 分配（沿用本层已测点条件归一化；缺测不填零）：

| workload | 已测/全部点 | scoped suite log贡献 |
| --- | --- | --- |
| GemsFDTD | 1/2 | -0.001507990682 |
| astar_biglakes | 0/2 | null |
| astar_rivers | 1/2 | -0.000042222811 |
| bwaves | 1/1 | +0.001994629768 |
| bzip2_chicken | 0/2 | null |
| bzip2_combined | 0/2 | null |
| bzip2_html | 1/2 | -0.000070423610 |
| bzip2_liberty | 0/1 | null |
| bzip2_program | 0/2 | null |
| bzip2_source | 0/3 | null |
| cactusADM | 1/1 | +0.000012865239 |
| calculix | 1/2 | +0.000000000000 |
| dealII | 1/3 | -0.000725342493 |
| gamess_cytosine | 0/4 | null |
| gamess_gradient | 0/3 | null |
| gamess_triazolium | 1/4 | +0.000000000000 |
| gcc_166 | 0/2 | null |
| gcc_200 | 0/3 | null |
| gcc_cpdecl | 0/2 | null |
| gcc_expr | 0/2 | null |
| gcc_expr2 | 0/2 | null |
| gcc_g23 | 0/2 | null |
| gcc_s04 | 1/2 | -0.000100625089 |
| gcc_scilab | 0/2 | null |
| gcc_typeck | 0/3 | null |
| gobmk_13x13 | 0/3 | null |
| gobmk_nngs | 1/3 | -0.003311523907 |
| gobmk_score2 | 0/4 | null |
| gobmk_trevorc | 0/2 | null |
| gobmk_trevord | 0/3 | null |
| gromacs | 1/2 | +0.000000000000 |
| h264ref_foreman.baseline | 0/4 | null |
| h264ref_foreman.main | 0/4 | null |
| h264ref_sss | 1/4 | +0.000000000000 |
| hmmer_nph3 | 0/1 | null |
| hmmer_retro | 1/2 | +0.000000000000 |
| lbm | 1/1 | -0.000274744031 |
| leslie3d | 1/2 | -0.000113710944 |
| libquantum | 1/3 | -0.000211388534 |
| mcf | 1/2 | -0.005171364872 |
| milc | 1/4 | +0.007203698338 |
| namd | 1/5 | +0.000012214819 |
| omnetpp | 1/1 | -0.001326501165 |
| perlbench_checkspam | 1/2 | -0.000231535123 |
| perlbench_diffmail | 0/1 | null |
| perlbench_splitmail | 0/1 | null |
| povray | 1/4 | +0.000000000000 |
| sjeng | 1/3 | -0.000077732450 |
| soplex_pds-50 | 0/3 | null |
| soplex_ref | 1/2 | -0.000104325294 |
| sphinx3 | 1/3 | -0.000458963213 |
| tonto | 1/4 | +0.000043753707 |
| wrf | 1/3 | -0.000047592426 |
| xalancbmk | 1/10 | -0.002485065488 |
| zeusmp | 1/3 | -0.000113149520 |

全部逐点贡献如下；正数是收益，负数是退化，贡献单位为 suite log-speedup。

| 切片 | before CPI | after CPI | 切片 speedup | signed log贡献 |
| --- | --- | --- | --- | --- |
| mcf/6753 | 1.406761517 | 1.634373985 | -13.926584% | -0.005171364872 |
| gobmk_nngs/28380 | 0.483040576 | 0.531729473 | -9.156705% | -0.003311523907 |
| xalancbmk/4478 | 0.597917680 | 0.642598418 | -6.953135% | -0.002485065488 |
| GemsFDTD/43464 | 0.289194478 | 0.302122065 | -4.278929% | -0.001507990682 |
| omnetpp/18492 | 0.670308216 | 0.696596382 | -3.773802% | -0.001326501165 |
| dealII/46309 | 0.662959800 | 0.677052818 | -2.081524% | -0.000725342493 |
| sphinx3/157921 | 0.235574009 | 0.238730443 | -1.322175% | -0.000458963213 |
| lbm/6382 | 0.374228062 | 0.377221663 | -0.793592% | -0.000274744031 |
| perlbench_checkspam/5886 | 0.200295050 | 0.201644460 | -0.669203% | -0.000231535123 |
| libquantum/69175 | 0.180863241 | 0.181975386 | -0.611152% | -0.000211388534 |
| leslie3d/18494 | 0.200178120 | 0.200839321 | -0.329219% | -0.000113710944 |
| zeusmp/47363 | 0.340178451 | 0.341296524 | -0.327596% | -0.000113149520 |
| soplex_ref/5312 | 0.415305875 | 0.416564258 | -0.302086% | -0.000104325294 |
| gcc_s04/3001 | 0.399501850 | 0.400669350 | -0.291387% | -0.000100625089 |
| sjeng/94536 | 0.326393749 | 0.327130349 | -0.225170% | -0.000077732450 |
| bzip2_html/4897 | 0.461304165 | 0.462247242 | -0.204020% | -0.000070423610 |
| wrf/9169 | 0.184739591 | 0.184994741 | -0.137923% | -0.000047592426 |
| astar_rivers/8610 | 0.283531343 | 0.283878728 | -0.122371% | -0.000042222811 |
| calculix/5756 | 0.174436811 | 0.174436811 | +0.000000% | -0.000000000000 |
| gamess_triazolium/85938 | 0.158862313 | 0.158862313 | +0.000000% | -0.000000000000 |
| gromacs/105 | 0.356922478 | 0.356922478 | +0.000000% | -0.000000000000 |
| h264ref_sss/19498 | 0.147021137 | 0.147021137 | +0.000000% | -0.000000000000 |
| hmmer_retro/59969 | 0.150352490 | 0.150352490 | +0.000000% | -0.000000000000 |
| povray/7650 | 0.291269215 | 0.291269215 | +0.000000% | -0.000000000000 |
| namd/50633 | 0.261882139 | 0.261789389 | +0.035429% | +0.000012214819 |
| cactusADM/163 | 0.200095260 | 0.200020620 | +0.037316% | +0.000012865239 |
| tonto/22517 | 0.274357677 | 0.274009777 | +0.126966% | +0.000043753707 |
| bwaves/13153 | 0.345228346 | 0.325825450 | +5.954997% | +0.001994629768 |
| milc/5841 | 1.081224674 | 0.877381921 | +23.233070% | +0.007203698338 |

| xs-perf 调用回执 | 退出码 |
| --- | --- |
| experiments/hawkeye/v1/diagnostics/compare_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/mcf-6753/baseline_profile_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/mcf-6753/candidate_profile_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/mcf-6753/dip_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/gobmk_nngs-28380/baseline_profile_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/gobmk_nngs-28380/candidate_profile_receipt.json | 0 |
| experiments/hawkeye/v1/diagnostics/gobmk_nngs-28380/dip_receipt.json | 0 |

| Top-2切片 | 缓存层级 | OFF demand MPKI | ON demand MPKI |
| --- | --- | --- | --- |
| mcf/6753 | l2 | 53.999975700 | 56.395375378 |
| mcf/6753 | l3 | 33.151335082 | 70.612081775 |
| gobmk_nngs/28380 | l2 | 0.437299978 | 0.773599961 |
| gobmk_nngs/28380 | l3 | 1.820999909 | 2.321149884 |

贡献最低的两个关键点的实际 ROI 样本归因（份额为各自分母的百分比，事件/原因可能重叠）：

| 切片 | 采样器 | state/event/cause | OFF份额 | ON份额 |
| --- | --- | --- | --- | --- |
| mcf/6753 | tea_shares | samplesByState::Computing | 11.321598% | 8.877948% |
| mcf/6753 | tea_shares | samplesByState::Stalled | 81.094100% | 83.209316% |
| mcf/6753 | tea_shares | samplesByState::Flushed | 7.584303% | 7.912737% |
| mcf/6753 | tea_shares | samplesByState::Drained | 0.000000% | 0.000000% |
| mcf/6753 | tea_shares | samplesByEvent::DR_L1 | 0.000000% | 0.000000% |
| mcf/6753 | tea_shares | samplesByEvent::DR_TLB | 0.000000% | 0.000000% |
| mcf/6753 | tea_shares | samplesByEvent::DR_SQ | 0.000000% | 0.000000% |
| mcf/6753 | tea_shares | samplesByEvent::FL_MB | 7.797914% | 8.090135% |
| mcf/6753 | tea_shares | samplesByEvent::FL_EX | 0.000000% | 0.000000% |
| mcf/6753 | tea_shares | samplesByEvent::FL_MO | 0.000036% | 0.000083% |
| mcf/6753 | tea_shares | samplesByEvent::ST_L1 | 71.587805% | 75.192759% |
| mcf/6753 | tea_shares | samplesByEvent::ST_TLB | 54.508100% | 59.214800% |
| mcf/6753 | tea_shares | samplesByEvent::ST_LLC | 16.170834% | 51.241379% |
| mcf/6753 | dip_shares | slotsByState::Base | 8.885572% | 7.648125% |
| mcf/6753 | dip_shares | slotsByState::Stall | 24.925263% | 29.476833% |
| mcf/6753 | dip_shares | slotsByState::FrontEnd | 3.874598% | 3.377041% |
| mcf/6753 | dip_shares | slotsByState::Misspeculation | 62.313334% | 59.497513% |
| mcf/6753 | dip_shares | slotsByCause::S_ROB | 0.000089% | 0.046345% |
| mcf/6753 | dip_shares | slotsByCause::S_ISB | 15.982432% | 12.339273% |
| mcf/6753 | dip_shares | slotsByCause::S_LDQ | 0.708926% | 9.266773% |
| mcf/6753 | dip_shares | slotsByCause::S_STQ | 0.000000% | 0.000000% |
| mcf/6753 | dip_shares | slotsByCause::S_REN | 8.234422% | 7.825709% |
| mcf/6753 | dip_shares | slotsByCause::S_SER | 0.000000% | 0.000000% |
| mcf/6753 | dip_shares | slotsByCause::F_BUB | 3.874598% | 3.377041% |
| mcf/6753 | dip_shares | slotsByCause::F_CTM | 0.000000% | 0.000000% |
| mcf/6753 | dip_shares | slotsByCause::M_SWE | 0.000000% | 0.000000% |
| mcf/6753 | dip_shares | slotsByCause::M_FL | 62.313334% | 59.497513% |
| mcf/6753 | dip_shares | slotsByCause::M_UNKNOWN | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Computing | 26.060335% | 23.856519% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Stalled | 48.740551% | 45.297440% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Flushed | 24.888446% | 23.620647% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Drained | 0.310667% | 7.225394% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_L1 | 0.167103% | 1.727729% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_TLB | 0.002017% | 0.001763% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_SQ | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_MB | 25.450110% | 24.214829% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_EX | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_MO | 0.135786% | 0.130085% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_L1 | 10.594315% | 9.883999% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_TLB | 8.048498% | 7.404382% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_LLC | 9.710708% | 9.103761% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Base | 25.561605% | 23.221136% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Stall | 3.498703% | 2.997991% |
| gobmk_nngs/28380 | dip_shares | slotsByState::FrontEnd | 8.004024% | 14.971409% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Misspeculation | 62.935541% | 58.809349% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_ROB | 0.056890% | 0.031529% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_ISB | 0.768344% | 0.694771% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_LDQ | 0.007749% | 0.004622% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_STQ | 0.100549% | 0.080171% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_REN | 2.565761% | 2.186954% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_SER | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::F_BUB | 7.810104% | 13.151753% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::F_CTM | 0.193920% | 1.819656% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_SWE | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_FL | 62.935541% | 58.809349% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_UNKNOWN | 0.000000% | 0.000000% |

### v2（subset_estimate）

| 指标 | 预期 | before | after | matched | 统计口径 |
| --- | --- | --- | --- | --- | --- |
| system.l3.demandMisses::total | decrease | 0.009205779970758821 | 0.009288009027670161 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices0.inner_cache.demandMisses::total | decrease | 0.0016396757544975859 | 0.0016662431200364313 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices1.inner_cache.demandMisses::total | decrease | 0.0015145170993458505 | 0.001542012077711085 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices2.inner_cache.demandMisses::total | decrease | 0.0013727636256628175 | 0.0014101620656423758 | False | paired_unweighted_mean_per_retired_instruction |
| system.l2_wrappers.slices3.inner_cache.demandMisses::total | decrease | 0.0013447774213931614 | 0.0013879620599715984 | False | paired_unweighted_mean_per_retired_instruction |
| system.l3.replacement_policy.sampledAccesses | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.optgenHits | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.optgenMisses | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.predFriendly | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.predAverse | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.friendlyInsertions | nonzero | None | None | None | sum_of_available_ON_raw_counts |
| system.l3.replacement_policy.averseInsertions | nonzero | None | None | None | sum_of_available_ON_raw_counts |

逐 workload 分配（沿用本层已测点条件归一化；缺测不填零）：

| workload | 已测/全部点 | scoped suite log贡献 |
| --- | --- | --- |
| GemsFDTD | 1/2 | -0.000346349989 |
| astar_biglakes | 0/2 | null |
| astar_rivers | 1/2 | -0.000042222811 |
| bwaves | 1/1 | -0.000022267278 |
| bzip2_chicken | 0/2 | null |
| bzip2_combined | 0/2 | null |
| bzip2_html | 1/2 | -0.000070423610 |
| bzip2_liberty | 0/1 | null |
| bzip2_program | 0/2 | null |
| bzip2_source | 0/3 | null |
| cactusADM | 1/1 | +0.000012865239 |
| calculix | 1/2 | +0.000000000000 |
| dealII | 1/3 | -0.000725342493 |
| gamess_cytosine | 0/4 | null |
| gamess_gradient | 0/3 | null |
| gamess_triazolium | 1/4 | +0.000000000000 |
| gcc_166 | 0/2 | null |
| gcc_200 | 0/3 | null |
| gcc_cpdecl | 0/2 | null |
| gcc_expr | 0/2 | null |
| gcc_expr2 | 0/2 | null |
| gcc_g23 | 0/2 | null |
| gcc_s04 | 1/2 | -0.000100625089 |
| gcc_scilab | 0/2 | null |
| gcc_typeck | 0/3 | null |
| gobmk_13x13 | 0/3 | null |
| gobmk_nngs | 1/3 | -0.003311523907 |
| gobmk_score2 | 0/4 | null |
| gobmk_trevorc | 0/2 | null |
| gobmk_trevord | 0/3 | null |
| gromacs | 1/2 | +0.000000000000 |
| h264ref_foreman.baseline | 0/4 | null |
| h264ref_foreman.main | 0/4 | null |
| h264ref_sss | 1/4 | +0.000000000000 |
| hmmer_nph3 | 0/1 | null |
| hmmer_retro | 1/2 | +0.000000000000 |
| lbm | 1/1 | -0.000415394207 |
| leslie3d | 1/2 | -0.000066069199 |
| libquantum | 1/3 | -0.000151466702 |
| mcf | 1/2 | -0.000493629004 |
| milc | 1/4 | +0.004832219123 |
| namd | 1/5 | +0.000012214819 |
| omnetpp | 1/1 | -0.001045231076 |
| perlbench_checkspam | 1/2 | -0.000231535123 |
| perlbench_diffmail | 0/1 | null |
| perlbench_splitmail | 0/1 | null |
| povray | 1/4 | +0.000000000000 |
| sjeng | 1/3 | -0.000077732450 |
| soplex_pds-50 | 0/3 | null |
| soplex_ref | 1/2 | -0.000013340623 |
| sphinx3 | 1/3 | -0.000458963213 |
| tonto | 1/4 | +0.000043753707 |
| wrf | 1/3 | -0.000047592426 |
| xalancbmk | 1/10 | -0.001206910063 |
| zeusmp | 1/3 | -0.000113149520 |

全部逐点贡献如下；正数是收益，负数是退化，贡献单位为 suite log-speedup。

| 切片 | before CPI | after CPI | 切片 speedup | signed log贡献 |
| --- | --- | --- | --- | --- |
| gobmk_nngs/28380 | 0.483040576 | 0.531729473 | -9.156705% | -0.003311523907 |
| xalancbmk/4478 | 0.597917680 | 0.619215576 | -3.439496% | -0.001206910063 |
| omnetpp/18492 | 0.670308216 | 0.690937473 | -2.985691% | -0.001045231076 |
| dealII/46309 | 0.662959800 | 0.677052818 | -2.081524% | -0.000725342493 |
| mcf/6753 | 1.406761517 | 1.427044479 | -1.421327% | -0.000493629004 |
| sphinx3/157921 | 0.235574009 | 0.238730443 | -1.322175% | -0.000458963213 |
| lbm/6382 | 0.374228062 | 0.378763438 | -1.197416% | -0.000415394207 |
| GemsFDTD/43464 | 0.289194478 | 0.292113827 | -0.999388% | -0.000346349989 |
| perlbench_checkspam/5886 | 0.200295050 | 0.201644460 | -0.669203% | -0.000231535123 |
| libquantum/69175 | 0.180863241 | 0.181659436 | -0.438290% | -0.000151466702 |
| zeusmp/47363 | 0.340178451 | 0.341296524 | -0.327596% | -0.000113149520 |
| gcc_s04/3001 | 0.399501850 | 0.400669350 | -0.291387% | -0.000100625089 |
| sjeng/94536 | 0.326393749 | 0.327130349 | -0.225170% | -0.000077732450 |
| bzip2_html/4897 | 0.461304165 | 0.462247242 | -0.204020% | -0.000070423610 |
| leslie3d/18494 | 0.200178120 | 0.200562030 | -0.191417% | -0.000066069199 |
| wrf/9169 | 0.184739591 | 0.184994741 | -0.137923% | -0.000047592426 |
| astar_rivers/8610 | 0.283531343 | 0.283878728 | -0.122371% | -0.000042222811 |
| bwaves/13153 | 0.345228346 | 0.345451350 | -0.064554% | -0.000022267278 |
| soplex_ref/5312 | 0.415305875 | 0.415466579 | -0.038680% | -0.000013340623 |
| calculix/5756 | 0.174436811 | 0.174436811 | +0.000000% | -0.000000000000 |
| gamess_triazolium/85938 | 0.158862313 | 0.158862313 | +0.000000% | -0.000000000000 |
| gromacs/105 | 0.356922478 | 0.356922478 | +0.000000% | -0.000000000000 |
| h264ref_sss/19498 | 0.147021137 | 0.147021137 | +0.000000% | -0.000000000000 |
| hmmer_retro/59969 | 0.150352490 | 0.150352490 | +0.000000% | -0.000000000000 |
| povray/7650 | 0.291269215 | 0.291269215 | +0.000000% | -0.000000000000 |
| namd/50633 | 0.261882139 | 0.261789389 | +0.035429% | +0.000012214819 |
| cactusADM/163 | 0.200095260 | 0.200020620 | +0.037316% | +0.000012865239 |
| tonto/22517 | 0.274357677 | 0.274009777 | +0.126966% | +0.000043753707 |
| milc/5841 | 1.081224674 | 0.939845294 | +15.042835% | +0.004832219123 |

| xs-perf 调用回执 | 退出码 |
| --- | --- |
| experiments/hawkeye/v2/diagnostics/compare_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/gobmk_nngs-28380/baseline_profile_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/gobmk_nngs-28380/candidate_profile_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/gobmk_nngs-28380/dip_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/xalancbmk-4478/baseline_profile_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/xalancbmk-4478/candidate_profile_receipt.json | 0 |
| experiments/hawkeye/v2/diagnostics/xalancbmk-4478/dip_receipt.json | 0 |

| Top-2切片 | 缓存层级 | OFF demand MPKI | ON demand MPKI |
| --- | --- | --- | --- |
| gobmk_nngs/28380 | l2 | 0.437299978 | 0.773599961 |
| gobmk_nngs/28380 | l3 | 1.820999909 | 2.321149884 |
| xalancbmk/4478 | l2 | 23.492851175 | 23.048945390 |
| xalancbmk/4478 | l3 | 6.748200337 | 6.782598643 |

贡献最低的两个关键点的实际 ROI 样本归因（份额为各自分母的百分比，事件/原因可能重叠）：

| 切片 | 采样器 | state/event/cause | OFF份额 | ON份额 |
| --- | --- | --- | --- | --- |
| gobmk_nngs/28380 | tea_shares | samplesByState::Computing | 26.060335% | 23.856519% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Stalled | 48.740551% | 45.297440% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Flushed | 24.888446% | 23.620647% |
| gobmk_nngs/28380 | tea_shares | samplesByState::Drained | 0.310667% | 7.225394% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_L1 | 0.167103% | 1.727729% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_TLB | 0.002017% | 0.001763% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::DR_SQ | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_MB | 25.450110% | 24.214829% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_EX | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::FL_MO | 0.135786% | 0.130085% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_L1 | 10.594315% | 9.883999% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_TLB | 8.048498% | 7.404382% |
| gobmk_nngs/28380 | tea_shares | samplesByEvent::ST_LLC | 9.710708% | 9.103761% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Base | 25.561605% | 23.221136% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Stall | 3.498703% | 2.997991% |
| gobmk_nngs/28380 | dip_shares | slotsByState::FrontEnd | 8.004024% | 14.971409% |
| gobmk_nngs/28380 | dip_shares | slotsByState::Misspeculation | 62.935541% | 58.809349% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_ROB | 0.056890% | 0.031529% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_ISB | 0.768344% | 0.694771% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_LDQ | 0.007749% | 0.004622% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_STQ | 0.100549% | 0.080171% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_REN | 2.565761% | 2.186954% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::S_SER | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::F_BUB | 7.810104% | 13.151753% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::F_CTM | 0.193920% | 1.819656% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_SWE | 0.000000% | 0.000000% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_FL | 62.935541% | 58.809349% |
| gobmk_nngs/28380 | dip_shares | slotsByCause::M_UNKNOWN | 0.000000% | 0.000000% |
| xalancbmk/4478 | tea_shares | samplesByState::Computing | 21.532029% | 20.759196% |
| xalancbmk/4478 | tea_shares | samplesByState::Stalled | 69.274899% | 69.421189% |
| xalancbmk/4478 | tea_shares | samplesByState::Flushed | 4.063553% | 3.930351% |
| xalancbmk/4478 | tea_shares | samplesByState::Drained | 5.129519% | 5.889264% |
| xalancbmk/4478 | tea_shares | samplesByEvent::DR_L1 | 2.579974% | 3.089552% |
| xalancbmk/4478 | tea_shares | samplesByEvent::DR_TLB | 0.046399% | 0.065563% |
| xalancbmk/4478 | tea_shares | samplesByEvent::DR_SQ | 0.000000% | 0.000000% |
| xalancbmk/4478 | tea_shares | samplesByEvent::FL_MB | 4.099370% | 3.968863% |
| xalancbmk/4478 | tea_shares | samplesByEvent::FL_EX | 0.000000% | 0.000000% |
| xalancbmk/4478 | tea_shares | samplesByEvent::FL_MO | 0.046595% | 0.042756% |
| xalancbmk/4478 | tea_shares | samplesByEvent::ST_L1 | 60.442708% | 60.884122% |
| xalancbmk/4478 | tea_shares | samplesByEvent::ST_TLB | 6.418753% | 7.475370% |
| xalancbmk/4478 | tea_shares | samplesByEvent::ST_LLC | 3.824168% | 7.830763% |
| xalancbmk/4478 | dip_shares | slotsByState::Base | 20.889931% | 20.171395% |
| xalancbmk/4478 | dip_shares | slotsByState::Stall | 33.859433% | 33.385441% |
| xalancbmk/4478 | dip_shares | slotsByState::FrontEnd | 18.384655% | 20.369792% |
| xalancbmk/4478 | dip_shares | slotsByState::Misspeculation | 26.865673% | 26.073149% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_ROB | 0.024301% | 0.030854% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_ISB | 29.121381% | 27.655693% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_LDQ | 0.069118% | 0.162590% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_STQ | 0.000000% | 0.000000% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_REN | 4.663329% | 5.636019% |
| xalancbmk/4478 | dip_shares | slotsByCause::S_SER | 0.022112% | 0.021407% |
| xalancbmk/4478 | dip_shares | slotsByCause::F_BUB | 15.220577% | 15.922614% |
| xalancbmk/4478 | dip_shares | slotsByCause::F_CTM | 3.164078% | 4.447178% |
| xalancbmk/4478 | dip_shares | slotsByCause::M_SWE | 0.000000% | 0.000000% |
| xalancbmk/4478 | dip_shares | slotsByCause::M_FL | 26.865673% | 26.073149% |
| xalancbmk/4478 | dip_shares | slotsByCause::M_UNKNOWN | 0.000000% | 0.000000% |

profile_report 和 analyze_dip 对贡献最低的两个关键点读取实际原件；具体 state/PC/分母见各 diagnostics 子目录。TEA/DIP 是采样归因，不直接等同可省周期。demand MPKI 沿用 GEM5 命令分类；下层转发预取可能成为普通 read，不能把该字段等同纯 CPU demand 请求。未采集逐请求 PrefetchTrace 时，生命周期/污染因果结论保持未知，不能由 pfUseful 或 Request 标志单独证明。

## 证据驱动适配与三态对照

v2 选择 `l2`，复用相同 binary、OFF 与 v1 Control，仅切换应用层级。无新的 C++ diff，code_effects 共享真实实现证据。

假设：仅把 --hawkeye-target=both 改为 l2，保留四个 L2 slice 的 Hawkeye 和12位PC索引，L3恢复默认LRU。假设L3中缺PC与预取混合访问流降低了替换分类的有效性，并参与了mcf的miss与关键等待增加。去掉L3 Hawkeye应降低mcf的L3 MPKI、TEA ST_LLC权重/退休指令、DIP LDQ slots/退休指令和CPI，并改善相对v1的同点加权结果。这是层级隔离实验，尚未证明缺PC或预取是实际根因。

反证：如果配置与身份核验通过后，mcf的L3 MPKI及LLC等待、LDQ压力和CPI未降低，则联合预测不成立；miss降低而CPI不降，也不支持预期的时序联系。若gobmk的FrontEnd/Drained代价持续，不能把mcf的解释推广到gobmk。共同点集按原权重比较若未优于v1，适配的性能理由不成立；必须保留milc和bwaves等正贡献。29/55点仍是估计，完整145点才可获得对应候选的全量签核。

- 独立诊断复算了规范权重、逐点CPI和正负log贡献，并核验原始stats、日志、INI、seed与工具源码哈希。
- mcf同时出现L3 miss及关键等待增加；gobmk还有明显的前端/空ROB证据，不能用LLC等待单独解释。
- missing-PC与Request-prefetch计数来自观察到的lookup/分类事件，集合可能重叠，不能当作唯一请求计数或直接相加成百分比。
- 源码将缺PC映射到PC0，预取与其他请求共用学习器；局部生成预取可绕过lookup观察，但fill仍会分类。下层转发请求可保留prefetch标志，同时变成普通read命令。
- milc、bwaves存在正贡献；milc在L3命令分类miss更多时仍能改善，miss下降本身不是性能收益的充分条件。
- v1同时修改两层，当前相关性无法隔离各层因果；缺少逐请求PrefetchTrace和按PC训练结局，缺PC/预取污染的精确根因仍未知。

| Baseline/Control → Candidate | 共同点数 | 边际 ΔSPEC06 | 边际 ΔSPECint | 边际 ΔSPECfp |
| --- | --- | --- | --- | --- |
| off → v1 | 29 | -0.708184% | -3.099476% | +1.015230% |
| off → v2 | 29 | -0.403057% | -1.613571% | +0.460380% |
| v1 → v2 | 29 | +0.307304% | +1.533433% | -0.549274% |

mcf 前四项是预先声明的相对 v1 减少预测；其余行保留替代解释，未承诺变化方向。

| 点 | 原生指标/分母 | Baseline | v1 Control | v2 Candidate | 预测吻合 |
| --- | --- | --- | --- | --- | --- |
| mcf/6753 | cpi | 1.4067615169573173 | 1.6343739854682935 | 1.427044478647776 | True |
| mcf/6753 | l3_command_demand_mpki | 33.15133508189921 | 70.61208177543679 | 33.98974830051259 | True |
| mcf/6753 | tea_ST_LLC_weight_per_retired | 0.2274850652135362 | 0.8374757722983108 | 0.22592593233119493 | True |
| mcf/6753 | dip_LDQ_slots_per_retired | 0.07978321409755365 | 1.2116297952334079 | 0.0810841459457927 | True |
| mcf/6753 | dip_FrontEnd_slots_per_retired | 0.4360508537771158 | 0.4415477986965094 | 0.43164987841750607 | None |
| mcf/6753 | tea_Drained_samples_per_retired | 0.0 | 0.0 | 0.0 | None |
| gobmk_nngs/28380 | cpi | 0.4830405758479712 | 0.5317294734135263 | 0.5317294734135263 | None |
| gobmk_nngs/28380 | l3_command_demand_mpki | 1.8209999089500046 | 2.321149883942506 | 2.321149883942506 | None |
| gobmk_nngs/28380 | tea_ST_LLC_weight_per_retired | 0.04690665884610456 | 0.04840737832544427 | 0.04840737832544427 | None |
| gobmk_nngs/28380 | dip_LDQ_slots_per_retired | 0.0002994499850275007 | 0.00019659999017000048 | 0.00019659999017000048 | None |
| gobmk_nngs/28380 | dip_FrontEnd_slots_per_retired | 0.3093014845349258 | 0.6368591681570416 | 0.6368591681570416 | None |
| gobmk_nngs/28380 | tea_Drained_samples_per_retired | 0.0015006499249675038 | 0.0384195480790226 | 0.0384195480790226 | None |

## 数据库回写与论文 claim 审核

| 检查 | 实值 |
| --- | --- |
| integrity | "ok" |
| foreign_key_errors | [] |
| total_tables | 20 |
| code_effects | 6 |
| retrieved_papers | 1 |
| retrieved_transitions | 3 |
| new_run_counts | {"off": {"slices": 145, "counters": 14550}, "v1": {"slices": 29, "counters": 3887}, "v2": {"slices": 29, "counters": 3568}} |
| source_db_sha256 | "97fe69c126fb38dfca4cdd57ecf00733d5040933e48bf35226b58eaa8379385f" |
| source_db_unchanged | true |
| original_data_preservation | {"passed": true, "tables": {"commits": {"schema_unchanged": true, "original_rows": 7, "missing_or_changed_original_rows": 0}, "slice_sets": {"schema_unchanged": true, "original_rows": 2, "missing_or_changed_original_rows": 0}, "slices": {"schema_unchanged": true, "original_rows": 1239, "missing_or_changed_original_rows": 0}, "slice_set_members": {"schema_unchanged": true, "original_rows": 1239, "missing_or_changed_original_rows": 0}, "runs": {"schema_unchanged": true, "original_rows": 10, "missing_or_changed_original_rows": 0}, "slice_results": {"schema_unchanged": true, "original_rows": 7144, "missing_or_changed_original_rows": 0}, "metric_definitions": {"schema_unchanged": true, "original_rows": 106, "missing_or_changed_original_rows": 0}, "counter_values": {"schema_unchanged": true, "original_rows": 576104, "missing_or_changed_original_rows": 0}, "raw_counter_definitions": {"schema_unchanged": true, "original_rows": 41988, "missing_or_changed_original_rows": 0}, "raw_counter_dumps": {"schema_unchanged": true, "original_rows": 10, "missing_or_changed_original_rows": 0}, "aggregate_results": {"schema_unchanged": true, "original_rows": 1420, "missing_or_changed_original_rows": 0}, "artifacts": {"schema_unchanged": true, "original_rows": 1178, "missing_or_changed_original_rows": 0}, "import_batches": {"schema_unchanged": true, "original_rows": 0, "missing_or_changed_original_rows": 0}, "analysis_runs": {"schema_unchanged": true, "original_rows": 0, "missing_or_changed_original_rows": 0}, "features": {"schema_unchanged": true, "original_rows": 3, "missing_or_changed_original_rows": 0}, "code_changes": {"schema_unchanged": true, "original_rows": 5, "missing_or_changed_original_rows": 0}, "run_transitions": {"schema_unchanged": true, "original_rows": 3, "missing_or_changed_original_rows": 0}, "code_effects": {"schema_unchanged": true, "original_rows": 9, "missing_or_changed_original_rows": 0}}} |

代码 change_id=`f06a36ef1a78ce444dda468c5ae7707740be1ac411ddd6dc17a287c6e20dfd1d`。code_effects 每条引文由复用工具在真实文件 diff 中逐字校验；它证明来源，机制解释仍须结合计数器。run_transitions 将正负案例、覆盖与配置变化关联到真实代码。query Hawkeye 已检索回本次论文条目和效果。

论文声称敏感子集单核较 LRU +8.4%、LLC misses −17%，不是本机29BM全套结果；CPU、容量、编译器、输入、warmup/ROI 均不同。四核及 CACTI 能耗未测。paper_claim_audits 的对应实测值保留 null，以 different_conditions_not_directly_measured 标注；本机实测在独立口径表中报告。

## 独立审计、复现与后续

| 使用节点 | 本任务 GEM5 残留 | 本任务 worker 残留 |
| --- | --- | --- |
| node030 | 0 | 0 |
| node033 | 0 | 0 |

| 构建目录 | 已清理对象文件 | 对象逻辑字节 | 目录分配字节 before→after |
| --- | --- | --- | --- |
| /nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/build/baseline | 2712 | 722072052 | 1096179712→228646912 |
| /nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/build/hawkeye-v1 | 2316 | 711837348 | 1050902528→220069888 |

保留 gem5.fast、GTest、依赖库、源码补丁、构建回执和原始测量。对象字节数与文件系统分配字节分别记账。

独立程序审计见 audit_verdict.json，各变体原始审计与 funnel 每层审计均保留。四角色独立审阅见 independent_review.json。审阅通过=True。

raw stats/log/INI、launch、seed驱动、closure 和 TEA/DIP 保存在运行目录；所有性能数字可从 eval_ledger.json 与规范 profile 复算。每点及数据来源 SHA 在审计内；原 DB 哈希不变。源码、测试、规格和报告进入独立仓库；独立 GEM5 分支及其 base 在 impl_manifest、port_manifest 中保留。

后续先依据已测层级差异设计单机制实验，再考虑 prefetch/no-PC 学习分离、13位对照或采样覆盖调整；每次改变二进制都重新运行同源 OFF/Control。单点或子集收益只支持继续验证，不能默认采纳。需要硬件结论时增加综合/存储端口/关键路径与能耗实验，未测值继续为 null。
