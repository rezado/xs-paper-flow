# Findings

2026-12-11：已读取 xs-paper-flow README、prompts/rtl_implementer.md、docs/rtl_migration.md 和 rtl_migration.py。RTL 各阶段消费原件，freeze 必须先于 RTL 编辑；快筛前需 baseline 全 PERF 帧时间戳与 native 多值集合 0-cycle 对齐。不存在可直接续写的旧 rtl_plan/rtl_rounds，已建立引用旧报告的新 RTL 实验。

旧探索的三开关真实语义：clean mask 优先 valid 且 !dirty；protectStash 在有 non-stash clean 时收窄候选；skipWriteBackTouch 对所有 self-directory WriteBackFull refill 写回旧树值，但保留 replacerWen 和 read.ready 仲裁。client directory 仍 random。已知旧 d12/d15 阈值和 stash 保护不是无损方案，避免无机制依据重复扫描。

主要历史失败：milc/5841 hard -0.381%，现有 no-WB-touch 修复该点；GemsFDTD 部分损失；dirty-reuse 微基准仍 -4.163%；hard 的 soplex/12322 -0.802%，程序 -0.206%，leslie3d -0.075%。新一轮先核验 followup 的同一 population，再决定最小修改。

已完成 followup 的 145/145 日志验收：总分 +1.109512835%，相对 hard 额外 +0.118039487%；19 点提升、10 点回退、116 不变。程序回退为 soplex -0.296985%、gcc -0.024986%、xalancbmk -0.006717%、zeusmp -0.000507%；leslie3d 已转正 +0.192207%，不能继续以旧版本负例代表当前状态。soplex/12322 恶化到 -1.208320%，stash useless 变成 0 仍回退，须拒绝“消除 useless 即修复”的解释。

补充 native：soplex/12322 baseline/hard/current 的 br_mis_pred 为 182727/185483/187434，exec_stall_cycle 为 4544629/4579954/4621842；hard 的 mem_stall_anyload 反下降。当前回退至少包含更多执行/误预测现象，不能只按 miss 或写回总量归因。gcc/expr4993 current 的 demand miss 与 L3 miss stall 同增；应保留不同回退机制。

ROB 源码语义已确认：br_mis_pred 统计 in.redirect.valid && isMisPred，branch_jump 为 branch/jump WB 个数，并非退休分支总数；禁止将两者相除宣称退休分支准确率。observer 的 clean-victim override 数可由 override - (original_dirty - all_dirty_alloc_bin) 精确导出，区分 stash 保护对原本 clean PLRU victim 的干预，不额外增加硬件计数。

已新采封存CI binary的10个微基准，GOOD TRAP/exit0/实际DiffTest全部通过，结果与历史终态一致。native微基准的ROB周期和指令含终止边界，与CLI footer差6周期/1指令（dirty-reuse：68348/3456 vs CLI68342/3455）；后续评分固定使用native实际分母，footer只核对终态。

源码确认单核L3为exclusive/victim cache，直接CPU demand miss不普遍分配self cache；refill包括WB、clean release、stash与replace snoop，不能照inclusive cache假设按demand/release随意门控。WB hit/invalid/all-dirty细分已在只读observer中，等待实测后再决定限定年龄抑制或PLRU年龄窗口。

已保存reference-micro-native-summary.json，独立从关闭微基准提取实际ROB分母及L3各bank计数。该摘要仍是现有版本off/control的证据，不是新候选成绩；已知微基准无stash事件，可用于隔离stash保护因素。

新同seed hard-CF微基准消融：dirty-reuse hard与当前control的完整PERF帧时戳和全部native多值集合完全一致（71317周期/3456指令），且stash事件为0。由此本微基准的回退不是由后加的WB年龄抑制或stash保护引起，指向hard clean-first本身；该反证不能外推为应用中H2无效。hard clean-pressure为40595、20版本64336、cache-conflicts68327周期，均GOOD TRAP/exit0；coremark仍在运行，未提前宣称5/5完成。hard binary SHA0f6d15a3a71c97af88bb004e1bb716d06cb3dea83ca1fe19a612fadb39cb67c5。observe-off GSIM已08:43:37UTC完成，control继续编译。

两套observer GSIM构建均成功，10/10 observer微基准全部关闭GOOD TRAP且全旧native/帧时戳严格等价；真实非零bin删除负例已拒绝。10个应用observer已08:55:42UTC全部启动。微基准每日志新增约25.6KB；诊断功能-state15360bit，计数打开不是最终候选配置。round1将观察关闭，默认控制新开关false。

round1实际CHIRRTL结构复核：四个self SubDirectory的state声明和SRAM子模块实例完全相同，四个client SubDirectory原文SHA完全相同；新候选self仅多1行组合逻辑。抽取模块与检查结果已存evidence/round1-generated-directory及round1-generated-state-review.json。只能证明此范围逻辑状态0增量，不能等同物理时序/PPA通过。
