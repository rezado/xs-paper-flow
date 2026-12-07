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
只允许 `runner.NODES` 定义的 12 个计算节点，禁止 node033/node035。全局控制器锁将本任务总并发限制到 64。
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
替换策略 INI 字段。审计同时检查 xs-perf 构建身份、真实 checkpoint/REF/restorer、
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


## 离线可视化战报

`report-pack` 从已完成的 OFF/v1/v2 实验目录组装 HTML、SVG、TEA/DIP 诊断、
数值核验和离线资源审计；不会启动新仿真或编译。当前模板针对仓库内 Hawkeye
三组对照，输入为 `mvp_summary.json`、各变体 ledger/audit，以及 v1/v2 的 diagnosis。
生成阶段仍需 ledger 指向的原始 stats/log/INI、TEA/DIP 文件和原始 profile，
仅克隆本仓库不足以重新生成完整战报。

```bash
xs-paper-flow report-pack --experiment-dir experiments/hawkeye \
  --output-dir "$HOME/.tmp/xs-paper-flow/report-pack" \
  --history-context /path/to/history_context_hawkeye.json
```

`--history-context` 可省略；提供时读取 `history rank-experiment` 导出的 JSON，
将历史同组位置、回退哨兵和理想配置空间嵌入首页。输出目录必须尚不存在。
生成后的 `index.html` 可直接离线打开，图文资源不依赖 CDN。

生成器复用 `src/xs_paper_flow/common.py` 中的 `PERF`、`ARCHIVE` 路径，
以及 `visual_dashboard.py` 中的 `DASHBOARD`、`TEMP_ROOT`。默认工作根目录为
`/nfs/home/wujiabin/work`，需本地已有 `xs-perf`、`XiangShan-Dashboard-internal`
及对应 profile/原始证据。外部分析工具所需依赖由各自工程提供。
可选的交互看板预览还需 Dashboard 的 `dist-internal`；启动方式见生成包的
`dashboard.html`，预览绑定本机地址，独立于现有生产服务。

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
