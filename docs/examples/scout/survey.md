# 预取方向调研表示例

| 机制 | 会议 | 子系统 | 论文收益 | 成本 | 适配度 | 优先级 | 来源 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **BertiGO** | DPC4 @ HPCA 2026 | L1D 与 L2 协同预取 | 待核实 | 待核算 | 待评估 | **P0** | [DPC4](https://github.com/CMU-SAFARI/DPC4) |
| **IP-CaT** | ISCA 2026 | L1I 预取、TLB 与 L2 替换 | 待核实 | 待核算 | 待评估 | **P0** | [arXiv](https://arxiv.org/abs/2605.12433) |

#### 1. BertiGO

固定总存储预算，分别比较 L1D 调度和 L2 目标选择的影响。

#### 2. IP-CaT — *Enhancing Instruction Prefetching via Cache and TLB Management*

分别开关翻译预取和替换策略，检查指令预取收益与数据缓存污染。
