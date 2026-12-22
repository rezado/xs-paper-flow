# xs-paper-flow

从 paper / idea / issue / pr 输入出发，验证机制、修复与代码改动的正确性、性能和代价。默认用 GEM5 探索，按需迁移 RTL。以 Markdown 交付结论和证据，可选 HTML 图表。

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
xs-paper-flow start --input notes/idea.md --kind idea --id queue-idea
xs-paper-flow start --input changes.patch --repo ../target-repo --id patch-review
# RTL 任务加 --target rtl
```

标题、ID可推导，目标用 `--goal` 补充；也可 `start --request request.json`。建项只写模板，不构建或仿真。把生成的 `ai_task.md` 交给 agent，统一遵循 [通用流程](prompts/ai_entrypoint.md) 或使用[仓库技能](.agents/skills/xs-paper-flow/SKILL.md)。

`--input` 支持 URL、自由文本和本地 PDF / Markdown / 文本 / patch / diff / JSON；`--kind` 默认 auto，保留 `--paper` 兼容入口。repo / base_ref / head_ref / patch 可补来源上下文。默认同二进制对照；直接修改代码的 PR / Issue 可在实验配置显式使用 `cross_binary`，独立冻结与审计两侧实现，参见[运行说明](docs/usage.md)。

新实验默认从目标仓库远端默认分支获取最新主线，并在实现前冻结实际 commit；不在迭代中偷偷更新基线。

```bash
xs-paper-flow baseline --experiment experiments/my-paper/experiment.json --repository ../target-repo
```

模型可自主选择实现、诊断和迭代路径。首版回退时，先检查机制触发与局部获益，判断能否通过适配保留收益。已有实验可继续使用单阶段命令。

```bash
# 补齐实现、环境和规格后，运行到探索报告
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json --explore
```

GEM5 在 diagnose 生成 `paper_report.md`，RTL 在 adapt 生成 `rtl_report.md`，均位于实验目录。探索结束不代表性能验收。去掉 `--explore` 完成本地证据审计。GEM5 本地覆盖与正式 CI 验收分开；在实现正式 CI 原件适配之前，保持待 CI，不自动授予正式验收。详见[通用流程](prompts/ai_entrypoint.md)。

```bash
# 已有 GEM5 诊断可离线生成 Markdown，不调度仿真
xs-paper-flow report-md --experiment-dir experiments/my-paper
# 可选 HTML 图表
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
```

角色调用共享一份通用 prompt，职责与权限按任务区分；不要求多 agent。任务书只保存本实验输入与命令，具体字段和执行契约按需查 [运行说明](docs/usage.md)、[RTL 指南](docs/rtl_migration.md)。

原始证据只读，未知项保留 null，`agent_auto_accept=false`。遵循当前授权、资源和节点限制；节点池须在本地环境显式配置，并剔除禁用节点。GEM5 按冻结 profile 分层，子集仅为估计。正确性、性能、覆盖与物理成本分别判断。

## 可选资料与工具

[Clean-First PLRU](docs/examples/clean_first_plru.md) 与 [MDP](docs/examples/mdp.md) 是归档案例，按问题查阅；其结构、参数和成绩不作为通用要求。

Feature/history 数据库默认关闭，只有显式 `use_history_db=true` 或 `--with-history-db` 才接入。独立 `history / kb-context` 命令及环境设置见运行说明。历史实验、基线和报告作为本地归档保存；源码发布只包含通用流程、测试与可移植案例。

## 论文与专利检索

本地只读论文/专利库通过 `env.json` 的 `XS_PAPER_LIBRARY` 或 `--library` 接入。`start` 接收 `idea` 时自动在本地库匹配相关条目并生成 `related_literature.json`，同时在 `ai_task.md` 要求 AI 联网补充最新论文与专利；也可手动运行 `xs-paper-flow related --query "..."`（加 `--online` 才访问外网）。

在本地创建被 Git 忽略的 `env.json`，例如 `{"XS_PAPER_LIBRARY": "local/papers"}`，也可填写多个目录或索引文件组成的列表。共享库的实际位置仅写入此文件；原始资料独立备份并设为只读，检索不会改写它们。配置后无需再传 `--library`：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m xs_paper_flow related --query "berti prefetch" --limit 5
```

## 通用配置

参见 [可移植配置与研究循环](docs/portable_flow.md)。不提交个人环境的节点名、数据路径、预设 commit 或机器配置。

`env.json`、虚拟环境、缓存、数据库、`local/`、`papers/`、`baselines/`、`experiments/`、`reports/` 和 `data/` 均为本地资料，不进入 Git。新建实验仍写入上述实验目录；需要共享证据时单独交付归档，文档案例仅保留去除机器位置后的快照。

## 测试

```bash
mkdir -p "$HOME/.tmp/xs-paper-flow-tests"
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  python3 -m unittest discover -s tests -v
```
