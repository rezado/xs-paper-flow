# xs-paper-flow

从论文中寻找能在当前香山基线上带来净性能收益的机制。默认用 GEM5 探索，按需迁移 RTL。以 Markdown 交付结论和证据，可选 HTML 图表。

Python 3.11+，核心仅依赖标准库：

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
```

免安装可用 `PYTHONPATH=src python3 -m xs_paper_flow ...`。实际实现/评测使用已有工具链、REF、checkpoint/profile 和获准计算环境。

## 使用

从本地论文库自动选题、批量建项并续跑 GEM5，使用 [`xs-batch`](docs/usage.md#从论文库批量探索)。检索 Crossref、按名单实施或做单参数消融，使用 [`xs-paper-flow scout`](docs/scout.md)。两者都可以先离线建项。

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title '优化研究' --id my-paper
# RTL 任务加 --target rtl
```

标题、ID可推导，目标用 `--goal` 补充；也可 `start --request request.json`。建项只写模板，不构建或仿真。把生成的 `ai_task.md` 交给 agent，统一遵循 [通用流程](prompts/ai_entrypoint.md) 或使用[仓库技能](.agents/skills/xs-paper-flow/SKILL.md)。

模型可自主选择实现、诊断和迭代路径。首版回退时，先检查机制触发与局部获益，判断能否通过适配保留收益。已有实验可继续使用单阶段命令。

```bash
# 补齐实现、环境和规格后，运行到探索报告
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json --explore
```

GEM5 在 diagnose 生成 `paper_report.md`，RTL 在 adapt 生成 `rtl_report.md`，均位于实验目录。探索结束不代表性能验收。正式 CI 原件入账后，使用原状态去掉 `--explore` 完成最终审计。详见[通用流程](prompts/ai_entrypoint.md)。

```bash
# 已有 GEM5 诊断可离线生成 Markdown，不调度仿真
xs-paper-flow report-md --experiment-dir experiments/my-paper
# 可选 HTML 图表
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
```

角色调用共享一份通用 prompt，职责与权限按任务区分；不要求多 agent。任务书只保存本实验输入与命令，具体字段和执行契约按需查 [运行说明](docs/usage.md)、[RTL 指南](docs/rtl_migration.md)。

面向论文《Why Do Prefetchers Fail? Let Agents Answer》的 Agent 框架定位、论文映射、架构和 prefetch 工作流说明见[专项文档](docs/prefetch_agent_framework.md)。

原始证据只读，未知项保留 null，`agent_auto_accept=false`。遵循当前授权、资源和节点限制；禁止向 node033/node035 调度仿真。GEM5 29/55点为子集估计，固定测量口径不套给 RTL。正确性、性能、覆盖与物理成本分别判断。

## 可选资料与工具

[Clean-First PLRU](docs/examples/clean_first_plru.md) 与 [MDP](docs/examples/mdp.md) 是归档案例，按问题查阅；其结构、参数和成绩不作为通用要求。

Feature/history 数据库默认关闭，只有显式 `use_history_db=true` 或 `--with-history-db` 才接入。独立 `history / kb-context` 命令及环境设置见运行说明。历史 Hawkeye 资料保留在 `experiments/hawkeye/`、`docs/hawkeye_mvp/` 和[归档报告](docs/mvp_hawkeye_report.md)。

## 测试

```bash
mkdir -p "$HOME/.tmp/xs-paper-flow-tests"
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  python3 -m unittest discover -s tests -v
```

### Residual Prefetch Agent

`python3 -m xs_paper_flow prefetch-agent --help` 提供逐 PC residual 诊断、保留交错时序的 trace 切片、独立 C++ sandbox 回放、Pattern Family 校验、AI 新子预取器生成/修补、GEM5 导出及 OFF/Lite/s25 对照与 Leave-one-out 执行。Train/Screen/Holdout 用 checkpoint SHA 冻结并校验；离线通过仅允许晋级实测。输入、接口、硬件约束、完整 CLI 和证据边界见 [Prefetch Agent 框架说明](docs/prefetch_agent_framework.md)。
