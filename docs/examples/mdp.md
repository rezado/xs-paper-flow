# MDP：从计数改善、净收益不足到可实现的下一步

本例综合仓库已有的 PG-MDP、SSBench、Oracle 与 MASCOT-SMB 实验，解释为什么同属“减少内存依赖开销”的论文会得到不同结果。2026-12-11 只读梳理，未启动新仿真；文中引用的是已有实验结果，不声称本轮重新验收所有 raw。通用步骤见 [机制深挖流程](../../prompts/ai_entrypoint.md)。

[紧凑证据快照](mdp.evidence.json) 保存关键成绩、原件哈希、PC重复统计和模型边界，可离线复算贡献/边际比值。原始报告与账本作为独立本地归档供进一步下钻，不随源码发布；快照的算术验证不替代原始仿真验收。

## 先分清模型做了什么

这些实验的 GEM5 参考核固定在 `3a4f35df5df0b0f06f70a79b70e8f7bc325e7bc2`：kmhv3、SSIT1024、LFST32×4，原生 replay-based MDP 开启、strict-wait 关闭。真实等待发生在 LSQ read/replay 路径；论文里更早的 IQ gating、商用核同步策略和这里的语义不能直接等同。正式窗口为 20M warmup +20M ROI、seed1、DiffTest、mem-dedup 与 TEA/DIP。不同实验的实际 binary 与允许差异各自冻结，跨实验结果只作机制背景，不能相减当受控边际。

| 机制 | 实际改变 | 需要验证的事实 |
|---|---|---|
| PG-MDP | 依照静态标签旁路查询，并抑制该 load 的违例训练 | 标签是否泛化；省掉等待是否值得新增恢复；提示如何部署 |
| SSBench / MASCOT MDP | 改预测、置信与 producer 选择，沿本地执行路径同步 | 命中是否变成正确实例等待，是否只是改变重放/覆盖 |
| Oracle filter / wait | 用真值分别滤掉无 RAW 预测、选择精确 producer 实例 | 未覆盖路径、部分重叠、等待时机是否限制该条件模型 |
| SMB / Memory Renaming | 提前向 load 消费者提供 store 值 | 数据源实际就绪、实例寿命、应用时机、错误恢复与端口代价 |

原生 MemoryRenaming 只有学习、没有值注入时，145 点周期/退休数与 OFF 逐点相同。它不证明传值没有收益，只证明这份路径没有生效。查看配置或查表计数不够，必须找到实际应用和消费者。

## PG：同一论文在不同基线上的效果不同

原件：原始比较（本地归档：`experiments/pg-mdp-2026/pgmdp_comparison.json`）、后续分析（本地归档：`reports/pg-mdp-v2-perf-2026/analysis_and_exploration_zh.md`）、正式分层成绩（本地归档：`reports/pg-mdp-v2-perf-2026/evidence/formal_summary.json`）。百分数均为相对 IPC，表中“同容量”是对应 native control；55 点只是子集估计。

| 对照 | 范围 | 结果 | 含义 |
|---|---|---:|---|
| native1024 → PG1024 static22 | 55 | −0.064844% | 旁路约72.72%查询，MDP地址重放下降约24.71%，仍净回退 |
| native128 → PG128 static22 | 55 | +0.099716% | 同容量有益；但该PG128相对native1024为−0.116801% |
| PG1024 5% → 0%近依赖容忍 | 55 | 对OFF为−0.067492% | 标注违例减少，却没有改善总分 |
| native1024 → heal64 | 55 | −0.009343% | 修复大量重复违例，但也丢掉有益旁路 |
| native1024 → paper_static64 | 145 | +0.018059% | 微小净正值，尚非显著硬件收益 |
| native1024 → paper_static64_hot | 55 /145 | +0.003648% /−0.001356% | 子集转正仍可在全量转负 |

PG 在小表上的边际收益不能归为优于大表；改变 SSIT 大小还改变原生派生 SSID hash。要回答“PG 是否减轻 alias”，先看相同容量的有/无 PG，再看相对默认的损失与状态成本，不能跨容量混算。

论文永久旁路及违例不更新 predictor 有原文支持；本地的 warmup 标注、min100、字节范围匹配和 ROI 冻结是另行声明的适配。不能把“退化”直接认定成实现不忠实。原论文离线训练/opcode 提示的部署方式也不同于每个 checkpoint 的 host PC 集合。

## 为什么退化：三个能改变下一步的证据

**少数标注 PC 反复违例，但不是全部负贡献。** static22 的55点有5,194次标注PC去重违例，其中5,060次发生在首次之后（97.42%）；Top10 PC×切片贡献76.97%。然而零标注违例的28个切片仍贡献约22.35%的负 log。标注群体重复率、全部PC的正增量集中度、LSQ原始RAW次数是不同分母，不能互换。见分组贡献（本地归档：`reports/pg-mdp-v2-perf-2026/evidence/historical_contribution_groups.json`）及后续分析第3节。

| 代表点 | 原件揭示的区别 | 应改变的决定 |
|---|---|---|
| h264ref_sss/185055 | 若干PC预热近22/64/128匹配都为0，ROI近依赖约12.81%；扩大窗口无法预见新阶段 | phase shift，测试在线撤销/合法反馈；不能只扩窗 |
| omnetpp/18492 | 两PC预热近22=0、近64覆盖全部，且预热已违例；ROI重复失败 | 窗口/核几何错配，不能全归于未知阶段变化 |
| soplex_pds-50/9466 | 某PC warmup/ROI近22比例稳定约0.887%；永久旁路点收益+0.68228%，即使RAW增加 | 稀有真依赖的投机有价值，不能把风险全部清零 |
| xalancbmk/4478 | static22点回退−0.5473%，标注违例0 | 查执行/分支/cache时序与carry-in，不强行归于重复RAW |

**恢复学习与提升净收益不同。** heal64 让同55点 RAW 从21,003到20,867，但只保留原方案约8.79%的重放消除量；IPC仍−0.009343%。它反证了“只要消灭新增违例即可兑现全部收益”，同时保留了改进训练/覆盖的研究方向。论文之外的撤销策略要作为新机制审阅。

**同步范围与数据时机可比表大小更关键。** SSBench 的 strict L-S 对 astar 让 RAW25→0，却使 MDP replay5,877→389,047、点IPC−8.5411%；它等待所有更老 store 地址就绪，不能按容量不足解释。另一个纯XS候选在 milc ROI predictions=0仍+1.6229%，warmup有2次预测，提示 carry-in/轨迹分化。均见SSBench后续证据（本地归档：`experiments/ssbench-mdp-v2-perf-2026/findings.md`）。同名策略的不同等待阶段需要单独核对。

`paper_static64` 的145点性能/身份审计通过，但该轮用户≤24并发要求未满足（实际峰值26），delivery_checks（本地归档：`reports/pg-mdp-v2-perf-2026/evidence/delivery_checks.json`） 为 passed=false。成绩、正确性、资源交付与采纳分别判断。所有PG方案都未综合访问延迟、端口和频率，不能据+0.018059%直接迁移并启用RTL。

## Oracle：判断该继续优化哪条路径

原件：五档报告（本地归档：`reports/mdp-oracle-upperbound-2026/oracle_upperbound_report_zh.md`）、正式摘要（本地归档：`experiments/mdp-oracle-upperbound-2026/experiment_summary.json`）、架构判断（本地归档：`reports/mdp-oracle-upperbound-2026/architecture_decisions.json`）。固定同55点，相对原生StoreSet：

| 模型 | SPEC06变化 | 支持的判断 |
|---|---:|---|
| 关闭MDP等待 | −1.0950% | 原生MDP已有价值，不能直接删除 |
| 仅滤除无RAW时的预测 | −0.0057% | 大量保守预测不等于可观全局等待收益 |
| 精确producer、沿原生LSQ等待 | +0.1321% | 此核/窗口/模型内调度剩余空间小，保留专项赢家 |
| 上述调度加PRF/SQ提前传值 | +0.7115% | 提前传值比继续扩通用调度器更值得验证 |

SMB/wait边际为+0.5786%，wait/filter为+0.1378%，使用实测比值计算，百分比不相加。filter存在真RAW时仍可能保留错误producer预测，因此wait/filter同时改变实例选择、漏预测与等待效应，不能称为纯RAW恢复周期。

Oracle不覆盖所有路径；保留真实AGU/TLB/cache、LSQ同步阶段与原生VP反馈，真值覆盖按实际cohort逐点核对。旁路带宽理想化，残余RAW仍存在。因此这里是有条件的模型空间；不能把+0.1321%当作所有核的绝对上界，也不能把Oracle feed映射成可综合输入。它支持的决定是：当前profile不继续堆通用MDP复杂度，定向验证数据提前路径与成本。

## 实际 SMB：从“更早的值”到有限收益

原件：完整战报（本地归档：`reports/mdp-smb-breakthrough-2026/report_zh.md`）、SQ轮摘要（本地归档：`experiments/mdp-smb-breakthrough-2026/experiment_summary.json`）、PRF轮摘要（本地归档：`experiments/mdp-smb-breakthrough-2026/register_source/experiment_summary.json`）。

- 晚SQ dataReady、preissue应用的SMB：同55点−0.075003%。原生MR只有学习，145点零收益。
- 改为live ready源PRF或SQ、在入队/完成前应用：register2同55点+0.264438%，145点+0.223338%；register5高门槛145点+0.201495%。保留原生StoreSets负责MDP，将SMB解耦为另一条路径。
- register2→register5观测校验率99.8050%→99.9448%，退休覆盖5.7015%→4.2203%，净性能反降。准确率、覆盖与恢复成本必须同时评估。
- selective恢复变体发生真实FP调度panic，未取得55点成绩；默认完整年轻指令恢复的正确性不能转借给它。

PRF轮相对SQ轮还改变应用时机，属于联合改动。证据支持这组改动有益，**尚不能把全部+0.339696%的同55点边际分配给PRF数据源**。下一项因果实验应按source×timing分离，并检查VP反馈；不能用55点与145点成绩直接相减。

register2已知表/在途元数据/源ID约19.66KiB，真实TAGE查询延迟、RF端口、唤醒广播、早地址校验、时序与PPA未测。平均提前约7.36周期也不是独占关键路径节省。这个+0.22%候选仍需要实现成本敏感性，不能称为RTL净收益或完整rename mapping。

## RTL 迁移的具体落点

以下是后续候选设计与验收条件，尚无本例的MDP/SMB RTL性能结果。先固定真实RTL revision，读实际模块和接口，再填 `rtl_plan.json`；不按GEM5类名猜RTL对应结构。

| 方向 | 最小可实现落点 | 先核对/实验 |
|---|---|---|
| PG提示/查询旁路 | 若已有可承载提示的译码或元数据再复用；没有则单列ISA、工具链/标注或在线学习成本 | 标签在决策时可用；不把host PC map当0-bit硬件；valid-only若原生等价即drop |
| MDP容量/恢复 | 复用现有表与违例反馈，保留预测查询和正常RAW检测 | 比较同容量策略边际；实际清表/合并；ID寿命与失效；先用低成本候选验证 |
| SMB源PRF | 最小高置信producer映射，只读仍live且未退休producer源PRF；ready SQ可作已定义来源 | producer flush/退休/寄存器重用、ready与数据可读时刻、RF端口和广播；复制值与别名rename分别定义 |
| 验证与恢复 | 保留真实load翻译/权限/cache/异常及正常RAW，复用已验证完整恢复 | 预测值不提前绕过异常；不默认启用尚失败的selective恢复 |

Tier0针对实际支持路径覆盖：同地址/大小、较大store到较小load、偏移/部分重叠的拒绝、最近producer、整型扩展/FP boxing、producer退休/flush/PRF重用、错误预测恢复，以及不支持的atomic/LRSC/vector、跨页/未对齐/MMIO/异常回落。仅有表策略单测不足以证明整机恢复正确；需要实际DiffTest路径触发。

在进入昂贵RTL实现前，先决定最少的成本实验：合法时机的lookup/反馈多一拍会丢多少收益；每周期可应用次数/端口竞争的敏感性；晚SQ与早PRF在固定应用时机下的差异；VP反馈独立开关是否改收益。每项对应一个待判决定，已有证据足够时不重复。RTL随后按 [Tier0–3门禁](../rtl_migration.md) 重新证明，不复用GEM5成绩替代RTL结果。

本例内化的决策是：先证明实际生效，区分容量、覆盖、时机与恢复；计数改善却净收益不足时下钻两端并保留反例；有条件上界支持转向时验证更早的数据路径；最后用实际可实现成本检验这点收益能否保留。
