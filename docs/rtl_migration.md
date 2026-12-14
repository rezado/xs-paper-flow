# RTL 实现与证据门禁

通用决策循环和两种后端共用的 CI 优先验收规则见 [agent 入口](../prompts/ai_entrypoint.md)。本页只说明 `--target rtl` 的输入、证据格式和校验规则，适用于当前后端支持的子系统。阶段命令只消费原件并写回执；满足快筛条件后，由 agent 查找并启动目标仓库实际支持的正式 CI。

```bash
xs-paper-flow start --target rtl --paper '论文、原型或优化想法' --title 'RTL 优化' --id rtl-policy
xs-paper-flow schema rtl_plan
xs-paper-flow schema rtl_round
xs-paper-flow paper-stage --experiment experiments/rtl-policy/experiment.json freeze
```

建项生成 `experiment.json / rtl_plan.json / rtl_rounds.json / flow_config.json / ai_task.md`。模板通过 `spec` 只表示结构有效；实现前必须填写计划并通过 `freeze`。

## 契约与成本

`rtl_plan.mappings` 按真实目标契约，将来源机制分为 `direct / drop / rewrite`，引用源码和已有结果原件。已有 GEM5 实验作为只读来源；直接 RTL 想法也需明确假设与触发条件。

| contracts 键 | 核对内容 |
|---|---|
| coherence | 接口、协议、次序和可见结果的语义 |
| allocation | 结构及在飞状态的分配、失效、回收 |
| timing_ports | 输入可用时机、流水线、握手、延迟、带宽与仲裁 |
| metadata | 状态来源、所有者、生命周期及可复用性 |
| cost | 完整持久状态及复制数量、组合路径、端口、面积/频率预算 |

优先选择能保留获益动作的简单实现，不要求复刻模拟器数据结构。零新增状态不代表零组合逻辑或物理代价。收益、回退、状态及轮次预算在第一次 `freeze` 前依任务确定；模板数值只是待填写起点。

`freeze` 固定整个计划，包括测量身份、点集、profile、目标与预算。改变研究目标或比较身份应新建实验并引用旧结论。未知 PPA 明示未知，不能靠填 `cost_acceptable=true` 代替成本依据。

## 分层证据与阶段

| 阶段 | 消费的证据 |
|---|---|
| spec | 计划和轮次的字段/类型 |
| freeze | 固定 revision、机制映射、五类契约、范围、身份与预算 |
| gate1 | 当前轮假设/反证/最小 patch、制品哈希与成本；Tier 0 功能和 Tier 1 定向验证 |
| evaluate | Tier 2 固定收益/保护点，先通过官方/本地 baseline 对齐 |
| diagnose | 原始测量支持的解释与反例 |
| adapt | 复算各轮、封存历史，决定继续、CI 或停止，生成探索版 `rtl_report.md` |
| finalize | 正式达标或有界停止，独立审查后输出摘要、审计与 `rtl_report.md` |

Tier 0 的固定键为 `chisel_exhaustive / chisel_random / directory_sram / verilator_build / gsim_build / difftest / default_off_equivalence`，引用实际命令、配置覆盖和结果。按受支持子系统选择功能、存储、仲裁、生命周期与恢复边界；`directory_sram` 是现有字段名，证据应覆盖实际目标存储接口，不要求无关的 cache 条件。

Tier 1 的 `micro_gain_points / micro_guard_points` 分别覆盖预期收益与对抗/保护场景，全部正常到 `HIT GOOD TRAP`。定向程序证明机制和边界，不能代替应用成绩。

Tier 2 的 `fast_points` 包含冻结的收益/保护点，并属于正式范围。每点 `alignment` 保存 `official_log / local_log`；baseline 对 baseline 比较全部 PERF 帧时间戳、`(module, counter)` 多值集合及 ROB 分母，要求 0-cycle、0 指令偏差。候选允许改变执行轨迹。

Tier 3 在快筛收益、回退及成本达标后，使用获准的正式 CI。`tier3.scope` 必须等于 `official_scope`，完整覆盖 `official_points`；每点正常终止、零 DiffTest 错误。保留 CI run ID、源码 revision、工作流结论和原始产物，并让独立审查核对它们与 `tier3` 的对应关系。`ready_for_ci` 表示 agent 应启动正式 CI；CI 尚未完成时不得用本地测量填入 Tier 3 或宣称收益已验收。

## 身份、原件与评分

`Artifact` 为 `{"path": "相对实验目录或绝对路径", "sha256": "原件哈希"}`，消费时重验。每轮固定 `source_patch / binary / config`，测量中的制品哈希须对应当前轮。

`measurement_identity` 固定 baseline binary、RTL 配置、模拟器、REF、DRAMsim3 库/ini、checkpoint/profile、实际 seed、warmup/ROI、RAM 和终止口径。构建/运行命令及依赖哈希作为原件，审查它们与执行映射是否一致；不套用 GEM5 的固定 seed/窗口或同二进制要求。

微基准差异由 `micro_overrides` 冻结并覆盖正式身份。各轮保持同输入、环境和窗口，不混用微基准与正式成绩。

每条 sample 保存 id、两端实际 `cycles / instructions`、returncode、DiffTest 状态、termination 和日志。当前解析器支持单核 native PERF：唯一 `.rob.clock_cycle / .rob.commitInstr`、`Difftest enabled.`、完整终止标记，无错误标记。正式 `termination=instruction_limit`，恰好两帧 warmup/ROI；各帧退休指令与声明相差小于128，评分保留实际分母。

快筛用固定点集等权几何 CPI 比；正式范围按 `profile[id]={benchmark, weight}` 先求程序加权 CPI，再求程序加速比几何均值。weight 从原切片权重和 workload 指令长度得到，来源证据保存公式。缺点不能归一化冒充完整范围；`full_signoff` 只适用于声明的范围。

## 逐轮决定

- `iterate`：未达目标，且存在有反证条件的 `next_hypothesis`，追加最小实验。
- `ready_for_ci`：快筛及成本合格，等待正式证据。
- `gain`：同一候选正式覆盖、收益、护栏与成本合格。
- `stop_upper_bound`：有可复算的有范围上界证据，低于冻结目标；排除未触发与测量失效。
- `stop_budget`：冻结轮次耗尽，报告预算内未证实，不能宣称机制无效。

分析/消融直接写入现有 `diagnosis / ablation` 并引用原件，不要求额外的机制审阅文件。`adapt` 封存到 `rtl_history.json`；已决策轮的实现及 Tier 0–2 不可改写，当前轮可补 Tier 3、独立审查和解释。新增轮次使用新的 `flow --state`，避免跳过本轮校验。

`finalize` 拒绝 `iterate / ready_for_ci`；其余决定仍需独立审查。只有 CI 原件齐全并通过范围、身份、正确性和计分核验，才可报告正式性能收益；无法启动或完成 CI 时保留快筛结论并标记“待 CI”。保留反例和失败历史，缺数据/授权不当作上界证伪。所有结论保持 `agent_auto_accept=false`。
