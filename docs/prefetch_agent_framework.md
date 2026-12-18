# Prefetch Agent 框架说明

## 一页摘要

`xs-paper-flow` 承载论文驱动的性能分析与实验闭环。它把论文输入、实验规格、Agent 任务、GEM5/RTL 阶段、性能诊断、证据审计和报告串起来。

本文所说的 Agent 框架对应论文《[Why Do Prefetchers Fail? Let Agents Answer](https://arxiv.org/abs/2608.13027)》中的自动化分析与探索方法。它不包含 MoP、s25 或 RTL Lite 预取器本体，也不声称逐阶段复现了论文系统。当前实现提供可审计的实验编排和计数器诊断，逐 PC trace 分析、可运行最小复现、pattern family 自动聚类、专用 sub-prefetcher 搜索以及 residual gate 仍需 Agent 和工程师按任务完成。

## 概述与论文映射

论文提出 performance-anomaly-driven 的闭环。对已部署的 prefetcher 先定位高影响 residual misses，再让 Agent 根据硬件日志、源码和切片 trace 解释问题。经 runnable minimal case 验证的原因被归并为 pattern family，随后为每类问题设计并单独验证 sub-prefetcher。通过 residual gating 集成新机制，并回到训练集继续分析。收敛后才在从未参与探索的 held-out traces 上评测。

当前框架将这类闭环落到香山环境中的实验状态、规格、计数器、受控变体和审计报告上。下面的映射明确区分已实现和仍由使用者负责的环节。

| 论文环节 | 当前框架对应能力 | 实现边界 |
| --- | --- | --- |
| S1 Performance Anomaly | `diagnostics.py` 计算点级性能贡献，选取正向和负向代表点，并读取可用的 GEM5 stats | 分析粒度主要是 benchmark/workload/point。当前流程不会生成论文所用的逐 demand、逐 PC residual miss 排名 |
| S2 Per-PC Agent Analysis | `paper_analyst` 与 `perf_diagnostician` 可读任务规格和已有证据，给出假设与下一步实验 | Agent CLI 不会自动为每个 PC 建立隔离任务，也没有内建 sliced-trace reducer 或 runnable minimal case 门禁 |
| S3 Pattern Classification | `paper_spec` 的假设、signals、stress points 和 guard points 可记录分析结论 | 框架不自动聚类诊断结果，也没有强制的 pattern-family contract |
| S4 Sub-Prefetcher Design | `gem5_implementer` 或 `rtl_implementer` 可实现候选；`variants` 记录参数、配置变更和 observer counters | 候选生成由 Agent 任务驱动。框架没有论文中的 evolutionary code-generation 搜索器，也不自动证明单个 sub-prefetcher 覆盖某个 family |
| S5 Routing and Integration | `gate1`、受控变体、observer 检查、OFF 等价与独立 audit 提供集成验证骨架 | residual gate 和跨引擎 non-interference 必须由预取器实现和实验本身证明。通用审计不会替某个硬件结构保证单调收益 |
| S6 Held-out Evaluation | 用户可在数据集与任务规格中冻结训练、保护和最终评测范围 | GEM5 默认 29/55/145 是逐级扩大测量范围，不等于论文的 30 条训练 traces 与 11 条 held-out traces。当前代码不会自动阻止 Agent 读取用户误放入训练目录的 holdout 数据 |

论文使用 ChampSim trace-driven simulation，训练集与 held-out 集分离。当前项目主要在香山 GEM5 上工作，也能使用 RTL 流程，窗口、模拟器、数据集和统计口径不同。论文的数值不能直接当作本地收益预期。若要做严格复现，需要单独准备与论文一致的 traces、划分、仿真器和评价协议。

## 架构与目录结构

| 路径 | 主要职责 |
| --- | --- |
| `src/xs_paper_flow/__main__.py` | `xs-paper-flow` 主 CLI，解析 `start`、`flow`、`paper-stage`、报告和 Agent 命令 |
| `src/xs_paper_flow/paper_run.py` | 生成实验脚手架，冻结变体身份，驱动 GEM5 的 spec、freeze、gate1、evaluate、diagnose 和 finalize 阶段 |
| `src/xs_paper_flow/orchestrator.py` | 保存阶段状态、执行阶段命令、校验证据，并按角色权限调用 Codex CLI |
| `src/xs_paper_flow/diagnostics.py` | 根据账本计算性能变化和点级贡献，读取 cache、prefetcher、DRAM、TEA/DIP 计数器，并按需调用 xs-perf 报表工具 |
| `src/xs_paper_flow/evaluation.py` | 运行 GEM5 分级漏斗，复用成功点，按测量结果推进、诊断或停止 |
| `src/xs_paper_flow/runner.py` | 节点探测、资源准入、远端执行、运行账本和终态结果收集 |
| `src/xs_paper_flow/auditor.py`、`schemas.py` | 独立核验测量身份、运行范围、功能等价、原始计数与结构化证据 |
| `src/xs_paper_flow/batch.py`、`scout.py` | 从本地论文库或检索结果发现论文、建立队列并续跑批次 |
| `prompts/ai_entrypoint.md` | 各角色共用的探索规则、证据纪律和交付边界 |
| `docs/usage.md`、`docs/rtl_migration.md` | 完整 CLI 契约、环境变量和 RTL 专项流程 |

`flow` 运行阶段命令，不会自行启动所有 Agent。使用者根据 `ai_task.md` 和阶段证据调用适合的角色，再把实现、诊断或复核结果交回实验流程。

```mermaid
flowchart TD
    A[论文 PDF、URL 或优化想法] --> B[start / init-paper]
    B --> C[experiment.json、paper_spec.json、flow_config.json、ai_task.md]
    C --> D[按需调用 paper_analyst]
    D --> E[实现候选与冻结测量身份]
    E --> F[flow 阶段执行]
    F --> G[Gate1、分级评测、诊断和独立审计]
    G --> H[paper_report.md 与结构化回执]
    G --> I[perf_diagnostician / implementer 复核并准备下一变体]
    I --> E
    H --> J[正式 CI 原件与人工验收]
```

## 核心工作流详解

### 定位 residual 瓶颈

实验首先需要固定 baseline、运行身份、目标 workload、权重和观察指标。`diagnostics.score()` 基于成功运行的账本生成 benchmark 和 workload 的性能贡献。`select_causal_points()` 从中选取回退最明显和收益最明显的点，减少后续分析范围。未测点保持未知，不会被补成零。

### 读取 trace 与计数器

当前原生诊断以 GEM5 `stats.txt`、`config.ini` 和运行账本为主。可提取 L1D/L2/L3 demand 与 overall misses、MPKI、miss latency、requestor 分类、MSHR 占用和阻塞、writeback/replacement、活动 prefetcher 的 `pfIssued`、`pfUseful`、`pfUnused`、`pfLate`，以及 DRAMSim3 row hit 和 latency。TEA 与 DIP 计数按各自分母单独呈现。

当所需工具和原始文件都可用时，诊断会调用 xs-perf 的 weighted comparison、hotspot profile 和 DIP 工具并保存调用回执。缺少可用的 PC 级事件日志或 trace slicer 时，报告只能说明聚合计数和点级贡献，不能据此声称已经定位具体指令或证明某一因果机制。

### 生成并组合候选策略

Agent 根据诊断和论文机制提出可证伪假设，再由使用者或实现 Agent 把候选写入 `experiment.json` 的 `variants`。每个变体可以声明参数、合法配置差异和预期 observer counters。构建身份、源码 patch 和配置需保存在 `build_info`、manifest 与账本中。

组合多个预取机制时，要在硬件实现中定义训练和 issue 的路由规则，并通过压力点、保护点和计数器验证候选是否只覆盖目标 residual。当前框架负责记录变体和核对测量，策略本身及组合正确性由设计实现负责。

### 受控验证与收敛

GEM5 流程先做 same-binary OFF baseline 和冻结基线等价性检查，再验证 Gate1。正式点使用 seed 1、20M warmup、20M ROI、DiffTest、mem-dedup、TEA 和 DIP。评估按 29、55、145 点逐级扩展，前两级是子集估计。成功点通过账本复用，已发射失败点不会静默重跑。

分级结果可以触发继续评估，也可以因整体回退或收益与损失互相抵消而转入 diagnosis。`flow --explore` 在探索报告阶段暂停。Agent 可读取诊断并准备独立身份的新变体，再用同一实验规范继续。状态文件和锁用于恢复流程，但框架不会自动批准候选。`agent_auto_accept` 始终为 `false`。

探索结束不等于正式验收。要宣称完整范围的收益，必须满足最终审计范围和目标仓库正式 CI 的证据要求。缺少终态、正确性或 CI 原件时，结论应保留为子集估计或待验收。

## 环境依赖与快速上手

### 环境依赖

- Python 3.11 或更新版本。核心包只用 Python 标准库
- 可选 YAML 输入需要 PyYAML。PDF 文本提取需要本机 `pdftotext`
- 调用 `agent` 子命令需要已登录可运行的 Codex CLI
- 真实 GEM5 实验还需要可访问的 GEM5/REF、构建工具、数据集、baseline ledger、checkpoint/profile 和获准计算节点
- xs-perf、`warmup_fingerprint` 和仪表板工具按需只读复用。它们不属于 Python 包的强制依赖

安装方式如下。

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
```

源码运行可使用 `PYTHONPATH=src python3 -m xs_paper_flow`。框架默认把运行时临时文件放在 `~/.tmp/xs-paper-flow`，也可以用 `XS_RUNTIME_DIR` 覆盖。

### Quick Start

下面的命令只建立论文实验脚手架，不下载论文、不调用 Agent、不构建或启动仿真。

```bash
export XS_RUNTIME_DIR="$HOME/.tmp/xs-paper-flow"
mkdir -p "$XS_RUNTIME_DIR"
python3 -m xs_paper_flow start \
  --paper https://arxiv.org/pdf/2608.13027v2 \
  --title 'Why Do Prefetchers Fail? Let Agents Answer' \
  --id prefetch-agent-framework \
  --goal '先盘点香山预取器的 residual misses，再选择可验证的小范围假设'
```

命令会在 `experiments/prefetch-agent-framework/` 生成 `experiment.json`、`paper_spec.json`、`flow_config.json` 和 `ai_task.md`。URL 作为论文来源记录。使用者需要先核对论文内容，补齐机制、候选和本地环境。

结构化模板可以离线检查。

```bash
python3 -m xs_paper_flow validate paper_spec \
  experiments/prefetch-agent-framework/paper_spec.json
```

需要 Agent 阅读任务书时，可按角色显式调用。`paper_analyst`、`perf_diagnostician` 和 `independent_auditor` 使用只读权限。实现角色使用指定 workspace 的写权限。

```bash
python3 -m xs_paper_flow agent paper_analyst \
  --context experiments/prefetch-agent-framework/ai_task.md \
  --workspace "$PWD" \
  --output "$HOME/.tmp/xs-paper-flow/agents/prefetch-agent-framework"
```

完成实现、验证并准备好 `worktree`、`dataset`、`baseline_ledger` 和成功的 `build_info` 后，才启动 GEM5 探索流程。

```bash
python3 -m xs_paper_flow flow \
  --config experiments/prefetch-agent-framework/flow_config.json \
  --state experiments/prefetch-agent-framework/flow_state.json \
  --explore
```

常用命令与参数如下。

| 命令 | 作用 |
| --- | --- |
| `xs-paper-flow start` | 以最少输入建立论文任务书和实验模板 |
| `xs-paper-flow init-paper` | 从配置文件创建实验目录，不生成自然语言任务书 |
| `xs-paper-flow agent <role>` | 显式调用一个具名 Agent，输出 prompt、事件日志和结构化回执 |
| `xs-paper-flow paper-stage --experiment <file> <stage>` | 单步执行 `spec`、`prior`、`freeze`、`gate1`、`evaluate`、`diagnose`、`adapt` 或 `finalize` |
| `xs-paper-flow flow --config <file> --state <file>` | 顺序执行并按状态恢复阶段 |
| `xs-paper-flow report-md --experiment-dir <dir>` | 使用现有诊断离线生成 Markdown 报告 |
| `xs-batch discover` / `xs-batch resume` | 建立或续跑论文批次 |

主要产物包括 `ai_task.md`、冻结规格、变体 manifest、运行账本、Gate1 与分级审计回执、`diagnostics/` 目录和 `paper_report.md`。`--explore` 生成探索结论后暂停，不代表 full sign-off。

### 配置说明

正式流程优先使用 `experiment.json` 中的明确配置，其次读取进程环境变量，再读取仓库根目录的本地 `env.json`。`env.json` 已由 Git 忽略，不应提交。

| 环境变量 | 用途 |
| --- | --- |
| `XS_WORK_ROOT` | GEM5 与外部工具工作目录 |
| `XS_RUNTIME_DIR` | 锁、临时文件和工具运行时输出，默认 `~/.tmp/xs-paper-flow` |
| `XS_DATASET` | 冻结评测点与权重的数据集 |
| `XS_BASELINE_LEDGER` | 初始 baseline 账本 |
| `XS_CHECKPOINT_ARCHIVE` | checkpoint/profile archive |
| `XS_SOURCE_DB` | 旧性能数据库的只读源，默认 `~/.tmp/xs-paper-flow/source-performance.sqlite` |

相对路径按配置说明解析。大型实验结果属于实验档案，短期运行时文件使用 `XS_RUNTIME_DIR`。

## 使用边界与注意事项

- 当前 `runner` 允许的主节点为 node029–node032、node034、node036–node042。node033 和 node035 会被代码拒绝。集群策略允许的备用节点 node003–node009 与 node020–node028 尚未加入此 CLI 的 allow-list
- 远端准入会先检查 CPU、可用内存和 GEM5 槽位。调度前仍须按当前集群状态控制 `jobs`，不得将仿真直接发往未检查的节点
- 29/55 点结果是筛查估计，不能替代 145 点完整范围或正式 CI。训练点和最终 holdout 必须在实验前明确冻结
- 通用框架没有论文 S1/S2 所需的逐 demand/PC 事件采集、trace slicing 和最小复现执行器。新增这类能力应先定义输入输出契约，再接入诊断 Agent
- 框架保存候选、状态和审计回执，但不会自动证明残余门控的硬件正确性、跨机制无干扰或 PPA 成本
- 若切换到 RTL，应使用 `start --target rtl` 并遵守 `docs/rtl_migration.md` 的身份、功能和成本证据规则。GEM5 的固定窗口和同二进制比较方式不直接套用于 RTL

后续扩展可先补充逐 PC residual event adapter 和可重现 trace slice，再增加强制 runnable-minimal-case 契约、pattern-family 规格、holdout 泄漏检查，以及针对 composite residual gate 的独立 non-interference 验证。以上均为扩展建议，当前流程不会假定它们已实现。
