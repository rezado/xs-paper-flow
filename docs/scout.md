# 批量检索与 GEM5 探索

从本地目录、PDF 或索引自动筛选并按预算执行，见 [xs-batch](usage.md#从论文库批量探索)。`scout` 支持合并调研表和 Crossref 检索结果、按名单调度实现、复算已审计实验和定向消融。

## 离线建项

在仓库根目录用随附的[两篇调研表示例](examples/scout/survey.md)生成目录和任务。以下命令只读本地资料，不调用 agent 或调度仿真。

```bash
export PYTHONPATH="$PWD/src"
D="$HOME/.tmp/xs-scout-demo"
python3 -m xs_paper_flow scout discover --survey docs/examples/scout/survey.md \
  --reviews docs/examples/scout/reviews.json --out "$D/catalog.json"
python3 -m xs_paper_flow scout prepare --catalog "$D/catalog.json" --out "$D/tasks"
python3 -m xs_paper_flow scout status --queue "$D/tasks/queue.json"
```

也可以把 `catalog.json` 交给 `xs-batch discover --catalog` 重新筛选，输出到新的批次目录。

## 复查已有实验

以下[完整配置示例](examples/scout/campaign.json)引用本地调研表、论文全文、冻结基线和历史实验。这些数据不随示例提供。运行前按实际路径修改配置，并准备可读的 GEM5 构建、SPEC06 共享 checkpoint、REF、工作树以及已审计的账本。

```bash
export PYTHONPATH="$PWD/src"
D="$PWD/experiments/scout-20261214"
C="$PWD/docs/examples/scout/campaign.json"
python3 -m xs_paper_flow scout cycle --config "$C" --out "$D" --offline --run-screen --jobs 6
```

`--offline` 复用已有目录下的 catalog.json，不访问 Crossref。在线检索可单独运行 `xs-paper-flow scout discover --query "branch prediction" --since 2025-01-01 --out "$D/branch.json"`。只发送关键词、日期和过滤参数。配置中移除 until 可检索到运行当天。cycle 每个关键词最多取前 25 个结果，过滤会议、主题后按 DOI 或规范化标题去重，不能保证全覆盖。失败时保留错误和已获取条目，返回非零。

`--run-screen` 会执行已指定的真实 GEM5 测量。重跑同一目录复查已有账本，原始统计与构建必须可读。未指定时只复算归档和准备任务，不发起新仿真。不要为同一组试验另建目录重跑。同一 runner 的调度锁被占用时须等待，不能绕过资源准入。

## 新论文与实现

- `campaign.json` 中 survey 是八列 Markdown 调研表。reviews 按名称记录工程难度、直接对照和成本风险，来源是人工或 agent 的工程判断。Cohorts 列出已经有完整测量的本地实验。缺少历史数据时可省略 cohorts、baseline 和 screen，只检索、建项。
- 原表中暂无历史测量的项目生成独立 experiment、paper_spec、flow_config、ai_task 和 source，已有目录保留修改。baseline 可指定已审计的冻结 OFF 账本，从共享 profile 重建权重并核对 29、55、145 点集。新实现仍须通过同二进制 OFF 与冻结基线等价验证。单纯建项不会编译。
- 网络新线索标 P3，默认留待审阅。核对全文后可用 `scout prepare --catalog "$D/catalog.json" --out "$D/selected" --pick '<id>'` 单独建项。论文 URL 和文本仅作为资料，不能提供执行脚本。
- 需由已配置且有相应权限的 Codex 做新实现时，可用 `python3 -m xs_paper_flow scout implement --experiment "$D/tasks/ipcat-ea854ff8/experiment.json"`。也可在 cycle 添加 `--implement-count 1`，按任务队列顺序串行选择本地配置 implement_ids 中尚未调用的实验。示例名单为 BertiGO 和 IP-CaT。默认 0。工作区写权限、网络、构建与调度取决于既有执行环境。任务中断后的恢复办法见下节。角色返回 completed 不计作实测通过。
- 完整 145 点审计后，把实验路径、候选名、实际 ROI 计数器和方向加入 cohorts.json 复算。子集只用于诊断。程序不会提交 PR、触发正式 CI 或自动验收。正式验收遵循仓库通用入口。

## 实现队列与恢复

建好任务后，可只运行实现队列。下面沿用上文的 D、C，C 必须是本机审核过的配置，implement_ids 只填本次允许实现的论文 ID。命令不会自动扩展名单，也不会重新跑基线、检索或配对实验。

```bash
Q="$D/tasks/queue.json"
python3 -m xs_paper_flow scout status --queue "$Q"
python3 -m xs_paper_flow scout dispatch --config "$C" --queue "$Q" --implement-count 2
```

- 每个队列最多一个调度进程。实现尝试与修复尝试共用 `--implement-count`，按调用次数扣减。编译、链接、单测、仿真、DiffTest 或 OFF 等价失败时，在剩余预算内立即回到同一篇。新尝试从 `repair.json` 读取失败点、日志和前次诊断，修复后重新构建或复测。不要原样重发已启动的作业。
- 调度器读取 `build.json`、构建目录的 `returncode`、`eval_ledger.json` 和 `functional_equivalence.json`。原始日志与 Codex 回执冲突时，失败证据优先。仿真复测须匹配变体、切片、启动身份、原件哈希、终止原因、DiffTest、ROI 指令和周期。保留旧证据，修复后使用独立目录。
- 尚在运行、预算用尽、资源不足、预审受阻、失败原因不明或 Codex 进程异常时，队列停在当前论文。只有有依据的原文不可得或机制不适用才可暂缓并转到下一篇。进程启动遇到 EAGAIN 且无输出和回执时原地重试一次。
- 每次尝试保留 `decision.json`。其中 done 表示角色工作结束，repair 要求修复，hold 要求暂停，defer 表示有依据的暂缓。存在未解决问题时返回 1，队列输入或校验出错时返回 2。完成与暂缓都不代表性能验收。
- `status` 只读查看最新尝试，`implementations.json` 是调度时快照。重启不会跨过未解决的问题。查清旧进程和计算节点没有遗留作业后，用 `--retry-id` 指定恢复 failed、blocked 或 interrupted 的任务。旧目录保留，新轮次另写 scout_implementation.attempt-2 等目录。

```bash
python3 -m xs_paper_flow scout dispatch --config "$C" --queue "$Q" \
  --implement-count 1 --retry-id bertigo-ae5e8c3d
```

`cycle` 也支持相同的 `--retry-id` 和 `--implement-count`。仅要查看进度时使用 `status`。

## 如何解读

`scout screen` 只对有完整审计、OFF 等价、已声明且已有显式整数配置的方案探索。指定一个正整数参数及一组待测值，可按需增减切片。每点校验实际 INI 只有一处预期差异、原生终止、Difftest、checkpoint、统计与分母，整组要求观察计数器存在且有触发。每点变化按对照 CPI / 候选 CPI − 1 算，不能平均后当作 SPEC 得分。已发射任务不静默重试。

`scout score` 复用完整审计，重算每个同二进制 OFF 的加权分数，读取真实 ROI 事件。对外呈现的表位数仅是逻辑状态，事件密度仅是活动代理，能容忍的降频是固定 IPC 假设下的敏感性。未建模的训练和多端口结构、布局布线、工艺库、PVT、频率、翻转率均可能改变结论。没有综合或功耗报告时，不给出 mm²、mW 或时序签核。不得用本地结果替代 CI。

各命令参数见 `python3 -m xs_paper_flow scout --help`。报告在批次目录的 report.md，目录、成绩和任务分别在 catalog.json、scores.json 和 tasks/queue.json，定向实测在 run/screen.json。
