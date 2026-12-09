# GEM5 → XiangShan RTL 迁移与迭代

入口沿用现有 `start / init-paper / paper-stage / flow`。`--target gem5`（默认）执行既有 GEM5 链路；`--target rtl` 生成 RTL 迁移计划与证据门禁。RTL 各阶段只读消费本地原件，写回本实验回执，不编译、不启动仿真、不提交 CI。实际执行使用项目获准的 Chisel、Verilator/GSIM、DiffTest、DRAMsim3 与 CI 工具链，服从用户当前授权。

```bash
xs-paper-flow start --target rtl --paper 'GEM5 原型或 PR 线索' \
  --title 'RTL 原生优化' --id rtl-policy --goal '低开销获得明确 RTL 收益'
xs-paper-flow schema rtl_plan
xs-paper-flow schema rtl_round
xs-paper-flow validate rtl_plan experiments/rtl-policy/rtl_plan.json
xs-paper-flow paper-stage --experiment experiments/rtl-policy/experiment.json freeze
```

生成 `experiment.json`、`rtl_plan.json`、`rtl_rounds.json`、`flow_config.json`、`ai_task.md`。模板可以通过结构校验；空结论、空证据、未知代价不能通过实现准入。角色手册见 [rtl_implementer](../prompts/rtl_implementer.md)，完整证据范式见 [Clean-First PLRU](examples/clean_first_plru.md)。RTL 不使用 GEM5 的 `eval_ledger`、29/55/145 默认漏斗或同二进制比较要求，也不交给 GEM5 `report-pack` 解析。

## 写 RTL 前的 Contract & Cost Pre-Audit

`rtl_plan.json` 的每个 mapping 填写 GEM5 触发条件、真实 RTL 条件、来源定位及 `direct / drop / rewrite` 决定。`contracts` 必须覆盖：

| 键 | 审查内容与应有证据 |
|---|---|
| coherence | A/C 或 CHI 通道、opcode、命中/回填、所有权与有效性变化；不能按名称类比 |
| allocation | inclusive/non-inclusive、分配位置和触发事件；普通 release 是否真的新插入 |
| timing_ports | stage/ready/valid、SRAM 读写延迟及端口、写使能/仲裁、吞吐是否改变 |
| metadata | 哪些 valid/dirty/prefetch/stash/年龄状态可直接复用；是否存在可观测触发 |
| cost | bits/set × sets × banks 的完整持久状态；组合路径、扇出、端口和面积/频率预算；物理 PPA 缺测要明示 |

先比较已有数据结构上的 0-bit masking / 更新逻辑与昂贵原型，保留可控 Config/YAML 开关，验证前默认关闭。不强求 GEM5 逐拍或逐数据结构一致；改变协议含义必须重新立假设。真实 RTL 收益和合理成本优先。

`freeze` 审核以上内容并冻结完整计划哈希。首次通过后才编辑 RTL；同实验禁止更改快筛点、收益目标、代价预算或轮次上限。确需更改比较身份或研究目标时新建实验并引用旧结论，不能借此抹掉失败历史。

## 分层验证与七阶段映射

| 阶段 | RTL 消费证据及拒绝条件 |
|---|---|
| spec | `rtl_plan / rtl_round` 严格字段/类型校验；不代表语义审计完成 |
| freeze | GEM5/RTL 固定 revision、机制分类、五类架构审查、身份、范围与预算均有实际证据 |
| gate1 | 当前轮假设/反证/最小 patch、binary/config 哈希与成本审阅；Tier 0 所有检查通过；Tier 1 收益和对抗集合完整 |
| evaluate | 重验 Tier 0/1；Tier 2 所有快筛点先通过官方/本地 baseline 0-cycle 全帧对齐，再复算候选 CPI |
| diagnose | 重算固定快筛，要求有来源的机制诊断，不能只有“性能变差” |
| adapt | 重验每轮、保留失败消融，输出明确迭代/CI/止损决定；封存已决策轮次 |
| finalize | 仅正式达标或严格止损可关闭；要求独立审查证据，输出摘要、审计与 `rtl_report.md` |

Tier 0 的 `tier0` 固定键为 `chisel_exhaustive / chisel_random / directory_sram / verilator_build / gsim_build / difftest / default_off_equivalence`。回执的 evidence 应指向实际执行命令、配置覆盖矩阵和结果。覆盖受支持配置下 invalid、全脏、全 clean、受限 mask、hit/refill、复位、连续 SRAM 读写与仲裁边界；随机软件 oracle 不能替代真实 Directory/SRAM 测试。

Tier 1 固定 `micro_gain_points` 和 `micro_guard_points`，使用 DRAMsim3，全部到 `HIT GOOD TRAP`。收益输入示例为“冷脏 + 热干净读”，对抗输入为“热脏复用 + 干净扫描”，另保留全脏公平性与无关机制保护点。允许保留测得的负例用于诊断，不能隐去或把短程序收益升级为 SPEC 收益。

Tier 2 的 `fast_points` 必须包含 `gain_points / guard_points`，并属于正式范围。`alignment` 对每个快筛点保存 `official_log / local_log` 两个原始 baseline 日志。程序比较全部 PERF 帧的时间戳及 `(module, counter)` 多值集合，同时核对 native ROB 周期和退休指令；重复打印同名计数不能覆盖。相差一个 cycle 也拒绝推进。对齐比较 baseline 对 baseline，候选允许改变执行轨迹。未经对齐的旧五点历史只可作背景，不能伪造本门禁通过。

Tier 3 在 Tier 2 达标、成本合规后才具备建议推进资格。CI 提交需要用户授权，工具不会代为触发。`tier3.scope` 必须为冻结的 `official_scope`，样本必须恰好覆盖 `official_points`，所有日志完整、原始分母一致、正常终止且零 DiffTest 异常。逐点回退护栏也应用于正式结果。

## 证据格式与评分

每个 `Artifact` 为 `{"path": "原件相对实验目录或绝对路径", "sha256": "实际 SHA256"}`。所有被消费原件均重验哈希；不得用空字符串或编造回执补齐。基线与旧实验只读。`source_patch / binary / config` 在各轮显式固定，测量中的 `binary_sha256 / config_sha256` 必须对应当前候选制品。

`measurement_identity` 固定 baseline binary、RTL 配置、模拟器版本、DiffTest REF、DRAMsim3 库及 ini、checkpoint/profile、实际 seed、warmup、ROI、RAM、终止口径；这些值建议使用文件哈希或内容摘要。warmup/ROI 为十进制指令数字符串，正式 `termination=instruction_limit`（两帧 warmup/ROI），微基准 sample 为 `GOOD TRAP`。构建、运行命令和依赖哈希作为审阅原件，独立审查者核对它们与实际运行映射一致。不同物理二进制可比较；共享输入和环境必须一致。不要套用 GEM5 的 seed1，案例 RTL 使用 seed0。

`micro_overrides` 冻结微基准与正式配置的实际差异，合并到 measurement_identity 后必须恰好等于 Tier 1 identity。例如本案例微基准 RAM=256MB、无预热，正式切片 RAM=8GB、20M+20M；镜像/profile 包、RAM、warmup/ROI 和终止口径据实覆盖，其他参数复用。各轮对同一微基准保持该身份，不把不同内存模型或窗口混比。

每条 measurement 的 `samples` 保存 id、baseline/候选 `cycles / instructions`、`returncode=0`、`difftest_failures=0`、termination 及两份日志。门禁从最后一帧的唯一 `.rob.clock_cycle / .rob.commitInstr` 复算 CPI，核对 `Difftest enabled.`、错误标记、终止标记及帧完整性；各帧退休指令须在声明窗口的 128 指令以内，保留实际退休组边界分母。当前消费者支持本案例的单核 native PERF 格式；其他格式需先做有原件的解析适配，不可把计数缺失填零。

快筛采用固定点集的非加权几何均值 `100×(exp(mean(log(CPI_off/CPI_on)))-1)`。正式范围使用 `profile[id] = {benchmark, weight}`，先按 benchmark 求加权 CPI 总和，再取 benchmark 加速比的几何均值。`weight` 是冻结 profile 的有效指令系数：从原切片权重与 workload 指令长度得到，跨 workload 时纳入长度占比，并在 profile 来源审查中记录公式。不能用候选结果重新选点、重配权重，不能把缺失切片归一化成全量成绩。0.3c 只签核其声明范围；`full_signoff=true` 表示该范围完整验收，不能声称 1.0cov。

## Iterate-Until-Gain

每轮先做 Step 0：量化赢家和退化点 → 对照 miss/writeback/DRAM 读写、等待/阻塞及真实 RTL 状态更新事件 → 提出可证伪假设 → 设计单一最小改动 → 在固定点集做正交消融 → 判定。累计 off 基线不变；直接消融关系写入 `ablation` 并引用两组原件。missing counter 保持未知；聚合计数相关性不能证明具体请求因果。

默认生成的门槛为净收益至少 **0.5%**、快筛/正式最差点回退不超过 **2%**、新增状态 **0 bit**、最多 **4 轮**，均是待研究者在第一次 freeze 前制定的实验预算，不是对所有研究适用的性能承诺。`cost_acceptable=true` 必须有成本审阅原件支撑，还要判定组合路径、频率及面积预算是否可接受；0 bit 仅指新增持久存储。

| 决定 | 条件及后续动作 |
|---|---|
| iterate | 弱收益、负收益、超成本或正式 CI 失败；必须填写有反证条件的 `next_hypothesis`，追加新轮 |
| ready_for_ci | 固定快筛净收益、逐点护栏、状态预算都满足；仍需授权及正式原件，不能 finalize 成功 |
| gain | 同一合格候选正式覆盖完整、加权净收益与护栏通过；独立审查后交付 |
| stop_upper_bound | 有可复算 oracle/理想化干预证据，证明该机制可达收益上界低于冻结目标；诊断须排除未触发/错误口径/工具失真 |
| stop_budget | 已达到冻结的最大轮数，且每轮都有完整快筛/诊断/消融证据；报告“预算内未证实”，不能宣称机制无效 |

首版机械移植失败或面积太大不构成路线终止理由；存在解释未明的赢家或可检验低成本替代时，应继续机制诊断。反复失败但没有新证据也不能盲试。没有数据、编译失败或缺授权属于阻塞，不能伪装成上界证伪或收益达成。

可逐阶段执行，也可运行生成的七阶段 flow。新增轮次用新的状态文件，防止断点恢复跳过上一轮已完成阶段：

```bash
xs-paper-flow flow --config experiments/rtl-policy/flow_config.json \
  --state experiments/rtl-policy/round-2-state.json
```

`rtl_history.json` 封存已决策轮次；已封存的实现和 Tier 0–2 测量不可覆盖。当前轮可补齐 Tier 3、独立审查及随之新增的诊断、消融说明和下一假设；已有正式测量不可改写。追加下一轮后，旧轮整份记录固定。最终 `experiment_summary.json / audit_verdict.json / rtl_report.md` 区分收益达成、预算止损、机制证伪、覆盖范围和物理 PPA 限制，始终 `agent_auto_accept=false`。
