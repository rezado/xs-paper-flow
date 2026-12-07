# 运行与审计说明

从论文规格、隔离实现到 XS-GEM5 Full 评估、归因和独立审计的 Python 3.11+ 工程。
本工程默认不会接受优化：所有契约、状态和审计回执的 `agent_auto_accept=false`。

在仓库根目录运行（仅依赖 Python 标准库）：

```bash
export PYTHONPATH="$PWD/src"
export PYTHONDONTWRITEBYTECODE=1
python3 -m xs_paper_flow --help
python3 -m unittest discover -s tests -v
python3 -m xs_paper_flow init-db
python3 -m xs_paper_flow query replacement
python3 -m xs_paper_flow probe --nodes node030 node031
```

也可在自有虚拟环境 `pip install -e .` 后直接使用模块或 `xs-paper-flow` 命令。

`schemas.py` 定义五种强类型 JSON 契约，`schema` 导出 JSON Schema，`validate`
严格检查字段、类型、正式窗口与重复作业。`db.py` 以 SQLite 在线备份 API 只读
复制原件，保留原 18 表并幂等增加两张论文表。大数据库独立持久化在
`data/performance.sqlite`，不进入 Git；来源哈希及原始行数在 `data/source_snapshot.json`。

`runner.py` 通过 SSH 检查 CPU busy≤70%、内存≥100GiB、节点 GEM5<24，
只允许 `runner.NODES` 定义的 12 个计算节点。全局控制器锁将本任务总并发限制到 64。
每个进程使用独立 `m5out/dramsim3`，原生 20M warmup+20M ROI、seed1、
DiffTest、mem-dedup、单核 TEA/DIP；拒绝用短窗与 warmstate 代替正式结果。
29-BM 初筛使用只读复用的 `bm_stratified_weight`；补 26 个缺失 workload
至 55，再补剩余 90 点至 145。每个 run 的 launch ID 只允许出现一次。
已启动或失败任务不会被无声重跑；断点恢复首先收集远端回执。

`auditor.py` 独立读取原始 stats/log/INI，核对同一 binary、REF、配置脚本、
profile 与 restorer 身份、INI 白名单、真实分母和终态。新的 binary 必须重新
测量其 OFF 对照。旧冻结 binary 的结果只能作为历史证据。子集审计可以通过，
`full_signoff` 必须覆盖完整 145 点；通过仍保持 `agent_auto_accept=false`。

`diagnostics.py` 提供七个 xs-perf CLI 的只读桥接、按完整 profile 计算的正负贡献、
子集估计和预期信号核对。29/55 点结果必须标记 `subset_estimate`。
缺统计与未测指标保留 `null`。全量公式先计算 workload 指令量和 SimPoint
权重归一化后的 benchmark CPI，再计算 benchmark 等权几何收益。

`orchestrator.py` 固定七阶段顺序：规格 → 实现 → Gate1 → 评估 → 诊断 →
适配 → 审计报告。`flow --config ... --state ...` 支持断点恢复；配置中
`require_spec_approval=true` 时用 `--approve-spec` 放行，否则全自动推进。
每阶段指定 `commands` 参数数组和 `evidence` 文件列表，JSON 证据附带
`contract` 名称。Gate1 和终审必须提供真实通过的 `audit_verdict`。
`prompts/` 的四角色通过 `agent ROLE --context ... --workspace ... --output ...`
调用 `codex exec --output-schema`，独立审计角色使用只读模式。

所有基础设施源码及原数据库只读复用。open27 与计算侧 home 并不共享，
启动前必须将本工程和专用 GEM5 源码/二进制显式同步到相同远端路径，结束后
回收原始回执。运行日志、大构建与中间文件放在 `~/.tmp/xs-paper-flow-mvp-20261201/`。

调度器用短 SSH 连接启动后台 worker，随后按远端进程和回执恢复，避免连接复用的
会话数限制。启动预留 ID 在重新连接时保持不变；远端锁和 launch 文件共同阻止
重复 GEM5 启动。收到的原始证据在控制侧重新校验；解析器修正会保留旧判定与
哈希，不重跑模拟。原生 O3 的统计重置和结束发生在整组退休边界，两个统计块的
实际退休数可能略偏离参数目标；CPI 始终使用原始实际退休数。

审计必须提供 `--baseline-impl` 与 `--impl`，ON 变体还需 `--spec` 绑定允许的
INI 字段（例如预取器参数或替换策略）。审计同时检查 xs-perf 构建身份、真实 checkpoint/REF/restorer、
启动命令、seed 驱动、最终终态、完整统计块和规范 profile。数据库仅将具有独立
全量审计的完整 run 标为 `published`；`ingest --audit ...` 提交该证据。

正式实验状态和限制见 `docs/mvp_hawkeye_report.md`，实验过程记录见 `docs/hawkeye_mvp/`。

## 历史性能知识库（零新增仿真）

独立 CLI 使用同一个只读物化库；不依赖可视化模块。生产 `node030` 只读抽取的配置在
`data/history_sources.json`，SQLite 产物 `data/history_knowledge.sqlite` 已被 Git 忽略。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m xs_paper_flow history build
PYTHONPATH=src python3 -m xs_paper_flow history prior --subsystem l2_cache_prefetch
PYTHONPATH=src python3 -m xs_paper_flow history workload --name gobmk --json
PYTHONPATH=src python3 -m xs_paper_flow history targets --subsystem bpu --budget 29 --json
PYTHONPATH=src python3 -m xs_paper_flow history rank-experiment \
  --summary experiments/hawkeye/mvp_summary.json --subsystem l2_cache_prefetch --json
```

安装本包后也可使用 `xs-hist`，参数与 `history` 后的参数相同。所有查询支持 `--db`、
`--json`、`--output`。`build` 默认复用指纹未变的生产快照，`--refresh` 强制重新只读抽取；
本地物化库每次原子重建。`--as-of YYYY-MM-DD` 固定近六个月窗口，`--threshold-pct` 默认 1%。
生产源持续变化时，抽取会拒绝不稳定快照；`build --offline` 可从已有稳定生产投影重建。

历史按平台、配置、编译器、checkpoint 阶段、profile、公式和覆盖率分开；条件未知、
跨多个提交和子集实验均显式标注。29-BM 保底是 benchmark 覆盖，不等于候选全点测量。
`history_kb_report.md`、紧凑摘要和 `history_context_hawkeye.json` 写到配置的报告目录。

按新想法、当前改动或快筛结果查相似 Feature：

```bash
PYTHONPATH=src python3 -m xs_paper_flow history similar --query "MBTB victim cache"
PYTHONPATH=src python3 -m xs_paper_flow history similar --files src/cpu/o3/lsq.cc
PYTHONPATH=src python3 -m xs_paper_flow history similar --diff /path/to/GEM5
PYTHONPATH=src python3 -m xs_paper_flow history similar --diff-range /path/to/GEM5:HEAD~2..HEAD
PYTHONPATH=src python3 -m xs_paper_flow history similar \
  --perf-delta "mcf:-13.9,milc:+23.2,gobmk:-9.2" --json
PYTHONPATH=src python3 -m xs_paper_flow history similar \
  --summary experiments/hawkeye/mvp_summary.json --variant v1
PYTHONPATH=src python3 -m xs_paper_flow history catalog \
  --subsystem l2_cache_prefetch --platform GEM5 --clean-only --min-abs-delta 0.1 --limit 50
```

输入可以组合；相似检索默认返回8条，支持 `--include-mixed`。每个平台/目标提交合并为一条档案，
优先展示干净单/小提交及主配置，各配置成绩与不同基线仍分别保留。干净结果不足时会明确补充区间背景。
关键词使用中英文同义词和词频，文件匹配使用文件频率降权；同文件的排序附带实测幅度优先级，
余弦指纹使用历史波动倒数加权，至少重叠3个程序，比较的是形状而非收益大小。

`prior` 将干净 Feature 和区间背景分两梯队；`targets` 给出量化Top6靶点、哨兵、理想空间及其余保底点；
`workload` 给出现状名片与去重后的干净PR拐点。`build --offline` 同时生成按模块分章的
`feature_catalog_zh.md`。实验档案保留 `source=experiment`、`scope_kind` 和 `subset_only`，未测值不填零。


## 新论文配置与七阶段执行

`init-paper` 接收设置 JSON，也支持 `--paper-id`、`--title`、`--subsystem`、
`--experiment-dir`、`--worktree`、`--dataset`、`--baseline-ledger`、`--build-info`
等同名参数覆盖字段。`--variants` 指向变体定义 JSON；`--common-arg=--flag=value`
可重复。配置示例（路径替换为实际文件）：

```json
{
  "paper_id": "stride-prefetch-lite",
  "title": "Stride Prefetch Lite",
  "subsystem": "l2_cache_prefetch",
  "query": "stride prefetch",
  "experiment_dir": "experiments/stride-prefetch-lite",
  "worktree": "/path/to/GEM5-worktree",
  "config_script": "configs/example/kmhv3.py",
  "dataset": "/path/to/baseline-selection-dataset.json",
  "baseline_ledger": "/path/to/frozen-baseline/eval_ledger.json",
  "build_info": "/path/to/build_info.json",
  "common_args": [],
  "baseline_variant": "off",
  "variants": {
    "off": {"args": [], "declared_config_changes": [], "observer_counters": []},
    "v1": {
      "args": ["--stride-depth=4"],
      "declared_config_changes": ["system.cpu.dcache.prefetcher.degree"],
      "observer_counters": ["system.cpu.dcache.prefetcher.pfIssued"]
    }
  },
  "max_jobs": 64
}
```

参数和计数器必须使用实现中的实际名称。`nodes` 默认复用 `runner.NODES`，
`baseline_variant` 默认 `off`；可继续声明 `v2`、`v3` 或其他变体名。
`build_info` 包含 `git_sha`、`binary`、`build_receipt`、`source_patch`；构建回执须有
`complete=true`、成功的 `unit_build` 和 `unit_tests`。数据集沿用现有正式 29/55/145
点协议。`baseline_ledger` 是初始冻结基线；Gate1 重新确认同二进制完整对照及其功能等价性。

```bash
xs-paper-flow init-paper --config paper.json
# 先完善生成的 paper_spec.json 中的来源、假设、信号、压力点与护栏点
xs-paper-flow flow --config experiments/stride-prefetch-lite/flow_config.json \
  --state "$HOME/.tmp/xs-paper-flow/stride-state.json"
xs-paper-flow paper-stage --experiment experiments/stride-prefetch-lite/experiment.json freeze
```

脚手架生成 `experiment.json`、`paper_spec.json`、`flow_config.json` 和 `history_prior.json`。
七阶段分别执行 `prior`、`freeze`、`gate1`、`evaluate`、`diagnose`、`adapt`、`finalize`。
`freeze` 冻结所有变体的 manifest 与账本，拒绝覆盖其他身份的测量；Gate1 仅校验显式声明的
观察计数器。`evaluate` 对各候选运行现有漏斗；`diagnose` 生成诊断及历史指纹上下文；
`adapt` 汇集已声明变体的实测诊断供复核；`finalize` 重新核验原始证据，生成
`experiment_summary.json`、兼容的 `mvp_summary.json` 及 `audit_verdict.json`。
子集仅完成报告，`full_signoff=false`；所有阶段保持 `agent_auto_accept=false`。

## 自动历史上下文

可用 `history_db` 指定知识库；省略时依次探测本仓库 `data/history_knowledge_contextual.sqlite`
与 `data/history_knowledge.sqlite`。桥接始终使用 SQLite `mode=ro`，缺库返回
`available=false` 和原因，不阻断实验。不会自动建库或修改历史。

```bash
xs-paper-flow kb-context --mode prior --query "stride prefetch" \
  --subsystem l2_cache_prefetch --files src/mem/cache/prefetch/stride.cc \
  --db /path/to/history_knowledge_contextual.sqlite --output history_prior.json
xs-paper-flow kb-context --mode diagnosis --subsystem l2_cache_prefetch \
  --diagnosis experiments/stride-prefetch-lite/v1/diagnostics/diagnosis.json \
  --output diagnosis_history_context.json
xs-paper-flow agent paper_analyst --context task.md --workspace /path/to/worktree \
  --output "$HOME/.tmp/xs-paper-flow/analyst" --history-context history_prior.json
```

立项输出相似 Feature、分配置实测收益、三态评估、脆弱哨兵和敏感靶点；诊断自动从
贡献数据计算 benchmark 涨跌指纹，也接受包含 `benchmark_deltas` 的 JSON 或直接的
`{benchmark: delta_pct}` 映射。指纹至少需三个有效程序，只能比较形状，不能证明因果。
各候选上下文写入 `diagnostics/diagnosis_history_context.json`，实验根目录同时汇总。
Agent 接受文件路径或 Python dict，注入紧凑历史区块，并记录规范 JSON 的
`history_context_sha256`。`pruning_guard` 明确禁止用旧基线近零或过期证据直接剪枝；
复活优先级不等于预期收益，未知激活和局部效果仍需实测。

## 离线可视化战报

`report-pack` 从 `experiment_summary.json` 或 `mvp_summary.json`、各变体
`eval_ledger.json`、通过的审计与候选 `diagnostics/diagnosis.json` 组装 HTML/SVG。
优先从 summary、实验配置或目录发现变体，以 `off` 或声明的基线生成全部两两对照。
当前对照必须使用同一记录的共同实测点集；生成器核对原始 CPI、诊断贡献与 summary。

```bash
xs-paper-flow report-pack --experiment-dir experiments/stride-prefetch-lite \
  --output-dir "$HOME/.tmp/xs-paper-flow/stride-report" \
  --variants off v1 --focus mcf/6753 milc/5841
```

`--variants`、`--focus` 和 `--history-context` 均可省略。默认从诊断选择最多四个共同
已测代表切片，兼顾赢家与退化点。标题和覆盖从真实规格、账本及审计动态渲染；适配预测
与叙事文件可选。输出目录必须尚不存在；复制整个目录后直接打开 `index.html`。

原始 stats/log/INI、TEA/DIP、规范 profile 及本机 `xs-perf` / Dashboard 工具齐备时，
保持完整的外部图表、PC 对照、连续叙事与看板导出。缺少原件或在 `experiment.json` 中
设置 `use_xs_perf=false` 时，使用自包含 SVG 贡献图、CPI 图和统计表，无需外部工程。
生成不会启动仿真或编译；物理成本和缺测归因保持未知。临时文件遵循 `TMPDIR`。

## 目录与数据约定

本文中的路径和命令以仓库根目录为工作目录。`data/history_sources.json` 是原实验
环境的配置，包含生产 SSH 主机、历史导出、GEM5、论文数据库、缓存和报告目录；
在其他环境使用前先修改这些路径，并在 `history build --config ...` 指定配置。
`build --offline` 需要此前已抽取的稳定生产投影和配置中的本地历史数据源。
源码中保留的节点与绝对路径描述现有实验环境，并不随安装自动部署这些依赖。

`experiments/hawkeye/` 和 `baselines/` 保留可审阅的规格、manifest、正式测量账本和
审计摘要；SQLite、原始仿真产物、构建目录和发布过程文件不进入版本控制。
两份超限的 gobmk DIP PC 明细 CSV 保留在原工作区，不再跟踪；其摘要仍在仓库中，
完整明细可由原始证据重新生成。既有提交历史保持原样。
