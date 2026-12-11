# Clean-First PLRU：从 GEM5 线索到 RTL 原生收益

本例解释一次迁移如何在首版负收益和高硬件成本后继续收敛。2026-12-09 在 open27 只读核查，未重新运行任何仿真。数字与来源哈希见 [可复算证据快照](clean_first_plru.evidence.json)。本例的五点成绩和正式 CI 验收状态分开记录。

## 来源与证据边界

GEM5 PR `OpenXiangShan/GEM5#1440` 的评估 head 为 `e4d0ec3349f2c32b7008d408cee6c5b46dc3e1b4`。本地保存的 PR JSON 明示：`release_rrpv` 仅改变 write/eviction **插入**，命中保留基线行为；历史 SPEC 数字早于 release-hit 修正，不能当作当前 head 或 RTL 收益。

RTL 初始父仓库为 `3c75c53c90d86bcff671db46bfe981d3d2845c6f`，XSCache 为 `a041f0750e8aa2a831298977e3fac3fbdde7c93b`。主要只读原件：

- `/nfs/home/wujiabin/work/xs-env/XiangShan-wt-l2-release-l3-clean-first/docs/perf/l2-release-l3-clean-first.md` 及 `.planning/pr1440/`：契约审查、TrueLRU 实现、定向/应用结果与 PR 快照。
- `/nfs/home/wujiabin/.tmp/xs-l3-soft-clean-first-20261207/{summary.json,final-verification.json,report.md}`：四策略、五切片及微基准对照。
- `/nfs/home/wujiabin/.tmp/xs-l3-soft-plru-explore-20261208/{diagnosis.md,summary.json,control-audit.json,final-verification.json,sram-audit.json,unit-tests-controlled.log}`：Step 0、三候选消融、终态验收与硬件声明。
- `/nfs/home/wujiabin/work/xs-env/XiangShan-wt-l3-soft-plru-explore-20261208/`：第二轮代码和 `docs/perf/l3-soft-plru-explore.md`。

35 组 SPEC 数据中，本次直接验证 17 份日志哈希与两帧 native ROB 分母；另 18 组依据当时的终态汇总及独立验收回执。本机这 18 份同路径文件为早期短日志，与历史终态 SHA256 不同，不能拿来冒充原件。快照逐项标记 `local_raw / historical_receipt`，离线测试只证明保存分母的评分算术正确。历史回执记录第二轮新增 15/15 SPEC、15/15 微基准验收通过，20 组旧控制零重跑；Chisel 16/16 通过。

## 迁移前先淘汰无触发的 L2 机制

| GEM5 机制 | 香山实际契约 | 决定 |
|---|---|---|
| L2 `release_rrpv` 插入覆盖 | inclusive L2 中普通 L1 release 的行已经存在；Channel C meta 写要求 hit；tag 分配在 MSHR A 侧回填 | drop：普通 release 无新插入触发，不能机械加一个无效参数 |
| L3 oldest-clean victim | OpenLLC 已有 valid/dirty，可从 self directory 选择 clean；client directory 维持原 random | 可迁移 clean 优先意图，年龄表示应另审成本 |
| GEM5 TrueLRU 年龄表示 | RTL 原生 16 路 Tree-PLRU；TrueLRU 矩阵有显著 SRAM 增量 | rewrite：先证明语义和收益边界，再回到 RTL 原生结构 |

把 release 命中的优先级也改掉会重新引入 PR 已修复的行为差异，属于另一个研究假设。此次保留 L2，避免把 L2 与 L3 效果混在一起。

## 首版 L3 TrueLRU：功能成立，成本和 ROI 不成立

32 MB、16 路、4 bank、共 32,768 set。Tree-PLRU 每 set 15 bit，三角 TrueLRU 矩阵每 set 120 bit；替换状态由 60 KiB 增至 480 KiB，增量 `(120−15)×32768/8 = 420 KiB`，尚未含新增 clean 选择逻辑。未测物理面积、频率、功耗。

同 DefaultConfig、GSIM、DRAMsim3、DiffTest、seed0、8GB RAM、20M warmup + 20M ROI 的 `milc/5841`：

| 策略 | ROI 周期 / 实际退休指令 | 相对 PLRU CPI 提速 |
|---|---:|---:|
| PLRU | 19,083,461 / 19,999,991 | 基线 |
| 普通 TrueLRU | 18,982,611 / 19,999,987 | +0.531% |
| clean-first TrueLRU | 19,095,631 / 20,000,008 | −0.064% |

clean-first 相对普通 LRU 为 −0.592%。L3 demand miss 从 938,405 降至 904,880，仍未转成 ROI CPI 收益。把 warmup 计入会呈现约 6.8% 优势，掩盖真正 ROI 回退。

DRAMsim3 定向微基准展示双面性：64 条冷脏行与 12/20 条干净读热点得到 +7.30% / +9.69%；16 条热脏复用行穿插 32 条干净扫描则 −2.45%。均到 GOOD TRAP 并通过 DiffTest。功能正确和减少写回都不能单独证明应用层收益；此时应继续低成本重构，不能默认启用，也不应就此放弃 clean-first 方向。

## 第一轮重构：0-bit Tree-PLRU clean-first

`hard-cf-plru` 在既有 Tree-PLRU 上按 clean mask 遍历，复用 valid/dirty，invalid 优先，全脏回退普通 PLRU。每 set 保持原 15 bit；新增 SRAM/持久寄存器为 0，增加组合选择逻辑。初始功能验证之外，SRAM 声明审计对照 421 个模块，声明和端口相同；这不能推导物理时序零影响。

五个程序各一个 checkpoint，固定 PLRU 对照，非加权几何 CPI 提速：

| 策略 | milc/5841 | GemsFDTD/43464 | bwaves/13153 | omnetpp/18492 | mcf/6753 | 几何均值 |
|---|---:|---:|---:|---:|---:|---:|
| hard-cf-lru，+420 KiB | −0.064% | +14.794% | +5.112% | +6.490% | +2.412% | +5.631% |
| hard-cf-plru，0 bit | −0.381% | +14.377% | +4.871% | +5.865% | +0.360% | +4.889% |
| d12 + protectStash，0 bit | −0.504% | +9.354% | +4.695% | +6.054% | +0.300% | +3.915% |

这证明 0-bit 路线已有局部净收益，也暴露 milc 回退和 mcf 与 TrueLRU 的差距。不能用昂贵 TrueLRU 的成绩代替便宜版本，或把五点成绩称为 SPEC06 套件成绩。

## Step 0：不启动新仿真，先区分机制假设

`mcf/6753` 的 LRU/PLRU clean-first ROI 写回都为零，demand miss 却为 665,936 / 762,473，DRAM 读为 665,973 / 762,532；单纯“减少脏写回”解释不了约 2.05 个百分点差距。源码显示两者 demand hit/refill 的更新时机一致，应检查年龄表示。

离线反例：touch way 0..15 后，clean 只有 0 和 8。clean-mask victim 原为 0；touch dirty way 1 会翻转共享祖先，使 victim 变成 8。TrueLRU 中第三条 dirty 路 touch 不改变 clean 0/8 的相对次序。这证实共享树存在表示干扰；没有逐请求轨迹，不能声称已量化它在 mcf 实际执行中的因果份额。

`milc/5841` 从 PLRU 到 hard-CF-PLRU：写回 377,955→313,519，读行 1,145,388→1,055,854，miss 938,405→903,856，流量改善；但 stash useless 469→6,828，stash consumed 206,838→145,571，L2 WBFull 660,568→768,036，ROI 仍慢。形成两个可正交检验的假设：clean-first 提前踢掉 stash；WBFull refill 的 MRU promotion 干扰 clean 热路的共享祖先。

旧 `d12+stash` 不是完整消融。GemsFDTD 写回从 hard 的 2,612 升到 70,211，但不能把联合变化全归因于单一开关。下一轮先固定 stash 分离 d12/d15，再固定 d16 检验年龄更新。

## 最小修复与受控消融

`protectStash` 只把候选优先限制到 non-stash clean，有则选之，否则仍回退任意 clean；不会在存在 clean 时授权 dirty victim。`no-wb-touch` 仅针对 self directory 的 WriteBackFull refill，把下一年龄状态选为旧树；保留原 `replacerWen`、SRAM 写口和 `io.read.ready` 仲裁。因此测的是年龄改变，避免把吞吐改变混入。其他 refill/demand hit 与 client random 不变。两项均 0 新 SRAM bit、0 新持久寄存器，默认开关关闭。

| 变体 | 作用 | 五点几何收益 |
|---|---|---:|
| cf-plru-ps | d16 + stash，隔离 stash 保护 | +5.174% |
| soft-cf-plru-d15-ps | 固定 stash，仅改 d15 | +4.869% |
| cf-plru-ps-no-wb-touch | 固定 d16+stash，仅改 WBFull 年龄 | **+5.763%** |

最佳组合相对 hard 的几何加速 +0.833%，也在五点几何均值上超过 +420 KiB TrueLRU 的 +5.631%。逐点为 milc **+3.734%**、GemsFDTD +13.485%、bwaves +5.674%、omnetpp +5.860%、mcf +0.485%。它没有逐点超越 TrueLRU 或 hard，mcf 仍远未收回 TrueLRU 差距。

固定 d16+stash，跳过 WBFull touch 使 milc CPI 加速 +4.156%，L1 miss stall 13,562,227→12,779,794；写回 313,529→313,493 基本不变，miss 906,329→915,895 反增。结果支持年龄轨迹/请求关键性方向，反证“只要 miss 总数下降就会提速”的解释。纯 stash 保护仍使 milc −0.406%，不能把新组合的收益全归给 stash。

保留反例：GemsFDTD、omnetpp 略逊于 hard；dirty-reuse 微基准 71,311 对 PLRU 68,342 周期，回退 **4.163%**。all-dirty 的 victim 仍是 PLRU，但跳过 WBFull 更新可能改变重复 victim 和公平性；不能据此声称“赢家全吃、输家零伤”。

## 官方 CI 与 0-cycle 对齐：核实到哪里，结论止于哪里

已检查本地准备 0.3c CI 的真实提交：

| 候选 | 父仓库提交 | XSCache 提交 |
|---|---|---|
| hard-cf-plru | `f228e952fafbd0624f81c1585edd1dbe1121325c` | `51406794392be244801efc344b0f5e2f49523683` |
| cf-plru-ps-no-wb-touch | `e0fefe501ee2067ff48e3939db77d41447cfc26d` | `8d25659ff8f0d21174846eb2ebab7821e60de910` |

这两份隔离实验提交的 message 与 diff 确实在 DefaultConfig 启用相应候选用于 0.3c；它们不代表公共默认已变更，也不能代替 CI 已运行或已完成的回执。

用户背景指出 hard 版取得官方 0.3c 正收益、改进版推进官方对照且有 0-cycle 对齐。本次 open27 的 `/nfs/home/cirunner/perf-report` 不存在，其他已检查的本地材料未找到正式成绩和对齐原件。故快照将 official_gain 保持 `null`，`baseline_alignment_verified=false`（本次未验证，非宣称实际不一致），不虚构收益数字、CI 状态或 bit-exact 通过。

后续获得原件后，应固定 baseline/候选 source、binary、配置、REF、DRAMsim3、profile/checkpoint、seed、RAM、warmup/ROI 与终止口径，先对每个 Tier 2 baseline 比较全部 native 帧时间戳/计数器多值集合到 **0 cycle、0 指令偏差**。再用完整 0.3c population 和原始权重验证收益及回退分布。新的 [RTL 门禁](../rtl_migration.md) 将此过程落实为可执行校验；本历史五点数据不会被伪装为它的已通过输入。

可复用的链条是：GEM5 线索 → 契约淘汰无触发 L2 → 首版 TrueLRU 暴露成本与回退 → RTL 原生 0-bit 树重构 → Step 0 与正交消融 → 0-bit 组合取得明确局部收益 → 官方口径对齐与完整覆盖验收。最后一步没有原件时保持待验收；“持续探索”也必须保留反例、受预算约束并诚实界定证据。

## 2026-12-11 后续证据与下一步

本节引用新增的 [followup 分析](../../experiments/rtl-l3-clean-plru-followup-20261211/analysis.json)、[运行身份](../../experiments/rtl-l3-clean-plru-followup-20261211/evidence/runtime-identity.json)及[该任务发现](../../experiments/rtl-l3-clean-plru-followup-20261211/findings.md)，不改写上文12月9日快照的未验证状态。本轮只读这些归档产物，未重跑或重新逐项验收145份raw。

followup分析记录145/145两帧完整、DiffTest通过；原profile总分+1.109513%，19点改善、10点回退、116点不变，仍有4个程序回退。它同时明示 `different_seeds=145`：这是对应两组CI运行的观测，不能称为同seed受控消融，也不能据此宣称本地/官方baseline已通过0-cycle对齐。

`soplex/12322` 点回退−1.208320%，stash useless已为0仍慢；分支误预测与执行停顿增加。`gcc/expr4993` 的demand miss与L3 stall均增。因此下一轮不能只“消除useless stash”，也不能把所有尾部合并成一个写回原因。先复用native计数，必要时补victim/dirty分区与WBFull年龄事件的只读观测，完成观测中立验收，再做同seed最小消融。该任务正在推进的探针/构建状态以任务自身记录为准，不当作新候选已取得收益。

可供新agent复用的决定步骤见 [机制深挖流程](../../prompts/ai_entrypoint.md)：看范围内净收益，同时保留反例；区分年龄表示、更新内容与仲裁/吞吐；源契约不成立就drop，成本不成立就重写；官方成绩、同seed机制验证和默认启用分别判断。另一类“计数改善仍不快”的分析见 [MDP案例](mdp.md)。
