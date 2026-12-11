# 已知事实与待证假设

- 原报告称xs_sl_conf145点+0.006595%，正suite-log贡献0.001082705、负−0.001016761。需从账本复算。
- 旧模型为研究建模，Apple store hash/Zen替换/反馈时刻含假设。不可当真实商用硬件复现。
- xs-paper-flow根目录有其他任务脏改动，保持原样；本轮只新建指定实验/报告目录。
- 当前主机open27；仿真/构建需使用项目合规节点调度。
- 用户指定新路径尚不存在；已检查GEM5状态及worktree列表并创建隔离worktree。

## 2026-12-08 updated source/evidence findings

- Recalculation from the frozen OFF and old XS ledgers reproduces old XS exact-point gains to <1e-12: povray/28404 -1.256449%, povray/7650 -0.769352%, zeusmp/66319 -0.588576%, mcf/6753 +1.541255%, h264ref_sss/185055 +0.781261%.
- Old XS 256-entry table is set by load PC and 4-way: a load PC can retain at most four store-PC entries, regardless of otherwise-unused capacity. On povray/7650 it records 332,785 replacements and 3,081 RAW versus 897 baseline; MDP replay falls 52,432→28,769. On povray/28404 RAW 699→2,875 while replay 50,112→28,387; only 63 candidate RAW events are `rawViolationMdpHit`, 2,812 are `rawViolationMdpNoPred`, supporting coverage/activation loss, while exact capacity-vs-confidence shares remain unproven absent single-variable reruns.
- Old XS state machine is asymmetric: first dependent allocates and adds +2, activating at `counter=2 > threshold 1`; one independent update on an active pair subtracts 1 and deactivates at 1. A same load can therefore have four competing store-PC pairs and rapid one-sample demotion.
- Zeusmp ROI raw falls 30→0 and MDP replay 1,266→1,263, yet ROI cycles rise 7,484,573→7,528,893 (+44,320). Warmup also diverges: cycles 8,212,146→8,240,239; D-cache demand misses 98,402→106,102; raw violations 33→4. This establishes an execution-state/carry-in confound and rejects RAW count as a latency proxy; the remaining cycle delta is not attributed to a specific event family by current TEA/DIP evidence.
- Historical STORE SETS control is genuinely default SSIT 1024, LFST 32×4; replay-based MDP is enabled. Strict L-S predicts a strict wait and LSQ replays until contiguous `storeCompletedIdx` covers every older store address. Zen5 astar shows 5,877→389,047 MDP replay, while RAW goes 25→0, waitCycles=5,166,203, CPI speed -8.5411%, and LSQ accepted replay rises 351,636→871,534. This is a pipeline/synchronization-scope interaction, not predictor capacity pressure.
- Historical RISC-V `intel_ls` indexes byte PC low9 bits. 2-byte alignment constrains bit0 and halves reachability to 256/512. The v2 GTest explicitly checks this and the shifted index reaches 512 slots; a real A/B simulation remains queued.
- Initial v2 build (commit f8bb80b) passed compile + focused GTest 11/11. Expanding way-count first exposed an undeclared constructor arg and then two bad expectations. Fixed those and final candidate commit is 7593c88f51856b0ca71300517122a57257297f3b; full target build succeeded and all 19 SSBench GTests passed (node039, -j20). Two launch attempts are retained as failed build receipts; no simulation was launched from those builds.
- Screen controller initially polled local files, while official runner workers write on their compute node and require remote_state + rsync collection. Corrected it to use those official APIs. The invalid `system.cpu.ssbench_mdp` SimObjectVector override caused one screen point to fail at config application; no performance data from that failed launch is accepted. Corrected parameter syntax to `system.cpu[0].ssbench_mdp.*` and use fresh candidate identities for any rerun.

- Revision c31d94f accelerates SQ-distance tagging from a per-older-store reverse walk to the CircularQueue iterator's monotonic logical-index difference. The first O(SQ²) screen was cancelled and every result from binary a76b1d0 is excluded from performance evidence; see `analysis/reconciled_attempts.json`.
- Final fast binary SHA256 is cfa20f2e05c4806720052a7fd5b029fb9ca5e1abd7cddd7f7061067321be04a4; focused module GTest still passes 19/19 after the distance change.

## 最终145点结论

Hybrid history +0.073062%，distance +0.051370%，纯XS1024 +0.051627%，三者full_signoff=true。LOBO最低分别+0.050082%、+0.042487%、+0.017439%；history表64,192 bits，纯XS1024 136,192 bits。推荐history作为固定profile内的研究配置，保留默认主线；零附加查表延迟与未实现硬件反馈限制已披露。milc/5841纯XS ROI predictions=0却+1.6229%，warmup只有2次预测，是carry-in/执行态分化的典型收益，不能当ROI直接同步收益。
