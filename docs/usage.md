# 运行与审计说明

Python 3.11+，核心仅依赖标准库。所有示例以仓库根为工作目录，可安装后使用 `xs-paper-flow`，也可 `PYTHONPATH=src python3 -m xs_paper_flow ...`。所有契约和状态保持 `agent_auto_accept=false`。

默认 `target=gem5`，下文窗口、调度与账本契约用于 GEM5。迁移到 RTL 时使用 `start --target rtl` 或 `init-paper --target rtl`（JSON 同样支持 `"target": "rtl"`），随后沿用 `paper-stage / flow`。RTL 的预审、Tier 0–3、0-cycle 官方基线对齐、迭代与有界止损及证据格式见 [RTL 指南](rtl_migration.md)，不套用 GEM5 的固定 seed/窗口或同二进制要求。

## 从论文库批量探索

用 `xs-batch` 扫描本地论文库，按主题和历史实验筛选，复用单篇 GEM5 流程。安装后可直接使用 `xs-batch`，源码环境用 `PYTHONPATH=src python3 -m xs_paper_flow.batch`。PDF 提取需要本机 `pdftotext`，读取 YAML 时可用 `python3 -m pip install -e '.[yaml]'` 安装可选依赖。

### 离线试跑

以下命令用[示例调研表](examples/scout/survey.md)建项，不调用 agent、构建或调度仿真。用 `--rerun` 让已有历史记录的示例也能入选。日常使用换成自己的 `--library` 路径，并去掉 `--rerun` 以跳过已有实验。

```bash
export PYTHONPATH="$PWD/src"
OUT="$HOME/.tmp/xs-batch-demo"
python3 -m xs_paper_flow.batch discover \
  --library docs/examples/scout/survey.md --domain prefetch --top-k 2 --rerun --out "$OUT"
```

查看 `$OUT/catalog.json` 中的入选与跳过原因，以及 `$OUT/tasks/queue.json` 中的任务。每个新批次使用独立的输出目录。用 `resume` 继续已有批次。

### 执行真实实验

**以下命令会调用实现 agent、构建并申请真实仿真。** 先按[环境设置](#一次性环境设置)配置数据集和冻结基线，准备好 Codex、论文全文、GEM5 源码、基线原件、共享 checkpoint、REF 与计算权限。仅有元数据时，缺原文的实现会受阻。

```bash
# 从自己的论文库开始，先跑到 Gate1
OUT="$HOME/.tmp/xs-flow-run"
python3 -m xs_paper_flow.batch run --library papers --out "$OUT" \
  --domain prefetch --since 2025 --blacklist GPU --top-k 3 \
  --until screen --jobs 2 --max-jobs 6 --timeout 86400

# 继续分级评估和调优，每篇总共最多两轮
python3 -m xs_paper_flow.batch resume --out "$OUT" --until deep --max-rounds 2
```

也可以直接用 `run --until deep` 完成两阶段。若已用 `discover` 建好自己的批次，先用 `resume --out "$OUT" --until screen` 启动快筛。

### 输入、初筛与队列

- `--library` 可重复，支持递归目录、PDF 前两页、单篇 Markdown/TXT、scout 八列调研表、JSON 对象或数组、JSONL、YAML、CSV、常用 BibTeX 条目。文本按 UTF-8 读取。扫描件需要先做 OCR。BibTeX 支持引号、花括号和一层嵌套，不展开宏。
- 结构化记录至少给出 `title` 或 `name`，常用字段有 `id`、`venue`、`year`、`abstract`、`keywords`、`subsystem`、`doi`、`url`、`path`。本地 `path` 相对索引文件解析。可直接传入含 `papers` 的 catalog 或含 `tasks` 的队列。在线检索可先使用 [`scout discover`](scout.md) 生成 catalog。批命令只读本地资料，URL 作为来源记录。
- 以 `--catalog 文件` 或 `--queue 文件` 替代 `--library 文件` 可导入已有清单。导入 catalog 时保留未入选标记和已有评分，导入队列时从 experiment.json 读取论文信息并重新评分。不会执行导入文件里的命令。继续原批次请用 `resume`。自动检查本仓库 experiments，额外的批次、历史目录或队列文件用可重复的 `--history` 指定。`--rerun` 允许已建项论文进入新目录，仍保留输入内去重。身份匹配使用 ID、规范化标题、DOI、arXiv、URL 和本地路径。
- `--domain`、`--keyword`、`--blacklist` 都可重复，同组任意子串命中，跨组同时生效。设置年份范围后跳过年份未知的论文。`catalog.json` 记录元数据、分项、排序、选择或跳过原因，解析失败单列于 `errors`。默认按主题、模拟器线索、收益描述和硬件风险启发式打分，各 0–25 分。加 `--agent` 可调用只读 paper_analyst，单条异常或 120 秒超时回退到离线评分。预估不参与实测排名。

### 执行、预算与恢复

`tasks/queue.json` 保存任务身份、当前实验、阶段、轮次、状态、失败原因和预算。每轮由 gem5_implementer 在独立任务目录完成实现、构建和单测。控制器核对任务身份、节点和预算，独立执行单篇 flow 并检查证据。

| 参数 | 含义 |
| --- | --- |
| `--until discover` | 仅生成清单、任务书、单篇配置与队列，等同 discover |
| `--until screen` | 执行到 Gate1，含完整同二进制 OFF、冻结基线严格等价、压力点和护栏审计 |
| `--until deep` | run 默认目标。复用已发射点，执行 29/55/145 点漏斗、早停与诊断，停在 CI 验收之前 |
| `--jobs` / `--max-jobs` | 并发论文数默认 1，单篇请求的仿真槽位默认 6。共享调度锁串行准入，节点只取 runner 允许池，始终排除 node033、node035 |
| `--max-rounds` / `--timeout` | 单篇默认 1 轮、86400 秒，含调度等待。候选或需调优的方案在预算内进入新 round 目录，读取上轮诊断并做针对性消融。晋级与止损均停止迭代 |

批次和调度器使用内核文件锁。进程退出后锁自动释放，遗留文件可复用。活锁不会因文件年龄被删除。批内等待预算耗尽时停止本地进程组。已脱离控制器运行的远端 worker 可能仍在收尾，重跑前核实原账本与资源。成功阶段通过回执、flow_state 和账本恢复，终态失败与超时不会自动重发。只对可信的本地批次执行 resume。退出码 0 表示正常结束，1 表示有条目解析失败或任务失败、超时，2 表示命令或批次输入错误。

离线集成测试使用 `--executor /绝对路径/可执行文件`，接收两个独立参数，依次为 experiment.json 绝对路径和 screen 或 deep。适配器必须可恢复，并生成与单篇流程相同的账本、OFF 等价回执和独立审计。退出码为 0 仍会核对证据。该选项仅供可信本地程序使用。

### 只读排名

```bash
python3 -m xs_paper_flow.batch rank experiments --out "$HOME/.tmp/xs-flow-history"
printf '%s\n' '{"promote_gain":0.002,"guard_loss":0.01,"weighted":0.9,"geometric":0.1}' \
  > "$HOME/.tmp/xs-flow-weights.json"
python3 -m xs_paper_flow.batch rank "$OUT" experiments \
  --rules "$HOME/.tmp/xs-flow-weights.json" --out "$HOME/.tmp/xs-flow-combined"
```

可传多个批次或实验目录。每次批次建项、阶段完成及恢复均刷新 `leaderboard.json`、`leaderboard.csv` 和 `leaderboard.md`。按 paper_id 合并，JSON 保存各轮各变体及实际策略。只读复核已归档的测量和审计身份，检查 OFF 等价、同二进制、终态、零 DiffTest 错误、checkpoint 和点集，不重放仿真或重新核验全部原始文件哈希。缺证据无法晋级。跨基线排序只用于确定后续验证优先级。

先按 promoted、candidate、needs_tuning、rejected、failed、in_progress 分组，再按分数降序。默认晋级要求 145 点全量审计、加权收益至少 0.1%、最差点回退不超过 5%、护栏齐全且回退不超过 2%。局部有效但整体回退或护栏超限时建议调优。已止损、无正收益的方案淘汰。正确性门槛不可用权重覆盖。晋级仍需正式 CI。

规则集中在 `leaderboard.DEFAULTS`。用 `--rules` 传入 JSON 局部覆盖，比例均为小数。加权收益按单篇 diagnostics.score 的 OFF 运行时间权重与 benchmark 几何平均计算，优先使用归档数据集，缺数据集时读取账本摘要。点几何收益按已测点的对照 CPI 除以候选 CPI 求几何平均再减一。未知值保留为空，相应项不贡献分数。

- 置信度等于实测点数除以 145，再乘阶段权重。screen、tier1、tier2、full 默认为 0.25、0.5、0.75、1。
- 收益项为 `weighted × 加权收益 + geometric × 点几何收益`，默认权重 0.8、0.2。
- 分数为置信度乘收益项，扣除 `uncertainty × (1 - 置信度)`、`regression × 最差回退`、`guard × 护栏回退` 与 `cost_per_kib × 硬件 KiB`。默认系数依次为 0.002、0.05、0.1、0.00001。硬件位数优先使用增量，其次取实现或规格中的已知状态量，仅作复杂度线索。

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
export XS_SOURCE_DB="$HOME/.tmp/xs-paper-flow/source-performance.sqlite"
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

优先级：experiment.json 显式字段 → 进程环境变量 → env.json。XS_WORK_ROOT 默认仓库父目录；XS_RUNTIME_DIR 默认 `~/.tmp/xs-paper-flow`；XS_SOURCE_DB 默认 `~/.tmp/xs-paper-flow/source-performance.sqlite`，用于旧数据库只读源的复制与审计；checkpoint archive 保留共享规范 profile 路径作为环境回退。外部工程从工作根推导，Dashboard 可用 XS_DASHBOARD_ROOT、XS_DASHBOARD_RUNTIME 单独指定。临时分析尊重 TMPDIR。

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
