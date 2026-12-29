# xs-paper-flow

一份通用自主探索 Prompt，加一个共享论文/实验账本和独立实时看板。AI 负责研究判断，构建、仿真、诊断与 CI 使用目标工程已有工具。Python 3.11+，账本、看板与非 PNG 输出只依赖标准库。PNG 另需 Pillow（可选安装 `.[png]`）、fontconfig 与中文字体。

源码入口 `./scripts/xpf` 可从任意工作目录调用；可选安装后使用 `xpf` / `xs-paper-flow`。全局 `--home` / `--db` 放在子命令之前。

## 日常探索

首次查询和跨节点接续前，核对 `hostname -s`、`git worktree list --porcelain`、实际提交与任务绑定的数据库路径。同名目录可能不互通。`open27` 曾看不到关联的 `/nfs/home/share/perf-explore`，可在准入后的 `node029`、`node030` 或 `node031` 复查挂载。本仓库默认使用独立的 `/nfs/home/share/xs-paper-flow`。缺库时先核实挂载，禁止用 `init` 代替排查。

`query/list/show/stats/verify` 和看板只读已有数据库，无需创建目录或写锁。写入及 `init` 需要数据库目录写权限。若跨节点 SQLite 文件锁或缓存一致性无保证，请由可见节点在所有写入停止且无待恢复日志时复制一致快照，核对源文件复制前后与副本的 SHA-256，再用 `./scripts/xpf --home "$HOME/.tmp/xpf-snapshot" --db "$HOME/.tmp/xpf-snapshot/exploration.sqlite3" stats` 等只读命令。快照不含外部原件。

已有论文时先 `paper --path ... --title ...`，再将返回的 ID 传给 `start --paper-id ...`。从瓶颈入手则先 `start`，诊断后 `paper`，再用 `update run` 关联。固定任务用 `show runs <id>` 与 `show papers <id>` 接续。历史检索按单字段连续子串匹配，分开查短关键词，长句未命中的提示写到 stderr。

```bash
./scripts/xpf query Clean-First
./scripts/xpf start --id cache-study --title "缓存瓶颈探索" \
  --goal "先诊断残余，再验证最小机制；填写实际预算" --worktree /绝对路径/GEM5-worktree
./scripts/xpf iterate --id cache-v1 --run cache-study --variant D2 \
  --hypothesis "分区可减少bank冲突" --expect "replay/KI和代表点CPI同时下降"
./scripts/xpf update iteration cache-v1 --data @/绝对路径/result.json
./scripts/xpf update run cache-study --data '{"status":"completed","lessons":"适用条件、失败坑点及下一步"}'
```

`start` 立即入账，在共享 `runs/<id>/ai_task.md` 生成含完整 Prompt 的任务书，绑定实际 home/DB、run id、目标、瓶颈与工作区。已有任务直接继续更新。每个新变体使用新 id 与 `--parent <父轮id>` 保留谱系；run 也支持 `--parent`。同一 id 的更新保留事件快照，相同内容不重复生成事件。任务书已有时不覆盖。

核心入口是 [自主探索 Prompt](prompts/ai_entrypoint.md)：先查库与冻结基线 → TEA/DIP/stats 残余和条件上界 → 论文机制/基线差异/MVP → 正确性与生效度 → 逐 workload 正负贡献 → 根据根因演进或止损 → 全范围验证并即时入账。[案例来源](docs/cases.md) 和 [结构化案例](docs/history.json) 保留预取、Berti、Clean-First 与 L1D 的真实证据边界。

```bash
./scripts/xpf paper --title "论文标题" --path /绝对路径/paper.pdf \
  --subsystem cache --insight "核心机制、基线差异、最小落点及冲突" --survey-status reviewed
./scripts/xpf update run cache-study --data '{"paper_id":"返回的paper id"}'
./scripts/xpf list papers --limit 100 --offset 0
./scripts/xpf list iterations --run cache-study
./scripts/xpf show runs cache-study
```

同一 PDF 按 SHA-256 去重，`metadata_json.source_paths` 累计去重后的绝对路径，兼容字段 `source_path` 保留最近一次导入路径。只有元数据时可不传 `--path`。实验状态为 running/completed/promising/rejected/blocked，completed 表示实验结束，正式采纳需另有验收证据。

`--data` 支持 JSON 对象或 `@绝对路径`。运行用 `provenance`，迭代用 `evidence`，论文用 `metadata`。合法字段见 `./scripts/xpf update --help`。`show` 返回的 `metrics_json` 是 JSON 字符串，更新会整体替换该字段。协调并发修改后先解码合并，再提交完整对象。

```bash
patch=$(./scripts/xpf show runs cache-study | python3 -c '
import json, sys
metrics = json.loads(json.load(sys.stdin)["metrics_json"])
metrics["scope"] = "debug"
print(json.dumps({"metrics": metrics}))') &&
./scripts/xpf update run cache-study --data "$patch"
```

完整结果示例见 Prompt。路径存绝对路径，时间为 UTC，收益用小数并记录 scope、baseline/candidate 身份、seed/ROI/点集/权重口径；未测值用 null。

## 评估与报告

探索评估、排序和结论采用完整 `0.3cov`（145 点官方加权计分），优先目标仓库 CI。分支未推或 CI 无法排除 `node033`、`node035` 时，只能在合规节点用官方 runner 和计分器跑完整清单，标注非 CI 和 `evidence.ci_run: null`。子集仅用于调试、`OFF == CLEAN` 与激活检查。`1.0cov` 必须走目标仓库 CI。

按 [报告标准 v1.2](docs/report_standard.md) 交付中文报告，保留英文计数器、stat、事件与配置原名。`plot-spec` 离线生成同源四列单表，不连接账本。输入格式、汇总复算、工程溯源与发布检查见标准。

```bash
./scripts/xpf plot-spec spec.json --out-png spec.png --out-xlsx spec.xlsx \
  --out-lake-html spec.html --out-md spec.md
```

## 轻量共享存储

默认目录 **`/nfs/home/share/xs-paper-flow/`**：

```text
exploration.sqlite3       论文、探索、迭代与少量核心事件
papers/<sha256>.<ext>     真实论文及其摘要/索引；仅此类历史文件复制
runs/<id>/ai_task.md      新探索任务书；原始实验产物优先保留外部路径
migration/*.json          有界摘要导入清单和论文 SHA256 校验清单
validation/              实际交付的少量验证证据（如有）
```

历史实验目录、CSV、stats 和日志只保存原始绝对路径引用。没有 `archive/` 和逐文件 `artifacts` 表。迁移时原件保持只读，独立看板不接入或修改外部看板。

路径优先级：`--home/--db` > `XS_PAPER_FLOW_HOME/XS_PAPER_FLOW_DB` > 默认值；`--db` 只覆盖 SQLite 位置。隔离例：

```bash
./scripts/xpf --home "$HOME/.tmp/xpf-isolated" --db "$HOME/.tmp/xpf-isolated/exploration.sqlite3" init
```

共享目录使用继承组权限 2770，文件 0660。NFS 使用 SQLite DELETE journal + synchronous=FULL；写入用原子 mkdir 创建 `<db>.lock/` 并记录 `owner.json`。读取用 `mode=ro` 和 SQLite 共享锁，同一事务内读取一致快照。持久性仍依赖共享存储的原子目录、缓存一致性和落盘保证。

锁等待超过 30 秒明确失败，不按年龄抢锁。崩溃后先核实 owner 的 host/PID 已退出、所有访问方均已停用该锁，再把遗留锁移至 `~/.tmp`，重试由 SQLite 恢复回滚日志。迁移使用同样不自动抢占的 `<home>/migration.lock/owner.json`。

| 表（schema v2） | 内容 |
|---|---|
| papers | 标题、本地文件、核心洞察、适用模块、调研状态、论文哈希与来源 |
| runs | 论文关联、父探索、目标/瓶颈/假设、状态、根因/教训、指标和原件路径 |
| iterations | run、直接父轮、变体、可证伪观测、指标、根因/教训、证据与原件路径 |
| events | 上述三类记录实际创建/更新的快照；无文件事件 |
| imports | 来源、导入起止、摘要数量和显式错误 |

外键、状态和谱系校验阻止悬空引用、跨 run 父轮及循环。默认每页 100 条，limit 1–1000，可用 offset 分页；query 搜索三个核心表中的结构化摘要、指标及原始路径。

## 迁移与校验

```bash
./scripts/xpf migrate \
  --root /nfs/home/wujiabin/work/xs-paper-flow \
  --root /nfs/home/wujiabin/work/xs-paper-flow-wt-paper-opt-20261221 \
  --root /nfs/home/wujiabin/work/xs-paper-flow-wt-pr-explore-20261221 \
  --root /nfs/home/wujiabin/work/xs-paper-flow-wt-shared-core-20261222/docs/history.json
./scripts/xpf verify --full
./scripts/xpf stats
```

只复制 `papers/` 中 PDF、Markdown、文本摘要和 JSON/BibTeX/CSV 索引，排除代码与符号链接；单附件最多 16 MiB、每来源论文总量最多 32 MiB，超限明确报错。每次复制验证源稳定性和目标 SHA256；内容寻址保留旧论文版本。

实验导入只探测根目录、`experiments/` 各任务、明确声明的嵌套 experiment（最多两层）与 `reports/`/`baselines/` 一级任务的已知摘要。识别 experiment/paper_spec、experiment_summary、mvp_summary、eval_ledger、diagnosis、analysis、summary、measured145、audit145 等 JSON；根目录及任务 findings 最多取 6000 字符摘要。单摘要最多 8 MiB，只保留聚合指标，剔除内嵌 points/frames/runs 等明细并限制字段长度；不递归扫描 variant、raw、仿真运行目录。未知格式保持原处；损坏 JSON 或超限会写入清单并返回非零。

`docs/history.json` 是人工核对过的报告摘要（papers/runs/iterations）；它保留来源、范围、正负结果和明确谱系，不自动从 Markdown 猜测测量值。旧 running 没有活进程证据时导入为 blocked；历史导入不等于本轮复现或正式采纳。

迁移身份由原件路径、论文内容或显式 id 决定；重复迁移不新增核心记录/事件，仅刷新 import 回执。`verify --full` 检查 `PRAGMA integrity_check`、外键及全部论文附件 SHA256，不读取或复制大实验原件。实际耗时、空间、条数与幂等结果见 [验证记录](docs/validation.md)。

## 独立实时看板

```bash
./scripts/xpf \
  --home /nfs/home/share/xs-paper-flow dashboard --host 127.0.0.1 --port 8765
```

访问启动时打印的地址。页面每 2 秒直接读取 SQLite，支持论文筛选、父探索跳转、完整单 run 迭代谱系、指标、根因/教训和实时搜索。默认本机；供可信内网访问时可显式指定 `--host 0.0.0.0`。本轮验收的临时服务测完即停。

只读 API：`/api/snapshot[?run=<id>&paper=<id>&limit=100&offset=0]`、`/api/search?q=<query>`、`/api/record?table=runs&id=<id>`，以及 `/api/papers`、`/api/runs`、`/api/iterations?run=<id>`、`/api/events`、`/api/imports`。清单支持 limit/offset，保留原有数组响应，`X-Total-Count` 响应头给出筛选后总数。响应禁用缓存。首页按更新时间倒序翻页。快照的 limit/offset 仅用于 runs（默认 100 条），`run_total` 是论文筛选后的总数，`run_limit`、`run_offset` 标记当前页，`counts.runs` 仍是全库总数。选中 run 始终返回完整迭代谱系。通过 CLI 写入后 API 下一次请求可见，页面下一次轮询可见。

## 验证

```bash
mkdir -p "$HOME/.tmp/xs-paper-flow-tests"
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  python3 -m unittest discover -s tests -v
# 已有 Playwright 和 Chromium 时；默认使用 ~/.tmp 中隔离账本并清理：
TMPDIR="$HOME/.tmp/xs-paper-flow-tests" node tests/verify_dashboard.cjs
```

可用 `XPF_PLAYWRIGHT` 指定本地 Playwright 模块路径。仅使用默认隔离模式，勿将测试指向生产目录。`--out <~/.tmp 下目录>` 保存报告和清理后的页面截图。

单元/集成测试覆盖 CLI、20 个独立写进程、轻量迁移、4 GiB 稀疏原件不复制、跨 worktree 幂等、坏摘要、论文损坏、谱系、NFS 锁与真实 HTTP。所有临时文件使用 `~/.tmp`，不启动微架构仿真。旧调度/角色/静态看板实现可在 Git 基线 `ae40e050d599a8e37eb9d0c5900dce503f81c6f6` 查看。
