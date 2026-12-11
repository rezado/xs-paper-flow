# xs-paper-flow

把论文或优化想法交给 agent，完成香山目标子系统的规格、GEM5 探索、效果分析和 RTL 实现。用户提供来源、目标与约束，agent 补齐环境和实验参数。

Python 3.11+，核心仅依赖标准库：

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
```

免安装可用 `PYTHONPATH=src python3 -m xs_paper_flow ...`。实际实现/评测使用已有工具链、REF、checkpoint/profile 和获准计算环境。

## 使用

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title '优化研究' --id my-paper
# RTL 任务加 --target rtl
```

标题、ID可推导，目标用 `--goal` 补充；也可 `start --request request.json`。建项只写模板，不构建或仿真。把生成的 `ai_task.md` 交给 agent，统一遵循 [通用流程](prompts/ai_entrypoint.md) 或使用[仓库技能](.agents/skills/xs-paper-flow/SKILL.md)。

工作循环为 **定义 → 实现/测量 → 解释/决定**。根据实际问题选择观测与实验，分析记录复用现有产物。

| 执行后端 | 默认阶段 | 输出 |
|---|---|---|
| GEM5 | spec → freeze → gate1 → evaluate → diagnose → finalize | 离线分析；最终性能验收优先使用正式 CI |
| RTL | 上述阶段，finalize 前增加 adapt 逐轮决策 | 有范围的收益/停止报告；最终性能验收优先使用正式 CI |

本地结果用于预筛和诊断。正式 CI 不可用、未完成或原始产物不全时，性能验收保持“待 CI”；agent 执行规则见[通用流程](prompts/ai_entrypoint.md)。

```bash
# agent 补齐规格、实现及环境，并收齐最终验收所需的 CI 原件后
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json
# GEM5 离线报告
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
```

角色调用共享一份通用 prompt，职责与权限按任务区分；不要求多 agent。任务书只保存本实验输入与命令，具体字段和执行契约按需查 [运行说明](docs/usage.md)、[RTL 指南](docs/rtl_migration.md)。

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
