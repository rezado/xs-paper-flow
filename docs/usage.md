# 运行与审计说明

Python 3.11+，核心仅依赖标准库。所有示例以仓库根为工作目录，可安装后使用 `xs-paper-flow`，也可 `PYTHONPATH=src python3 -m xs_paper_flow ...`。所有契约和状态保持 `agent_auto_accept=false`。

默认 `target=gem5`，下文窗口、调度与账本契约用于 GEM5。迁移到 RTL 时使用 `start --target rtl` 或 `init-paper --target rtl`（JSON 同样支持 `"target": "rtl"`），随后沿用 `paper-stage / flow`。RTL 的预审、Tier 0–3、0-cycle 官方基线对齐、迭代与有界止损及证据格式见 [RTL 指南](rtl_migration.md)，不套用 GEM5 的固定 seed/窗口或同二进制要求。

## 极简入口与 AI 接手

用户给论文来源和标题，可选附目标约束：

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title "我的优化论文" \
  --id my-paper --goal "不增加硬件状态，先做 29 点快筛"
```

参数：`--paper` 接受 PDF 路径、URL 或想法文字；`--title` 省略时从文件名或想法推导；`--id` 从标题生成；`--goal` 可选；`--subsystem` 默认 auto；`--experiment-dir` 默认 `experiments/<paper_id>`；`--with-history-db` 默认关闭。

也可 `xs-paper-flow start --request request.json`，命令行覆盖文件字段：

```json
{"paper": "https://example.org/paper.pdf", "title": "我的优化论文", "goal": "先验证机制"}
```

生成 `experiment.json`、`paper_spec.json`、`flow_config.json`、`ai_task.md`。建项不检查测量环境、不编译、不仿真。把任务书和[AI 入口操作手册](../prompts/ai_entrypoint.md)交给 AI，由其按当前 Git/worktree 规则实施、补齐规格与构建/环境证据、推进探索并输出 Markdown 报告。

## 极简 experiment.json

`init-paper` 只需实验 ID 和标题；目标子系统默认 auto，其他项可后补：

```json
{
  "paper_id": "my-paper",
  "title": "我的优化论文",
  "variants": {"v1": ["--my-flag=4"]}
}
```

```bash
xs-paper-flow init-paper --config paper.json
```

完全省略 variants 时仅有 off 基线占位。参数列表会规范化为以下结构，原完整 dict 写法也继续支持：

```json
{
  "off": {"args": [], "declared_config_changes": [], "observer_counters": []},
  "v1": {"args": ["--my-flag=4"], "declared_config_changes": [], "observer_counters": []}
}
```

AI 读完论文并实现后，填写实际参数、合法的 INI 配置差异与观察计数器。不要把示例参数当成已存在的 GEM5 开关。`baseline_variant` 默认 off，`nodes` 默认复用 runner.NODES，`max_jobs` 默认 64。允许任意候选目录名，如 v1、lite、deep。

## 一次性环境设置

可以从进程环境变量提供路径：

```bash
export XS_WORK_ROOT=/path/to/projects
export XS_RUNTIME_DIR="$HOME/.tmp/xs-paper-flow"
export XS_DATASET=/path/to/dataset.json
export XS_BASELINE_LEDGER=/path/to/baseline/eval_ledger.json
export XS_CHECKPOINT_ARCHIVE=/path/to/checkpoint-profile-archive
```

或在工具仓库根创建可选、本地不提交的 `env.json`：

```json
{
  "XS_WORK_ROOT": "../",
  "XS_RUNTIME_DIR": "~/.tmp/xs-paper-flow",
  "XS_DATASET": "local/dataset.json",
  "XS_BASELINE_LEDGER": "local/baseline/eval_ledger.json",
  "XS_CHECKPOINT_ARCHIVE": "/path/to/checkpoint-profile-archive"
}
```

优先级：experiment.json 显式字段 → 进程环境变量 → env.json。XS_WORK_ROOT 默认仓库父目录；XS_RUNTIME_DIR 默认 `~/.tmp/xs-paper-flow`；checkpoint archive 保留共享规范 profile 路径作为环境回退。外部工程从工作根推导，Dashboard 可用 XS_DASHBOARD_ROOT、XS_DASHBOARD_RUNTIME 单独指定。临时分析尊重 TMPDIR。

AI 可以在 experiment.json 后补 `worktree`、`build_info`、`dataset`、`baseline_ledger`，也可设置 XS_WORKTREE、XS_BUILD_INFO。所有相对路径以工具仓库根为基准；脚手架以相对路径保存仓库内位置，flow 使用 python3 参数数组执行命令。

`freeze` 才要求上述四项存在；`gate1` 检查数据集、初始基线及冻结测量。缺项会明确报告字段名，不要求用户建项时手写这些细节。`config_script` 是实现 worktree 中的真实配置脚本，相对该 worktree，默认 configs/example/kmhv3.py。

`build_info.json` 由实际构建产生，含 git_sha、binary、build_receipt、source_patch；回执须有 complete=true、成功的 unit_build 和 unit_tests。隔离实现需初始化 DRAMsim3 依赖；复用私有依赖时显式设置 XS_DRAMSIM3_ROOT。源基线、REF、profile 和原始测量证据保持只读。

## 阶段与审计

```bash
xs-paper-flow paper-stage --experiment experiments/my-paper/experiment.json spec
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json
```

GEM5 默认六阶段的动作依次为：

1. `spec`：校验 paper_spec.json 契约，输出 spec_receipt.json，不查库；模板通过契约不代表完成论文语义审阅。
2. `freeze`：校验实际构建、冻结各变体的 manifest 与 ledger，拒绝覆盖其他身份的测量。
3. `gate1`：完整同二进制基线审计、冻结基线功能等价性及候选压力/护栏点，校验显式声明的观察计数器。
4. `evaluate`：候选按既有 29/55/145 点漏斗递进。
5. `diagnose`：执行 diagnostics.diagnose，诊断赢家与退化点；默认不生成历史上下文。
6. `finalize`：重新核验原始证据，输出 experiment_summary.json、兼容 mvp_summary.json 与 audit_verdict.json。

`flow --explore` 自动执行到 GEM5 diagnose 或 RTL adapt，状态为 `exploration_complete`。也可用 `paper-stage` 单步执行。默认 `flow` 继续完成最终审计，正式性能验收须先收齐 CI 原件。续跑使用相同配置和状态。

建项时未知候选，因此 flow 使用固定阶段回执，AI 补 variants 后不需重建流程文件。只有 off 时不能推进正式评测。Gate1 和最终回执保持 audit_verdict 契约检查；`flow` 用配置哈希和锁支持断点恢复，同一测量身份不得重复启动。

正式测量为原生 20M warmup + 20M ROI、seed1、DiffTest、mem-dedup、TEA/DIP。29/55 点只作子集估计，full_signoff=false；不同 profile、覆盖率及窗口不能混算。未测值保持 null。最终即使完成报告，也不自动接受优化。

最终性能验收默认由目标仓库的正式 CI 执行。GEM5 本地/SSH 测量和 RTL Tier 0–2 用于筛选与诊断；候选通过快筛后，先启动覆盖冻结范围的 CI，再把 CI 原始结果与 run 身份纳入最终证据。CI 不可用或证据未完成时保持“待 CI”，不以本地全量结果替代。执行顺序见[通用 agent 流程](../prompts/ai_entrypoint.md)。

runner 只允许 node029、node030、node031、node032、node034、node036、node037、node038、node039、node040、node041、node042。**node033 / node035 禁止任何仿真调度。** 准入检查 CPU busy≤70%、内存≥100GiB、每节点 GEM5<24，本任务总并发≤64；每进程使用独立输出与 DRAM 工作目录。

GEM5 的 `adapt` 仅汇集诊断，不再进入默认 flow；RTL 的 `adapt` 仍负责实际轮次决策。分析与下一轮选择记录在现有诊断/实验记录，无需额外审阅文件。

所有角色共享 `prompts/ai_entrypoint.md`，按需使用 `agent`；角色仅区分职责和读写权限：

```bash
xs-paper-flow agent paper_analyst --context task.md --workspace /path/to/worktree \
  --output "$HOME/.tmp/xs-paper-flow/analyst"
```

## 独立可选模块：history / kb-context

正式 start / init-paper / paper-stage / flow 默认不依赖、不查询、不加载 Feature 数据库，不默认生成 history_prior.json 或 diagnosis_history_context.json。`history_db` 路径本身不会启用查询；须明确 use_history_db=true 或 --with-history-db。

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title "我的优化论文" --with-history-db
# 或：xs-paper-flow init-paper --config paper.json --with-history-db
```

启用后可在配置指定 history_db；省略时只读探测本仓库 data/history_knowledge_contextual.sqlite，再探测 data/history_knowledge.sqlite。桥接使用 mode=ro，缺库返回 available=false，不自动建库。诊断上下文按候选写入 diagnostics/ 并在实验根汇总。`paper-stage prior` 保留为明确的手动查询动作。

独立使用不影响正式流程开关：

```bash
xs-hist build --config /path/to/history_sources.json
xs-hist prior --subsystem frontend --json
xs-hist workload --name mcf --json
xs-hist targets --subsystem bpu --budget 29
xs-hist similar --query "目标机制" --json
xs-hist catalog --subsystem frontend --clean-only --json
xs-hist rank-experiment --summary experiments/my-paper/experiment_summary.json \
  --subsystem frontend --output history_context.json --json
xs-paper-flow kb-context --query "目标机制" --subsystem frontend --output history_prior.json
xs-paper-flow kb-context --mode diagnosis --subsystem frontend \
  --diagnosis experiments/my-paper/v1/diagnostics/diagnosis.json --output diagnosis_history_context.json
```

历史数据源需按本机环境显式配置；仓库中的 data/history_sources.json 是历史环境归档。`build --offline` 只用已经校验的稳定快照，--refresh 重新只读抽取。可选 experiment_summary 用于加入当前实验的描述对比；未提供时仍可构建历史报告。查询指纹比较形状，不证明因果；旧基线近零、过期、未知机制不能直接用于剪枝。

`agent --history-context <file>` 或 report-pack 的同名参数可显式注入背景；agent 记录上下文哈希。历史离线网站可独立导出：

```bash
xs-hist web --db data/history_knowledge.sqlite --out reports/feature-db-web
```

复制输出目录后打开 index.html；可用 --serve --host 127.0.0.1 --port 0 预览。独立的 init-db / query / ingest 测量知识持久化接口保留，正式流程不自动调用。

## Markdown 主报告与可选 HTML

GEM5 的 diagnose 和通过审计的 finalize 自动生成或刷新实验目录下的 `paper_report.md`。报告按实际点集和权重分组。多组时摘要 `best_variant` 为空，比较不同设计须另取共同范围。组内最高仅描述实测排序，不表示自动接受。全量覆盖与正式 CI 分开判断。

```bash
xs-paper-flow report-md --experiment-dir experiments/my-paper
```

离线命令只读取已有诊断、规格和账本。可加 `--out /path/to/summary.md`。核对运行身份、测量点、CPI 和贡献，缺诊断的候选单列，身份不符则拒绝。离线结果不替代审计。将论文适配、证据解释、失败和下一轮判断追加在自动区结束标记之后。刷新保留末尾文字，交付前检查其时效。HTML 仅作按需补充。

## 图表与清理

```bash
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
python3 scripts/cleanup_build_objects.py --worktree /path/to/implementation \
  --worktree /path/to/another-implementation --runtime "$HOME/.tmp/xs-paper-flow"
```

战报从 summary、配置或目录发现变体，生成全部两两对照。--variants、--focus、--history-context 均可选，默认兼顾共同已测的赢家和退化点。原始 TEA/DIP 与外部工具齐备时可生成完整图表；否则用自包含 SVG/CPI/统计表，或显式 use_xs_perf=false。生成战报不启动编译或仿真，输出目录必须尚不存在。

清理脚本默认预览，--apply 才删除对象文件；只处理显式 --worktree 的 build 目录，保留二进制、库、源码和测量证据。build 软链接只能指向该 worktree 或显式 runtime 内，应用前检查本机残留任务。

历史 Hawkeye 规格、账本、报告与兼容层保留在 experiments/hawkeye/、baselines/、docs/hawkeye_mvp/、docs/mvp_hawkeye_report.md 及 mvp.py/reporting.py，作为归档，不是新论文前置条件。
