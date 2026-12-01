# Hawkeye ISCA 2016：实施与验证计划

固定批次为 `paper-flow-mvp-20261201`；M2 冻结 Baseline 为
`aeb5bb848d884b6fad6e978fd9a7ad2d4cda8c44`，主线来源为 `b54e9fed56`。
原始 Baseline 145/145 Full、DiffTest 与全量原始证据审计通过。
规格、先验查询和初始点集分别见同目录 JSON；所有未来收益仍未测量。

## 观察与控制

实际 KMHV3 的四个 L2 slice 使用 `XSDRRIPRP`，32 MiB mostly-exclusive L3
使用 `LRURP`。原论文的参考是 2 MiB 16-way LLC、CRC/CMPsim、较短 CPU
流水结构和 50M+200M 窗口。不能将原论文的 8.4% 当作本工程的验收承诺。
历史数据库中没有找到可直接复用的 Hawkeye/替换策略效果；已保存真实
L2/L3 metric IDs 和一项预取优先级代码效果，缺先验本身也是结论。

原文 §3.3 是 13-bit 哈希 PC 索引、8K 个 3-bit 计数器，任务要求为
12-bit。目前按任务要求采用 12-bit 默认值，并显式暴露索引位宽。
报告必须说明该参数偏差，不能称逐参数完全重现。原文未规定的哈希、
初始化、时间戳回绕和无 PC 请求处理也必须在实现中明确说明。

全程历史 Baseline 为 M2 冻结二进制；所有性能评分的直接 Baseline 必须是
Hawkeye 新二进制的 OFF 结果。v1 为同一二进制的 L2+L3 ON；v2 的机制在
真实诊断后决定。若证据支持仅改变应用层级，优先保持同一二进制，以复用
OFF 和 v1 控制；若需要源码变化，必须重新建立该二进制的 OFF/Control。

## 假设与预测

H1：过去的 OPTgen 可容纳复用标签能改善混合复用流的保留决策，降低压力
点的 demand misses/退休指令与 CPI。反证是训练活跃而 misses/CPI 不降。
misses 下降但 CPI 不降，只支持保留行为变化，不能证明可移除的性能代价。

H2：香山预取器和缺 PC 的回写流可能改变学习分布。只先增加只读计数，
记录 Request 的 prefetch 标志、hasPC、sampler 与训练活动。不得预先实现
一个未经诊断支持的 v2。具体 expected_signals、Stress/Guard 点在规格中。

## 最小实现边界

在指定 Hawkeye worktree 中新增 `HawkeyeRP`，使用本 fork 的
`gem5::replacement_policy::Base`，保持原有默认策略及其参数不变。
开关默认 OFF；通过显式 Python/CLI 参数选择 L2、L3 或两层。

核心为 64 sampled sets、总共 2400 个 LRU 历史条目、8× associativity
复用历史、quantum=4 的 OPTgen，以及 3-bit 饱和 PC Predictor。不能把
CRC2017/2018 的不同参数静默移入。时间戳过期与回绕必须有真实用例。

friendly 的 hit/miss 均置 RRPV=0；averse 均置 7。仅 friendly miss
老化其他 friendly 行，值小于 6 才加一。victim 优先 7，否则选择最大值，
不能使用普通 RRIP 的逐轮全组加到 7。friendly 行实际移除且 sampler 仍有
其历史时，降低对应最后访问 PC 的置信度。

OPTgen 应观察明确定义的 cache 请求访问序列；现有 touch/reset 是 hit/fill，
不能把 miss 的训练全部推迟到乱序返回时。必要的 Base/tag hook 默认无操作，
OFF 不增加 INI 参数或 observer 实例。文档说明 retry、fill 和无 PC 处理。
预取身份使用 Request 标志，不能仅用被转换后的 Packet command。

统计只观察，不参与决策。包括指定的 optgenHits/Misses、predFriendly/Averse、
friendly/averseInsertions、sampledAccesses，以及用于诊断的 PC/预取类别。

## 硬件开销

先列出原文 payload 与本实现的实际状态，分别计算索引、计数器、sampler
tag/PC/timestamp、occupancy、valid/过期、LRU、每组时钟和 RRPV。
L2 四 slice 和 L3 的独立实例必须逐个计数。4-bit occupancy 表示值 16 的
编码在原文中未说明；采用更宽的直接计数时必须计入差额。
不能把 C++ 容器容量当硅面积，也不能漏掉为正确性增加的状态。没有综合、
CACTI 或时序实验时，面积、功耗和时序保持 null。

## 实验顺序与门禁

1. 构建 fast/ThinLTO，并运行生产逻辑 GTest：OPTgen Figure 6/容量冲突、
   quantization/回绕、前次 PC 训练、计数器饱和、victim 和 friendly-only 老化。
2. 运行规格中的 3 个 Stress 与 2 个 Guard 的 OFF/ON 原生 Full。
   OFF 与 M2 同点比较全部非 host stats 与确定性输出，验证默认行为等价；
   ON 正常终态、DiffTest=0、observer 真实触发。两个结果只作为等价证明，
   不用不同 binary 的 CPI 评分。INI 只允许规格中指定替换策略对象的变化。
3. 在新二进制上补全 OFF 145 点，复用 Gate1 的 OFF 点。
4. v1 按 29 → +26 至55 → +90 至145 推进，复用所有已完成同变体点。
   Tier1 仅在 ΔSPEC_hat < -0.20% 且压力点没有预期正收益时止损；
   Tier2 退化或明显正负抵消先进入诊断。29/55 始终标为估计。
5. 调用 xs-perf 加权贡献、Top-2 TEA/DIP 与预期信号检查，提出一项最小
   可证伪适配。v2 保留 Baseline/Control/Candidate 三态，重新通过 Gate1
   和增量漏斗。失败变体与负贡献不得删除。
6. 数据、代码效果和论文 claim 回写独立数据库，执行独立审计及中文总报告。

每个 Full 使用原生 20M+20M、seed1、DiffTest/mem-dedup/单核 TEA/DIP。
计分使用真实退休数。只在准入节点执行，单节点≤24、本任务总计≤64、编译≤32。
每进程独立 DRAM 目录。所有阶段保持 `agent_auto_accept=false`。
