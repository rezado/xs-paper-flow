# 2026-12-22 交付验证

本记录对应收尾提交前的验收快照：worktree 为 `/nfs/home/wujiabin/work/xs-paper-flow-wt-shared-core-20261222`，分支 `refactor/shared-core`，基线为 `ae40e050d599a8e37eb9d0c5900dce503f81c6f6`。当时变更尚未提交；完整状态和 worktree 清单保存在共享 `validation/git-status.txt`、`validation/git-worktrees.txt`。该次验收保留了两个登记 worktree，未执行 reset/stash/checkout 或修改原仓库。

原结构有 68 个受控文件、32 个 Python 模块；当前交付 18 个文件、5 个 Python 模块。保留 `scripts/xpf`、CLI、store、migrate、dashboard、HTML 页面、唯一核心 Prompt（包内链接复用）、skill、README、案例摘要与测试。移除重复调度/角色封装、静态看板、大量旧验收包装和重复文档；旧实现仍可从 Git 基线和只读原目录查看。

## 共享存储与迁移

共享根目录 `/nfs/home/share/xs-paper-flow/` 目前约 **9.8 MiB 实际占用**，SQLite 文件 **2,588,672 bytes（2.47 MiB）**。旧 `archive/`、旧大数据库及迁移锁已清理；没有新的 GB 级副本。保留目录只有 `papers/`、`runs/`、`migration/`、`validation/` 与数据库。

论文附件共 8 份：6 PDF + 2 文本摘要，总计 5,782,267 bytes。复制来源均为 `/nfs/home/wujiabin/work/xs-paper-flow/papers/`，排除了代码、符号链接和历史图表 PDF。其他实验文件仅保留原件绝对路径。

| 表 | 真实记录数 | 结构 |
|---|---:|---|
| papers | 10 | 6 篇有本地 PDF，4 条元数据；标题/洞察/模块/来源 |
| runs | 35 | 目标/瓶颈/假设、父探索、论文、根因/教训、路径 |
| iterations | 195 | 父轮、变体、预期、聚合指标、范围/身份、证据路径 |
| events | 264 | 核心记录创建/更新的快照；无逐文件事件 |
| imports | 4 | 三个历史工作区和一份人工核对的案例摘要清单 |

有界迁移只读取已知 JSON 摘要与 findings 摘录，不遍历原始 run 树，不建立 artifacts 表，不复制实验 CSV/日志。报告中的同一变体在不同摘要文件下是有来源身份的独立历史快照；历史状态不能代替当前运行或正式验收。

最终重复迁移 **0.726 秒**，四来源 changed 均为 0，前后各表计数和事件版本 264 完全一致。执行完整 `PRAGMA integrity_check` 返回 `ok`，外键检查零错误，8 份论文附件完整 SHA256 校验通过。没有遗留数据库锁或 migration.lock。

## 独立看板实测

启动命令：

```bash
/nfs/home/wujiabin/work/xs-paper-flow-wt-shared-core-20261222/scripts/xpf \
  --home /nfs/home/share/xs-paper-flow dashboard --host 127.0.0.1 --port 8765
```

最终真实测试监听随机本机端口 39159，Chromium 打开页面后，通过 CLI 创建临时论文、探索和两轮父子迭代，再外部更新状态、根因、教训。API 下一次读取即见；从写入命令启动到 API 可见约 0.36/0.21 秒，到页面自动可见约 1.94/1.78 秒（创建/更新）。页面每 2 秒轮询，无需 reload。

浏览器确认论文筛选、谱系嵌套、+0.750% 测试指标、根因/教训、搜索、打开详情后的自动更新与记录删除后的详情清空，JavaScript 错误为零。随后删除本次全部临时 papers/runs/iterations/events 和任务目录，数据库各表内容 SHA256 指纹前后均为 `72ed7d13a64a82c872ce4bf31f9d5bcaaf59725dc7048a386c8a9a50494877e2`。临时测试行均为 0，测试服务已停止、原端口不再响应，真实库保持干净。

## 测试与证据

18/18 单元及集成测试通过，覆盖 CLI 记录/查询、20 个独立进程并发写、锁超时不抢占、谱系校验、轻量迁移、4 GiB 稀疏原件不复制、跨 worktree 元数据幂等、坏摘要/非有限数/超限报告、论文附件损坏检查和 HTTP 实时读写。额外通过真实 Chromium 测试与 wheel 安装后任务书/Prompt 冒烟验证。`git diff --check` 通过；仓库未发现被禁止的网络包装命令，未启动微架构仿真。

永久验证证据位于 `/nfs/home/share/xs-paper-flow/validation/`：

- `storage.json`：大小、完整表结构、真实计数、完整性与零测试残留；
- `migration-repeat.json`：秒级迁移和四来源零变化；
- `dashboard-live.json`、`dashboard-clean.png`：浏览器验证、指纹、停服与清理后截图；
- `unittest.log`、`git-status.txt`、`git-worktrees.txt`：完整测试与 Git 回执。

测试过程的临时文件仅在 `/nfs/home/wujiabin/.tmp/`，原仓库 `/nfs/home/wujiabin/work/xs-paper-flow` 仅只读引用，未操作共享根目录以外的其他人的目录或外部看板。

核心 Prompt 为 `/nfs/home/wujiabin/work/xs-paper-flow-wt-shared-core-20261222/prompts/ai_entrypoint.md`。它要求历史检索与 TEA/DIP 瓶颈先行、条件 Oracle/上界验证、论文机制与基线差异适配、MVP 正确性/生效度、逐 workload 正负拆分、根因决策树、组合消融和实时入账。预取案例引导先消除冗余/污染再补残余模式；Clean-First 引导先审契约、重写年龄表示，再隔离 victim/stash/WBFull touch；迁往 L1D 必须重新核对层级契约，不能套用 L3 的五点成绩。
