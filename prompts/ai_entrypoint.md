# 论文与优化想法的通用流程

适用于 GEM5 探索和 XiangShan RTL 实现。用户提供论文、链接或想法，以及目标/约束；agent 补齐环境与实验参数。只执行当前任务授权的工作；被分配子任务时不自行扩展为完整实验。

新建实验：

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title '优化研究' --id my-paper
# RTL 实现加 --target rtl
```

已有实验先读其 `experiment.json`、规格、结果与进度，复用有效原件。建项只写模板，不构建或仿真。字段、环境和命令详见 [运行说明](../docs/usage.md)；RTL 证据格式按需读 [RTL 指南](../docs/rtl_migration.md)。

## 工作循环

1. **理解与定义。** 核对可得的一手资料和实际目标实现，区分论文行为、本地适配与未知。明确触发条件、输入可用时机、实际消费者、更新/恢复方式。固定 baseline、直接 control、candidate，以及比较范围、收益目标、回退护栏和成本/实验预算。只使用实际存在的指标。
2. **实现与测量。** 按当前 Git/worktree 规则选择 checkout，做最小可关闭改动；先验证正确性、OFF 等价与机制实际生效，再使用执行后端的分层评测。冻结源码、构建、配置、输入/profile、实际 seed 与窗口，保留原件和真实周期/退休指令分母。GEM5 补齐 `build_info.json`、variants、配置差异与观察计数器后推进；RTL 先完成契约/成本预审。
3. **解释与决定。** 检查净效果、加权正负贡献和成本，按需从程序/切片下钻到 PC 或动态事件。写出“观察 → 竞争解释 → 最小实验 → 预期变化 → 反证 → 保护点”。有下一项能改变决定的实验才继续；目标已满足则审计交付，预算耗尽或证据不足则说明边界。

上述内容直接写入现有规格、诊断/轮次产物或实验记录，不强制另建计划、机制审阅或交接文件。新候选使用独立身份和新的 flow state，保留旧测量。

## 按结果选择下一步

| 现象 | 应先检查 |
|---|---|
| 无效果或路径未触发 | 功能是否到达真实消费者；区分未生效与有效但不关键 |
| 原论文与本地结果不同 | 实现语义、目标结构、输入/profile、测量窗口与模型假设 |
| 局部指标改善而净性能变差 | 正负贡献抵消、覆盖/时机/恢复、资源竞争及预热状态影响 |
| 有收益但成本偏高 | 能否用原生结构保留获益动作；新增状态、延迟、端口与频率影响 |
| 正确性或测量失败 | 先修复证据链；失败结果留档，不进入正式成绩 |

总计数与相关性不能直接换成可省周期；TEA/DIP 保留各自分母。只有实际隔离了一个因素才能分配其独立贡献。缺证据时先复用原件和工具，只补能区分解释的最小观测，并验证执行中立与统计语义。Oracle、额外探针、更多消融和完整套件按待判问题选择，不是每项研究的固定步骤。

## 执行与交付

GEM5 证据阶段为 `spec → freeze → gate1 → evaluate → diagnose → finalize`。`diagnose` 生成测量证据，解释和下一轮修改由 agent 完成；不再为汇集相同诊断单设必经阶段。RTL 额外使用 `adapt` 决定迭代、CI 或停止，格式及门禁见 RTL 指南。

两种后端的**最终性能验收都默认优先启动目标仓库已有的正式 CI**。本地测量用于功能检查、机制验证、快筛和定位问题；候选满足快筛条件且源码/配置/范围已冻结后，先查明该仓库实际支持的 CI 入口及其参数，再用同一正式范围和配置提交 baseline 与 candidate 测量。不要把本地或 SSH 计算节点上的结果标成 CI 结果。记录 CI run ID、源码 revision、工作流、结论和原始产物，并按冻结的点集、profile、正确性及计分契约复核。

目标仓库没有可覆盖该范围的正式 CI、revision 无法由 CI 获取、CI 运行失败或原始产物不完整时，保留本地诊断结果并将最终性能验收标为“待 CI”；不要用本地全量运行替代，也不要宣称正式收益已验收。只在 CI 原件到齐后完成最终验收。阶段 CLI 负责校验和报告，不代替 agent 选择或启动目标仓库的 CI。

因此，CI 尚未完成时不要让 GEM5 的 `flow` 自动走到 `finalize`：逐阶段运行到 `diagnose`，启动 CI 并把 CI 原始点数据并入正式账本后再执行 `finalize`。RTL 在 `adapt` 返回 `ready_for_ci` 后启动 CI，填入带原始产物的 `tier3` 并完成独立审查，再执行 `finalize`。CI 未就绪时保留当前阶段和“待 CI”结论。

```bash
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json
# GEM5 离线报告
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
```

`flow` 会连续执行完整配置；仅在最终所需 CI 原件已到齐时运行。等待 CI 时用 `paper-stage` 单步推进。

执行参数采用目标后端的契约；GEM5 的固定窗口、seed、漏斗不能套给 RTL。子集与完整范围、正确性与性能、逻辑状态与物理 PPA 分别报告。未测项保留 null，`agent_auto_accept=false`；既有授权范围和节点/资源限制始终有效。历史数据库默认关闭。

迁移 RTL 时，从已支持的获益机制出发，对真实目标的触发、协议、时序/端口、元数据和成本作 `direct / drop / rewrite` 判断。复用现有诊断及原件填写 `rtl_plan.json`；模拟器理想输入和数据结构不直接视为硬件实现。重新验证实现后的净收益。

执行与工作区约束：

- 写入前核对 Git root、status 和 worktree；当前 checkout 可安全使用时继续使用，保留已有改动，不自动 stash、搬移或丢弃。
- 临时文件放 ~/.tmp。禁止在 node033/node035 调度 GEM5、RTL、NEMU 等仿真。
- 仅命令行访问互联网外网时以 proxychains 为实际命令前缀；不要写入脚本或提交到远端仓库的内容。

## 按需分工

一个 agent 可完成整个循环；`agent` 命令使用同一份说明，并以角色限制子任务和权限：

| 角色 | 职责 |
|---|---|
| paper_analyst | 只读核对论文/目标契约，返回规格依据与可证伪假设 |
| gem5_implementer / rtl_implementer | 按指定规格实施最小改动并验证，保留无关工作 |
| perf_diagnostician | 只读分析真实证据，返回竞争解释与下一项实验 |
| independent_auditor | 只读独立复算身份、正确性、覆盖/权重、成绩与限制 |

角色返回 Task context 要求的结果和证据；不因通用流程描述其他阶段而启动额外工作。
