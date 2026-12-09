# xs-paper-flow

把论文或优化想法交给 AI，完成香山目标子系统的规格、GEM5 探索、RTL 迁移、诊断迭代与独立审计。GEM5 输出离线战报，RTL 输出有范围的收益/止损报告。默认关闭 Feature 数据库，无需先建库或查询历史。

用户只需提供 **论文 PDF / 链接 / 想法、标题**，可选补充目标或约束。底层数据集、基线账本、编译回执和配置参数由 AI 接手后补齐。

## 安装

Python **3.11+**，核心包仅依赖标准库。在仓库根目录执行：

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
xs-paper-flow --help
```

免安装使用 `PYTHONPATH=src python3 -m xs_paper_flow ...`。实际实现与评测还需要本地 GEM5、REF、checkpoint/profile 和获准计算环境；安装不会部署这些依赖。

## 极简入口：给 AI 用

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title "我的优化论文" \
  --id my-paper --goal "不增加硬件状态，先做 29 点快筛"
```

`--id`、`--goal` 都可省略；标题也可由 PDF 文件名或想法文字推导。命令只创建项目，不编译、不启动仿真。默认生成 `experiments/<paper_id>/` 下的四个文件：

- `experiment.json`：核心输入，`use_history_db=false`，环境路径可以暂缺。
- `paper_spec.json`：待 AI 填写的规格模板。
- `flow_config.json`：七阶段通用流程，从纯规格校验 `spec` 开始。
- `ai_task.md`：AI 的五步接手任务、可修改字段及执行纪律。

把生成的 `ai_task.md` 和[AI 入口操作手册](prompts/ai_entrypoint.md)交给任意 AI 助手。AI 负责读论文、核对实际香山实现、完善规格、隔离实现并编译、补参数与观察计数器、推进流程和制作战报。

也可只写极简 `request.json`：

```json
{"paper": "papers/my-paper.pdf", "title": "我的优化论文", "goal": "不增加硬件状态"}
```

```bash
xs-paper-flow start --request request.json
```

## 极简 JSON 与正式流程

已有实验 ID 时，`init-paper` 同样无需底层路径：

```json
{"paper_id": "my-paper", "title": "我的优化论文", "variants": {"v1": ["--my-flag=4"]}}
```

```bash
xs-paper-flow init-paper --config paper.json
# AI 补齐规格、实现与环境之后：
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json
xs-paper-flow report-pack --experiment-dir experiments/my-paper \
  --output-dir reports/my-paper
```

`variants` 可完全省略，默认只有 `off` 基线占位；AI 增加候选后才能正式评测。简写参数列表自动展开，原完整 dict 格式继续支持。环境可通过仓库根的可选 `env.json` 或 `XS_DATASET`、`XS_BASELINE_LEDGER` 等变量一次配置；路径存在性延迟到 `freeze` / `gate1` 校验，详见[运行指南](docs/usage.md)。

七阶段执行 `spec → freeze → gate1 → evaluate → diagnose → adapt → finalize`。正式测量保持原生 20M warmup + 20M ROI、seed1、DiffTest、mem-dedup 与 TEA/DIP。29/55 点只作子集估计，不能全量签核；未知数值保持 `null`，始终 `agent_auto_accept=false`。只允许 `runner.NODES` 的 12 节点，严禁向 `node033` / `node035` 调度仿真。

战报从真实账本发现基线和候选，展示正负贡献与覆盖；缺少外部分析工具时使用自包含 SVG、CPI 图和统计表。复制整个输出目录即可离线打开 `index.html`。

## GEM5 → RTL：探索直到明确收益

```bash
xs-paper-flow start --target rtl --paper 'GEM5 原型 / PR / 优化想法' \
  --title 'RTL 低开销重构' --id rtl-policy
```

复用七阶段，生成架构契约与成本预审计划、逐轮证据模板和 AI 任务书。先审查真实 RTL 协议/分配/时序，优先复用现有元数据做 0-bit 方案；通过 Tier 0 功能编译、Tier 1 收益/对抗微基准、官方基线 **0-cycle 全帧对齐**、Tier 2 固定切片消融后，才建议进入授权的 Tier 3 官方 CI。阶段命令只校验证据，不自动构建、仿真或触发 CI。

弱收益、负收益和高成本必须回到诊断与最小消融；正式净收益、机制上界证伪或冻结预算耗尽各有独立结论。`ready_for_ci` 不代表完成，预算止损不代表机制无效。详见 [RTL 运行指南](docs/rtl_migration.md)、[RTL 角色手册](prompts/rtl_implementer.md) 与 [Clean-First PLRU 完整案例](docs/examples/clean_first_plru.md)。案例保存真实分母、历史回执与未核实 CI 的证据边界。

## 独立可选模块：history / kb-context

这些工具默认不接入 `start`、`init-paper`、`paper-stage` 或 `flow`，不会自动探测、加载 Feature 库，也不生成 `history_prior.json` 或 `diagnosis_history_context.json`。

只有配置显式设置 `"use_history_db": true`，或给 `start` / `init-paper` 加 `--with-history-db`，才启用自动历史上下文。启用后可用 `history_db` 指定库，省略则只读探测本仓库的历史库；缺库返回原因。`paper-stage prior` 是独立手动查询动作。

```bash
xs-hist build --config /path/to/history_sources.json
xs-hist similar --query "目标子系统的优化机制" --json
xs-paper-flow kb-context --query "优化机制" --subsystem frontend --output history_prior.json
xs-hist web --db data/history_knowledge.sqlite --out reports/feature-db-web
```

`xs-hist` 等价于 `xs-paper-flow history`。历史工具保留 Feature 检索、工作负载敏感度、历史排名和离线网站功能；可通过 `report-pack --history-context <file>` 显式加入背景。旧基线近零或过期证据不能直接剪枝。

## 目录与测试

`src/xs_paper_flow/` 为代码，`prompts/` 为 AI 入口与角色手册，`tests/` 为离线合成夹具测试，`scripts/` 为维护工具；本地 `env.json`、数据库及构建产物不进入 Git。

历史 Hawkeye 资料保留在 `experiments/hawkeye/`、`baselines/`、`docs/hawkeye_mvp/` 和[归档报告](docs/mvp_hawkeye_report.md)，`mvp.py` 及其报告兼容接口继续保留。

```bash
mkdir -p "$HOME/.tmp/xs-paper-flow-tests"
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  python3 -m unittest discover -s tests -v
```
