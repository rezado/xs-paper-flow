# Prefetch Agent：从残余缺失到可复核候选

框架提供逐 PC 诊断、局部 trace、可执行 C++ 回放、Pattern Family 契约、AI 生成与修补、GEM5 导出及受控消融/留出评估，并可将性能与流量审阅结果反馈给下一轮生成。生成器编写新的 C++ 子预取器；框架不从固定预取算法库拼参数。离线通过只是 GEM5 筛选的必要条件，不能证明性能收益或 RTL 时序。

方法参考《Why Do Prefetchers Fail? Let Agents Answer》（arXiv:2608.13027v2）的 S1–S6。论文使用 ChampSim，本项目使用香山 GEM5，基线、窗口、地址流和统计口径不同；本功能不宣称复现论文的收益。

| 阶段 | 模块 / CLI | 必须保留的证据 |
| --- | --- | --- |
| S1 | `prefetch_evidence.diagnose` / `prefetch-agent diagnose` | 输入 SHA、逐 PC uncovered/late/evicted-unused/demand-merged、加权缺失率、独立 TEA/DIP 影响与原生 stats |
| S2 | `slice`、`replay` | 保留交错 PC 和时间的局部切片、因果前缀训练/后缀打分、独立编译和隔离执行回执 |
| S3 | `classify`、`check-families` | `pattern_families` schema、已通过 minimal case、目标 PC、覆盖估计、预算、保护点 |
| S4 | `prefetch_search.search` / `search` | 每轮 prompt、AI 输出、源码 SHA、编译错误/回放分数、修补反馈和完整候选账本 |
| S5 | `export`、`eval-plan`、`evaluate` | 同一导出接口、OFF/Lite/s25 对照、Leave-one-out、固定身份、实际终态与 DiffTest |
| S6 | `prefetch_contracts`、`check-leakage` | 冻结 Train/Screen/Holdout、checkpoint 内容隔离、输入 SHA、Holdout 专用最终评估计划 |

## 输入与冻结

先生成并冻结 `prefetch_split`：每点有 `id`、`partition`（`train` / `screen` / `holdout`）及 `checkpoint_sha256`。三类都必须非空，点 ID 不重复，同一 checkpoint 内容不能跨分区。Screen 参与筛选和保护，属于探索集。扩大 SPEC06 点集不自动构成 Holdout。

`prefetch_inputs` 包含 split 的规范 JSON 摘要及逐次运行的 point、baseline、trace/stats/tea/dip 的绝对路径与 SHA、权重、实际退休指令数。可选数据明确用 null。诊断/切片/生成每次都校验分区和原始文件；变更输入必须建立新身份。权重由调用者按 workload 长度与切片 profile 归一，不能把采样 trace 的 miss 数当成完整 ROI 计数。

```bash
python3 -m xs_paper_flow schema prefetch_split --output "$RUN/split.schema.json"
python3 -m xs_paper_flow schema prefetch_inputs --output "$RUN/inputs.schema.json"
python3 -m xs_paper_flow schema pattern_families --output "$RUN/families.schema.json"
python3 -m xs_paper_flow validate prefetch_split "$RUN/split.json"
```

诊断的事件 CSV 列为 `tick,event,pc,vaddr,paddr,miss,late,source,secure,merged`。event 为 `demand` 或 `unused`；PC/地址允许十进制和 `0x`。GEM5 探针在 demand 命中/缺失回调中记录，默认路径为空时关闭。`late` 为需求合并进预取专有 MSHR，或探针观察到对应候选仍在 PFQ/翻译队列中；`merged` 为合并到已有 demand 的请求。unused 是未使用预取驱逐事件，只有随后观察到同一物理行的 demand miss 才归为 evicted-unused。它不等于已证明污染了另一条有用数据。

TEA 使用 ST_L1/ST_LLC 位集并集，DIP 使用 Stall cycle_weight，分别列出、不相加。没有 PC 证据的项为 null。trace 只覆盖捕获窗口；排行不能外推为完整 ROI 可节省周期。队列迟到需另有队列事件证据，不能从无记录推定不存在。

## 逐 PC 诊断、切片与 Family

```bash
python3 -m xs_paper_flow prefetch-agent diagnose \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" --output "$RUN/anomalies.json"
python3 -m xs_paper_flow prefetch-agent slice \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" --anomalies "$RUN/anomalies.json" \
  --top-k 24 --window 50000 --output "$RUN/slices"
python3 -m xs_paper_flow prefetch-agent classify \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" \
  --cases "$RUN/slices/minimal_cases.json" --output "$RUN/pattern_families.json"
```

切片保留邻近 PC、原始时间间隔和访问顺序，补充 line、per-PC delta、page；不把一个 PC 的访问人为压缩成连续周期。内置最小诊断器先在前缀学习，再在后半段检验 constant delta、delta transition、alternating delta 的下一条不同行预测。只有足够样本和后缀预测准确率通过门槛才进入 Family；未解释的 PC 保留在异常表。`prefetch-agent analyze` 可让 AI 为这些切片提出词表以外的新因果模式并编写有界可执行预测器；只有隔离回放在目标 PC 上取得真实覆盖、准确率和及时性证据后，才可经 `classify` 形成新 Family。不能把描述或编译成功当作验证。`coverage_upper_bound` 是局部因果规律的覆盖估计，不是严格 Oracle 上界或 GEM5 速度预测。可扩充新的可证伪诊断器，但不能直接填写“passed”代替运行证据。

Family 校验还要求未改动的切片、对应的目标 PC、≤8 KiB 单引擎预算与探索集保护点。结构 schema 可独立使用；带证据校验用 `check-families`。

内置模式未解释的残余可以继续交给 AI；使用输出的新 minimal case 清单重新分类，再进入 S4。

```bash
python3 -m xs_paper_flow prefetch-agent analyze \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" \
  --cases "$RUN/slices/minimal_cases.json" --count 3 --rounds 2 --output "$RUN/pc-analysis"
```

## AI 生成与独立回放

依赖 Python 3.11、`g++`、`clang++`（状态契约 AST 检查）、`bubblewrap`（`bwrap`）、已配置的 Codex CLI。候选接口在包内 `prefetch_assets/subprefetcher.hh`：纯 C++17、固定大小整数/表、`access(Access, Prediction*, capacity)`，地址单位为 64 B cache line。输入仅当前/历史 PC、地址、周期、miss/late，不包含数据值、未来地址、程序名称或评分标签。

```bash
python3 -m xs_paper_flow prefetch-agent search \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" \
  --families "$RUN/pattern_families.json" --cases "$RUN/slices/minimal_cases.json" \
  --count 6 --rounds 2 --output "$RUN/search"
```

每个 family 轮流分配生成任务；prompt 包含已批准切片样本、预算、已有机制与上一轮失败反馈。AI 返回新实现与状态布局、端口和延迟说明。编译/运行失败或分数不足会反馈给下一轮；所有尝试保留在 `candidates.json`，离线通过不会自动被认定为最终性能胜者。输出目录必须新建，避免覆盖旧证据。

候选只允许有限标准头文件，禁止动态分配、外部状态、IO 和系统调用；编译器用 `sizeof(Predictor)` 检查预算，包含标签、计数和 C++ padding；Clang AST 检查拒绝对象外存储和指针/引用状态。运行使用独立网络/文件系统 namespace，CPU、内存、文件大小和墙钟都有上限，并启用 undefined/bounds sanitizer，拒绝越界与有符号溢出。生成器被要求禁用工具、只读给定证据；仍应审查生成源码的因果性、隐藏状态和端口假设。

回放器只向候选流式暴露当前访问；使用有限 direct-mapped 预取驻留模型、固定填充延迟和发射端口，重复抑制有限。只对基线 residual miss 上的首次及时使用计 coverage/useful；baseline hit 不获覆盖积分。分别报告 issued、useful、late、unused、port drops、coverage、accuracy、timeliness、state bytes，另外独立记录目标 PC 的 misses/useful/late/coverage。邻近 PC 的收益不能冒充目标 Family 已得到修复。驻留模型不模拟完整需求缓存、GEM5 baseline 的全部内部缓冲、TLB、MSHR 争用和 IPC；因此只作筛选。

```bash
python3 -m xs_paper_flow prefetch-agent replay --header "$RUN/candidate.hh" \
  --cases "$RUN/slices/minimal_cases.json" --budget 4096 --latency 82 --entries 512 \
  --output "$RUN/replay"
```

当前 GEM5 槽位默认限制同页目标、每周期至多一个训练访问及一个子引擎输出；基线忽略的普通 demand hit 也可触发新引擎，uncovered 指基线没有生成预取，并不要求当前 demand miss。回放使用相同同页/周期约束。`search` / `analyze` / `screen` / `replay` 的 `--cross-page` 可启用跨页探索。回放计入 64-cycle 翻译延迟和 8 项在途上限，结果记录模型参数；GEM5 对应 `residual_cross_page=True`，仅复用已有 timing PTB 和有限翻译队列，基线翻译优先且每周期至多一条 residual 翻译，禁止 functional TLB。离线翻译模型只作筛选，真实 TLB miss、PTW、DRAM 代价由 GEM5 决定。端口或状态预算不符的生成结果被淘汰。

可以用 `screen` 在同一冻结 split 的新一轮探索输入上复算已有生成源码，保留父账本、原输入身份与旧失败状态，避免基础设施修复后重新生成同一代码。默认离线晋级阈值为整体与目标 PC 覆盖均超过 0.1%、accuracy 至少 20%、timeliness 至少 50%；目标 Family 还须至少 8 次及时使用且覆盖至少 1%。这些门槛只决定是否值得测 GEM5。

## GEM5 集成与受控评估

`export` 只接受未修改的离线通过者，生成最多四个独立引擎与注册头文件，挂在 GEM5 `src/mem/cache/prefetch/residual/`。GEM5 适配器需另行编译；框架导出不会自动证明接口以外的时序或硬件合理性。

```bash
python3 -m xs_paper_flow prefetch-agent export --ledger "$RUN/search/candidates.json" \
  --selected candidate-0-r0 candidate-1-r1 --gem5 "$GEM5_WORKTREE" --output "$RUN/export.json"
python3 -m xs_paper_flow prefetch-agent eval-plan --ledger "$RUN/search/candidates.json" \
  --selected candidate-0-r0 candidate-1-r1 --baselines "$RUN/baselines.json" \
  --split "$RUN/split.json" --partition explore --points mcf/12886 milc/5841 \
  --output "$RUN/eval-plan.json"
python3 -m xs_paper_flow prefetch-agent evaluate --plan "$RUN/eval-plan.json" \
  --split "$RUN/split.json" --checkpoints "$RUN/checkpoints.json" --identity "$RUN/identity.json" \
  --nodes node032 node034 --jobs 24 --output "$RUN/evaluation"
```

`baselines.json` 明确给出 `off`、`lite`、`s25` 三组参数数组。计划自动包含全组合及对 Lite/s25 的逐引擎 Leave-one-out，保持 seed=1、20M warmup + 20M ROI、DiffTest。`identity.json` 使用原生 worker 的 binary/ref/config_script 路径和 SHA 及 restorer SHA；checkpoint 清单每项含 id、checkpoint、checkpoint_sha256、archive，archive 用于 SPEC06/17 各自 restorer。不能通过更换分区或二进制续跑同一目录。

执行器按完成任务动态补位并重新探测节点，拒绝 node033/node035，按 CPU、内存与已有 GEM5 数量准入；每节点默认上限 24，可在大核获准节点显式指定 `--node-jobs 32`（最大 32），仍需通过 CPU/内存检查；重用并重新审核终态成功的同身份输出，不会静默重跑已有 launch。控制进程中断后，`--adopt-running` 会校验冻结身份并等待仍在运行的 worker；不会重复发射。远端源码、二进制及依赖必须已同步、SHA 一致、在相同路径可见。跨不共享文件系统时，从计算侧共享任务目录启动执行器，再将结果同步归档。

GEM5 队列准入再计一拍，有限 PFQ CAM 与每周期一条 residual 插入端口不免费；预测随缓冲推迟时，实际等待只会更多。GEM5 residual_mask 默认为 0，不分配候选状态、不安排新事件；观察探针默认空路径。开启后训练与基线不互相改写；预测随原生 ROB 顺序训练项传递。基线已生成候选或缓冲仍有请求则抑制新引擎；新请求采用低优先级、有限队列查重、空余容量、真实 cache issue/usefulness 反馈节流。Cache/MSHR 冗余由正常 issue 路径处理，不为新引擎假设免费额外早查端口。共享缓存/带宽仍可能造成干扰，必须通过实测、保护点和消融证实净贡献。默认 OFF 等价性要用最终二进制和冻结基线的真实周期/统计验证。

评估终态可直接变为下一轮生成的反馈：

```bash
python3 -m xs_paper_flow prefetch-agent review --plan "$RUN/eval-plan.json" \
  --split "$RUN/split.json" --profile "$RUN/profile.json" --evaluation "$RUN/evaluation" \
  --output "$RUN/simulator-feedback.json"
python3 -m xs_paper_flow prefetch-agent search \
  --split "$RUN/split.json" --inputs "$RUN/inputs.json" \
  --families "$RUN/pattern_families.json" --cases "$RUN/slices/minimal_cases.json" \
  --feedback "$RUN/simulator-feedback.json" --count 4 --rounds 2 --output "$RUN/search-next"
```

`review` 复查实际 launch 身份和原生终态，复用现有加权 CPI 计分器，输出逐程序/逐点性能、DRAM B/I、源激活与 Leave-one-out 边际；未跑满的比较明确为 pending。子集结果标为 subset proxy。正收益只建议晋级，不自动签核。生成器拒绝 Holdout 或其他 split 的性能反馈。SPEC06 原生 profile 可直接使用；其他套件可在 profile 项中明确 benchmark/suite。

## Holdout 与交付边界

`eval-plan --partition holdout` 只接受冻结 Holdout 点，诊断/切片/分类/生成均拒绝 Holdout。`check-leakage` 另外扫描探索目录的已知 Holdout 文件内容哈希（含改名文件和符号链接）；保护清单含 point/sha256，不读取待评 Holdout 的访问内容。最终方案冻结后测一次 Holdout，不能用结果回流调参后仍称该集合为 Holdout。

该隔离以冻结输入清单和文件内容为信任边界，不能阻止用户手动提供伪造来源，也不声称对拥有整个 home 权限的任意外部工具提供强制访问控制。

最终报告应保留全部候选、失败原因、终态数/总数、分源计数、DRAM 字节/退休指令与 GB/s、消融及独立 xs-perf 复算。探索子集/离线覆盖不能替代 SPEC06 145 点、Holdout 或 RTL PPA。通用论文流程与 Agent 角色仍见 `README.md`、`docs/usage.md`。
