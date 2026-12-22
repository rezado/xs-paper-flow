# 可移植研究流程

## 通用来源与任务

```bash
xs-paper-flow start --input paper.pdf --kind paper --id study
xs-paper-flow start --input notes/idea.md --kind idea --id hypothesis
xs-paper-flow start --input https://gitlab.example/team/project/-/issues/7 --repo team/project --id bug
xs-paper-flow start --input changes.patch --repo ../target-repo --base-ref main --head-ref fix --id patch
xs-paper-flow start --input 'main..topic' --kind pr --target rtl --id rtl-review
```

原 --paper、paper_id 与 paper_spec.json 继续有效。auto 按结构识别 PR、Issue、paper，其余文本/笔记按 idea；歧义用 --kind 说明。所有输入可在 request.json 使用 input / paper、kind、repo、base_ref、head_ref、patch 字段传入。来源文件保存相对路径与存在时的哈希，离线建项不抓取远端，也不应用代码变更。详细识别规则与路径基准见 [运行说明](usage.md)。

生成任务书按来源类型指导：paper 抽取机制、信号与开销；idea 登记假设、证伪条件与上界；issue 记录复现、根因与回归；pr 读取 diff / patch / 范围、冻结 base 并提出合入或改进建议。GEM5 Spec 和 RTL plan 都保存 input_kind 与 source_ref。报告展示实际来源、问题和变更背景，不要求 Issue / PR 填论文作者或年份。

## 论文与专利检索

可通过本地 `env.json` / 环境变量 `XS_PAPER_LIBRARY`（兼容别名 `XS_PAPERS_DIR`）或 `--library` 挂载本地只读论文与专利库（支持 PDF、Markdown、JSON/JSONL、CSV、BibTeX、HTML 等目录或索引文件；未配置时若仓库下存在 `papers/` 则自动读取）。

- `start` 在输入为 `idea`（或显式传 `--search-related`）时自动检索本地库，生成 `related_literature.json`，并在 `ai_task.md` 中要求 AI 在设计实现前先核对命中条目并联网补查最新顶会论文与公开专利（`paper_spec.json` 更新 `sources`/`observations`，RTL 额外记录 `literature_review.json`）。
- 独立命令 `xs-paper-flow related`（别名 `search-literature`）默认纯离线检索本地库；仅在显式加 `--online` 时按需查询 `crossref` / `arxiv` / `patents`。联网方式遵循当前环境的授权设置，临时网络设置只作用于本次命令，不得写入脚本或代码，也不得写入 Git 配置。

共享库可整体复制到独立存储后设为只读。仅在被 Git 忽略的 `env.json` 中配置实际位置，例如 `{"XS_PAPER_LIBRARY": ["local/papers", "local/paper-index/catalog.json", "local/paper-index/survey.md"]}`。进程环境变量优先于该文件，`--library` 又优先于默认配置。检索默认自动读取配置，无需重复指定路径；论文原件和个人存储位置不随源码发布。

## 显式跨二进制策略

默认 comparison_mode=same_binary 的同二进制、OFF 等价和配置白名单要求保留。PR 或修复无需运行时开关时，在 experiment.json 显式设 comparison_mode=cross_binary，提供 baseline_ledger 与独立 baseline_impl，以及候选 worktree / build_info；例子见 [跨二进制配置](usage.md#pr--bugfix-的跨二进制对照)。该开关不会自动根据输入类型开启。

freeze 只导入已冻结且完整的基线账本；每阶段核对导入副本。Gate1 以完整基线审计和 frozen_baseline_ledger_consistency 回执替代新二进制 OFF 等价，候选压力/护栏验证保留。允许两侧 binary_sha256、git_sha 不同，但 source_base_git_sha、REF、配置脚本、profile、restorer 哈希和测量窗口必须一致。分别验证各自干净源码、patch、构建和原始测量，再独立重算分母与加权结果。INI 变更仍绑定允许列表。产物与报告明确标记 cross_binary；候选升级主线、配置脚本变更或任何冻结输入变化都需要新建实验。

RTL 接收相同输入及来源上下文，并继续采用自身的配置/二进制绑定、ROB 分母与官方基线对齐门禁；通用 comparison_mode 元信息不豁免任何 RTL 证据检查。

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
