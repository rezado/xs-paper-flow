# xs-paper-flow

面向香山 RTL / 微架构同事的论文优化评估工具：把论文想法落到 GEM5 实现与评测，
查历史 Feature 的真实收益与回退，再把结果做成可离线阅读的 TEA/DIP 可视化战报。

- **论文自动实现与评测**：论文规格 → 隔离实现 → Gate1 → 29/55/145 点递进评估 → 诊断适配 → 独立审计；支持断点恢复。
- **历史性能 Feature 数据库**：汇总 RTL / GEM5 历史，按子系统、代码改动或性能指纹找相似优化、敏感程序与回退哨兵；查询无需新增仿真。
- **离线可视化战报**：自动发现基线与候选变体，展示正负贡献、TEA/DIP 归因及历史背景，导出自包含 HTML/SVG。

正式评测使用原生 20M warmup + 20M ROI、seed 1、DiffTest 和 mem-dedup。
29/55 点成绩明确标为子集估计，未测值保留 `null`；所有流程保持 `agent_auto_accept=false`。

## 安装

Python **3.11+**，核心包仅依赖标准库。在仓库根目录执行：

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
xs-paper-flow --help
xs-hist --help
```

也可免安装运行：`PYTHONPATH=src python3 -m xs_paper_flow --help`；
`xs-hist ...` 等价于 `python3 -m xs_paper_flow history ...`。
实际仿真需 GEM5、checkpoint/profile、REF、SSH 计算节点及 xs-perf；历史建库需已有
历史数据源；战报可仅用账本与诊断生成，完整 TEA/DIP 图表另需原件与分析工具。当前配置含原实验环境路径，使用前
按[运行指南](docs/usage.md)配置，工具安装本身不包含这些数据与外部工程。

## 新论文通用流程

准备 `paper.json`（完整示例见[运行指南](docs/usage.md)），声明论文信息、基线、数据集、
构建回执及 `variants`，然后执行：

```bash
xs-paper-flow init-paper --config paper.json
xs-paper-flow flow --config experiments/stride-prefetch-lite/flow_config.json \
  --state "$HOME/.tmp/xs-paper-flow/stride-state.json"
# 也可单步执行：prior / freeze / gate1 / evaluate / diagnose / adapt / finalize
xs-paper-flow paper-stage --experiment experiments/stride-prefetch-lite/experiment.json prior
xs-paper-flow kb-context --mode prior --query "stride prefetch" --subsystem l2_cache_prefetch \
  --output "$HOME/.tmp/xs-paper-flow/history_prior.json"
xs-paper-flow report-pack --experiment-dir experiments/stride-prefetch-lite \
  --output-dir "$HOME/.tmp/xs-paper-flow/stride-report" --variants off v1
```

立项与诊断阶段自动生成历史先验与性能指纹反查上下文；知识库优先探测本仓库
`data/history_knowledge_contextual.sqlite`，再查 `data/history_knowledge.sqlite`，始终只读。
缺库不阻断流程。旧基线近零、过期和未知机制证据不能直接用于剪枝。
`report-pack` 支持两个或多个变体，自动选择代表赢家与退化点；缺原始 TEA/DIP
文件时保留自包含 SVG 贡献图、CPI 与统计表。原有 Hawkeye MVP 命令保持兼容。

## 四条核心命令

```bash
# 1. 按配置推进论文实现、评测、诊断和审计（先准备本机配置）
xs-paper-flow flow --config /path/to/flow_config.json --state "$HOME/.tmp/xs-paper-flow/flow_state.json"

# 2. 只读抽取已有历史，构建本地 Feature 知识库
xs-hist build --config data/history_sources.json

# 3. 查询相似 Feature 及其实测表现
xs-hist similar --query "L2 预取与缓存替换" --json

# 4. 将已完成的 Hawkeye 三组实验打包为离线战报
xs-paper-flow report-pack --experiment-dir experiments/hawkeye --output-dir "$HOME/.tmp/xs-paper-flow/report-pack"
```

导出可双击打开的离线交互站点和深度图文报告：

```bash
PYTHONPATH=src python3 -m xs_paper_flow history web \
  --db data/history_knowledge.sqlite --out reports/feature-db-web
```

将整个输出目录复制到本机，直接打开 `index.html`；页面通过本地数据脚本加载，
不依赖网络或 CDN。六个板块包含筛选、相似检索、配置与 29 程序下钻、
敏感度热力图、历史趋势和设计洞察。`report/feature_db_deep_report.md`
与 `report/assets/` 可单独阅读或分享。源数据库以 `mode=ro` 打开。
可加 `--serve --host 127.0.0.1 --port 0` 预览（打印实际端口），
或加 `--no-report` 仅导出交互站点。历史条件、子集与换切片边界不会自动变成收益结论。

`history` 还提供 `prior`、`workload`、`targets`、`rank-experiment`、`catalog`；
参数与示例见[运行指南](docs/usage.md)。战报可加 `--history-context` 嵌入历史背景，
生成后直接打开输出目录的 `index.html`。

## 目录

| 路径 | 内容 |
| --- | --- |
| `src/xs_paper_flow/` | 评测与审计、历史 Feature 库、离线战报和 CLI |
| `tests/` | 标准库 unittest 与合成数据夹具 |
| `prompts/` | 论文分析、实现、诊断、独立审计四种角色模板 |
| `baselines/` | 冻结基线注册与移植 manifest |
| `experiments/hawkeye/` | Hawkeye 规格、测量账本、诊断与审计证据 |
| `data/` | 数据源配置与来源快照；SQLite 数据库由本地维护 |
| `docs/` | 运行指南、实验报告与归档过程记录 |
| `scripts/` | 构建产物清理辅助脚本 |

[Hawkeye 实验报告](docs/mvp_hawkeye_report.md)记录了实际结果和限制：OFF 完成 145 点，
v1/v2 各完成 29 点，均触发预设停止条件，候选没有全量签核。

## 测试

```bash
mkdir -p "$HOME/.tmp/xs-paper-flow-tests"
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -v
```

数据库、构建产物和临时目录由 `.gitignore` 排除；仓库保留可审阅的实验摘要与审计记录。
