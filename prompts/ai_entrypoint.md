# 给 AI 的统一入口

适用于能够读论文、编辑代码和执行命令的 AI 助手。用户只需提供 2～4 项直观信息：

1. 论文 PDF、链接或优化想法。
2. 标题（可从来源推导）。
3. 可选目标或约束。
4. 可选实验 ID（默认从标题生成）。

用户无需填写 dataset、baseline_ledger、build_info、配置变化或观察计数器。后续细节由 AI 自主完成，并遵守当前用户授权范围。

## 建项

在仓库根目录运行：

```bash
xs-paper-flow start --paper papers/my-paper.pdf --title "我的优化论文" \
  --id my-paper --goal "不增加硬件状态，先跑 29 点快筛"
```

也可使用 `--request request.json`：

```json
{"paper": "papers/my-paper.pdf", "title": "我的优化论文", "goal": "不增加硬件状态"}
```

CLI 参数覆盖 request 字段。`--subsystem` 默认为 `auto`，`--experiment-dir` 默认为 `experiments/<paper_id>`。标题和 ID 可以推导，保留有意义的名称即可。命令生成 experiment.json、paper_spec.json、flow_config.json 和 ai_task.md；不会自动运行实现或仿真。

Feature 数据库**默认关闭**，不属于正式流程的依赖。不要求查询或构建任何历史库；仅用户显式设置 `use_history_db=true` 或传入 `--with-history-db` 时参考可选历史上下文。

若任务要求 GEM5 → RTL 落地或继续迭代获得 RTL 收益，建项加 `--target rtl`，已有 GEM5 实验作为只读来源。执行 `prompts/rtl_implementer.md` 与 `docs/rtl_migration.md`，参照 `docs/examples/clean_first_plru.md`；生成的是 `rtl_plan.json / rtl_rounds.json`。下述五步及固定窗口属于默认 GEM5 链路。RTL 在编辑实现前必须通过契约/成本预审，之后按 Tier 0–3 推进；未达标不得首版结案，须诊断、可证伪假设、正交消融，直到正式增益或严格有界止损。`ready_for_ci` 不能冒充正式验收。

## AI 接手后的五步动作

1. **读论文、填规格。** 读取原始论文与作者实现，按目标子系统核对真实香山实现。完善 paper_spec.json 的 sources、target_subsystem、observations、hypothesis、expected_signals、stress_points、guard_points、硬件状态成本及可证伪主张。计数器采用实际名称，未知测量保持 null。`spec` 只校验契约，模板可通过契约不代表完成语义审阅。
2. **隔离实现并编译。** 先检查现有 Git 状态及 worktree，遵循任务的隔离要求和最小充分修改。保留原始基线，实现可关闭的机制及必要观察计数器，完成编译与有意义的实现单测。生成 build_info.json，包含 git_sha、binary、build_receipt、source_patch；构建回执必须有 complete=true、成功的 unit_build 和 unit_tests。路径指向真实产物，不捏造结果。
3. **补齐执行参数。** 从环境变量或仓库 env.json 获取共享配置，完善 experiment.json 的 worktree、dataset、baseline_ledger、build_info、config_script。填入 off 和 v1 等候选的 args、declared_config_changes、observer_counters，核对差异与 paper_spec 的允许列表。可修改 subsystem、query、common_args、nodes、max_jobs、use_xs_perf；保持 paper_id、experiment_dir 稳定，agent_auto_accept=false。无 variants 时只有 off 占位，须先补候选。
4. **推进七阶段。** 依次执行 spec、freeze、gate1、evaluate、diagnose、adapt、finalize；先核验来源与规格，冻结二进制/源码/profile 身份，验证同二进制基线及机制活动，再按 29/55/145 点漏斗评测。适配以新声明的候选及实测证据推进。若环境缺项，补齐明确报错的字段；若 Gate 失败，诊断证据，不绕过审计。
5. **输出离线战报。** 根据真实账本和诊断生成 report-pack，核验正负贡献、覆盖范围及独立审计，交付可离线打开的 index.html、证据与限制说明。缺少外部图表工具可用内置 SVG/CPI/统计表，不能伪造归因或物理面积、功耗、时序数据。

```bash
xs-paper-flow paper-stage --experiment experiments/my-paper/experiment.json spec
xs-paper-flow flow --config experiments/my-paper/flow_config.json \
  --state experiments/my-paper/flow_state.json
xs-paper-flow report-pack --experiment-dir experiments/my-paper --output-dir reports/my-paper
```

流程配置中的固定回执支持 AI 在立项后补充候选；已经开始执行后，不得通过替换身份覆盖已有测量。`flow` 可恢复同一配置；`adapt` 汇集已声明候选供审阅，不自动编造新实现。

## 一次性环境设置

仓库根的 `env.json` 可使用 XS_DATASET、XS_BASELINE_LEDGER、XS_WORK_ROOT、XS_RUNTIME_DIR、XS_CHECKPOINT_ARCHIVE，后两项分别用于运行产物与规范 checkpoint/profile。AI 也可设置 XS_WORKTREE、XS_BUILD_INFO，或直接在 experiment.json 写对应字段。

优先级为实验显式字段 → 进程环境变量 → env.json。相对路径以工具仓库根为基准，生成的仓库内路径以相对形式保存。设置共享根、runtime、archive 后重新启动命令，让进程加载新环境。详细格式见 docs/usage.md。

## 执行纪律

- 12 节点合规池：node029、node030、node031、node032、node034、node036、node037、node038、node039、node040、node041、node042。
- **严禁向 node033、node035 调度 GEM5 / RTL / NEMU 等仿真。** 遵循 runner 的资源准入、每节点限制和任务总并发限制。
- 正式窗口为原生 20M warmup + 20M ROI、seed1、DiffTest、mem-dedup、TEA/DIP；子集估计与不同 profile、窗口分开。
- 29/55 点不能全量签核；保持 full_signoff=false，未知项保持 null。
- 始终 agent_auto_accept=false；通过审计的候选仍需人工决定是否接受。
- 用户当前的零仿真、目录、网络及节点限制优先约束上述操作；不得因为任务书描述后续步骤而越过授权。
