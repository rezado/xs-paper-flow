# 可移植研究流程

## 基线先定位、后冻结

新建实验后，在真实目标仓库的 checkout 上执行：

```bash
xs-paper-flow start --paper paper.pdf --id study
xs-paper-flow baseline --experiment experiments/study/experiment.json --repository ../target-repo
```

工具查询远端 HEAD 指向的分支（不假定 main/master/xs-dev），fetch 该分支，并将实际 revision 放入实验的 baseline_receipt.json。不会 checkout、rebase 或 reset 用户已有代码。多个远端时可传 --remote，非默认主线时可传 --ref。同一个实验的回执不可被最新主线悄悄替换；升级主线另建实验。默认 base 以该回执为准，构建器单独运行而没有传 --base 时也会解析最新远端主线。构建前使用独立 linked worktree，构建时把已冻结的 SHA 作为 --base 参数。

原始 OFF ledger 必须来自冻结主线，候选 build_info 必须声明相同 base_git_sha。后续 freeze 校验二者并记录输入指纹。如果用户明确导入历史 ledger，可设 baseline_policy=explicit_ledger；这是兼容路径而不是新研究默认。RTL 计划中同样按实际目标 revision 明确冻结。

## 本地环境

创建不提交的 env.json 或设置进程环境变量。下面是示例，不包含实际基础设施的地址：

```json
{
  "XS_WORK_ROOT": "../",
  "XS_RUNTIME_DIR": ".tmp/runtime",
  "XS_CHECKPOINT_ARCHIVE": "local/checkpoints",
  "XS_PROFILE": "local/profile.json",
  "XS_RESTORER": "local/restorer.bin",
  "XS_DATASET": "local/dataset.json",
  "XS_NODES": [],
  "XS_FORBIDDEN_NODES": [],
  "XS_MAX_JOBS": 64,
  "XS_MAX_NODE_JOBS": 24,
  "XS_MAX_CPU_BUSY": 0.7,
  "XS_MIN_AVAILABLE_GIB": 100
}
```

节点必须经用户/管理员批准。允许列表默认空，禁止列表优先，不会自动探测或猜测实际集群。命令、配置与证据所需的运行时路径可以解析为绝对路径，但**仓库代码与新实验模板不存在预设的个人目录**。运行时路径随机器设置而变；原始历史证据中记录的路径保持原样，不应视为配置。REF、构建回执、config_script 等仍应按实际 GEM5 工具链填写。

## 通用 Dataset / Evaluation Profile

冻结的 profile 文件用 workload 作为键，点的权重来自 profile。新 profile 应显式给出 benchmark、suite、insts、points（旧归档允许传统命名）。例如：

```json
{
  "custom_input": {"benchmark": "custom-benchmark", "suite": "research", "insts": 1000000, "points": {"short": 0.7, "long": 0.3}}
}
```

dataset 顶层可配置以下字段（points 中仍保留 id、workload、benchmark、suite、weight、instructions、baseline_cpi、seconds 等字段；可增加 checkpoint 路径）：

```json
{
  "profile": "local/profile.json",
  "suite_name": "Custom workloads",
  "measurement": {"seed": 1, "warmup_instructions": 1000000, "roi_instructions": 5000000},
  "selection": {
    "sensitive_points": ["custom_input/short"],
    "guard_points": ["custom_input/long"]
  },
  "screening": {"tier1_loss": -0.002, "tier2_loss": 0.0}
}
```

默认选择每个 benchmark 代表点，再覆盖每个 workload，最后完成全部点。可选 first_wave_budget / second_wave_budget 扩大各层；预算不能排除已声明的代表点、敏感点、保护点。未知的策略字段报错。优先选用旧基线信息或历史机制敏感度，而不是候选当轮结果。积分口径由冻结权重决定，名称 delta_spec06 等保留为历史内部兼容字段；新 Markdown 使用 suite_name 显示。单核原生 GEM5 分母与 DiffTest 要求保留，多核需要独立 backend/parser，不能把单核成绩当作多核。

## 持久化研究循环

```bash
xs-paper-flow research --experiment-dir experiments/study --budget 6 --proposal proposal.json
# 运行最小实验、评估并诊断后
xs-paper-flow research --experiment-dir experiments/study --result result.json
```

proposal 字段：hypothesis、falsifier、change、expected_signal、control。
result 字段：outcome（supported/refuted/inconclusive）、analysis、evidence（实验目录内文件相对路径列表）。可以额外记录 Oracle 条件、成本约束、下一轮建议和历史知识引用。工具记录哈希、未完成轮次、预算和重复方案，阻止覆盖已登记的研究记录。AI 选择实验方式而非固定角色或固定策略。研究根目录可管理多个独立实验轮次，每个轮次用自己的实验目录和 flow_state；版本变化时保留旧证据。

## 验收边界

GEM5 全覆盖本地账本通过审计，仅意味着 local_full_coverage。最终 summary 的 ci_verified / full_signoff 保持 false，直到目标仓库的正式 CI 原件有可靠的独立适配验证（当前 GEM5 通用后端没有自动 CI 验收适配器）。不得从本地覆盖推导正式 CI 通过。RTL 保留自身门禁。所有研究都保持 agent_auto_accept=false。

输入变化时不要继续使用旧 flow_state 或原实验目录。输入冻结后有新的候选、配置或点集时，新建研究轮次并关联原结果。失败的已启动点不会自动重新执行，未启动的其他点仍可完成；重试需要审查失败原件并使用独立测量身份。
