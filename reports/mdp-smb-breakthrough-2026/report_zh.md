# 香山 kmhv3：MASCOT-SMB 与投机访存旁路完整战报

在用户指定主线3a4f35df5d、完整1024项Store Sets基线上，直接读取store源物理寄存器的register2已通过145/145全量签核：SPEC06 +0.223338%、INT +0.191984%、FP +0.245476%；全部正常完成，DiffTest失败0。register5同样通过145/145，SPEC06 +0.201495%。本次取得小幅、可审计的全量正收益，尚未达到显著套件突破。

主线原生MemoryRenaming只有学习，没有实际旁路；其145点性能零变化。晚SQ数据源的SMB在55点回退，选择性恢复变体发生真实FP调度panic并被拒绝。有效正收益来自保留Store Sets负责MDP、由高置信MASCOT专门驱动SMB，并提前读取仍然有效的store源PRF。本次没有开启常量、步长、IdealConstantLVP或EStride。

## 29 / 55 / 145点正式成绩

所有百分比均是相对本轮同二进制OFF的正式CPI/profile加权IPC变化。29/55是子集估计；N/A表示未测或未通过审计，不能填成0。原生MR、register2、register5取得各自145点签核；SQ路径按预设55点负收益门槛停止，没有候选145分数。

| 轮次 | 变体 | 正式点数 | SPEC06 | INT | FP | 审计 / 决策 |
|---|---|---:|---:|---:|---:|---|
| SQ / native / selective | mascot_smb | 29 | -0.077267% | +0.027709% | -0.151302% | tier2 |
| SQ / native / selective | mascot_smb | 55 | -0.075003% | +0.026215% | -0.146390% | diagnose |
| SQ / native / selective | mascot_smb | 145 | N/A | N/A | N/A | 未取得正式结果 |
| SQ / native / selective | mascot_smb_selective | 29 | -0.095793% | -0.001182% | -0.162524% | tier2 |
| SQ / native / selective | mascot_smb_selective | 55 | N/A | N/A | N/A | 审计失败 |
| SQ / native / selective | mascot_smb_selective | 145 | N/A | N/A | N/A | 未取得正式结果 |
| SQ / native / selective | mr_native | 29 | +0.000000% | +0.000000% | +0.000000% | tier2 |
| SQ / native / selective | mr_native | 55 | +0.000000% | +0.000000% | +0.000000% | tier3 |
| SQ / native / selective | mr_native | 145 | +0.000000% | +0.000000% | +0.000000% | full_complete |
| register-source | register2 | 29 | +0.235359% | +0.171531% | +0.280439% | tier2 |
| register-source | register2 | 55 | +0.264438% | +0.201639% | +0.308791% | tier3 |
| register-source | register2 | 145 | +0.223338% | +0.191984% | +0.245476% | full_complete |
| register-source | register5 | 29 | +0.189485% | +0.129763% | +0.231663% | tier2 |
| register-source | register5 | 55 | +0.210108% | +0.150091% | +0.252496% | tier3 |
| register-source | register5 | 145 | +0.201495% | +0.214632% | +0.192222% | full_complete |
| register-source | sq_control | 29 | -0.077267% | +0.027709% | -0.151302% | tier2 |
| register-source | sq_control | 55 | -0.075003% | +0.026215% | -0.146390% | diagnose |
| register-source | sq_control | 145 | N/A | N/A | N/A | 未取得正式结果 |

R1选择性恢复55阶段实际54点成功、gamess_cytosine/6705失败，没有完整55点分数。根控制器因此保持blocked。retained控制器只包含原有OFF、标准SQ-SMB和原生MR，复用同一冻结身份与原始记录，完成自己的七阶段；其成功不授予选择性恢复通过。

## 基线、构建与来源身份

实验始终固定用户指定的3a4f35df5df0b0f06f70a79b70e8f7bc325e7bc2。初始只读远端查询发现xs-dev已到e73bb56e0990734c7037385ac27069d7e2ad1a08；本任务没有追随移动远端，保持与冻结145点账本可比。

正式配置为kmhv3、20M warmup+20M ROI、seed1、DiffTest、mem-dedup、原生TEA/DIP。两轮分别运行同二进制OFF145，与冻结基线逐点实际INI、全部非host统计及确定性文件集合/内容严格一致。common_args保留用户指定的绝对DRAMsim INI。没有用跨二进制OFF计算性能。结果只覆盖本次固定seed与窗口，没有跨seed/窗口统计显著性结论。

| 轮次 | 工作树 / 分支 | 冻结源码 | 构建 / 单测 |
|---|---|---|---|
| R1 | /nfs/home/wujiabin/work/GEM5-wt-paperflow-mdp-smb-breakthrough；paperflow/mdp-smb-breakthrough-2026 | 035e0df16ecaf8797558686f38de74e8d84b47e5 | node030，原生builder，-j24；14/14 GTest |
| R2 | /nfs/home/wujiabin/work/GEM5-wt-paperflow-mdp-smb-register-source；paperflow/mdp-smb-register-source-2026 | fc6467ea7c4bb0fb6b7ce0b2c595d0231d9ba7f2 | node032，原生builder，-j24；16/16 GTest |

R1二进制SHA256为16cfa6912aac4544f567958aee799009a3c10fb2306d2ddeb20bf682537dca51；R2为bb92bb3746e86de43ed651fbf14bc5fb789f8642fca87e38f02ae327fd3e6004。真实build_info分别为`/nfs/home/wujiabin/.tmp/xs-paper-flow/mdp_smb_breakthrough_build_info.json`和`/nfs/home/wujiabin/.tmp/xs-paper-flow/mdp_smb_register_build_info.json`；build complete、unit_build、unit_tests均成功。两工作树最终均clean，基线均是指定3a4f35df5d，分支和构建产物保留。

首次完整编译因统计初始化顺序违反-Werror失败，修复后构建成功；最初无关报告传输在编译前停止。共享commit-msg hook引用缺失脚本，仅本地提交命令关闭该不可用hook；没有绕过构建、单测、DiffTest或流程审计。临时SSH包装仅给远端原生入口显式传递专属XS_RUNTIME_DIR与TMPDIR，未改共享框架、env.json或参考源码。

## 原生MemoryRenaming审计

`src/cpu/valuepred/memory_renaming.cc`的doPredict即使命中也固定speculative=false。默认SLC为3×128项、16-bit tag；producer PC一致时置信度递增到32，阈值8，无producer更新不清除旧producer置信度。valueFileIndex只是递增索引，没有实际值文件和注入数据路径。

kmhv3的普通enable-value-prediction选择IdealConstantLVP，CompositeValuePredictor显式拒绝MemoryRenaming子预测器。aa3c31de11修改ideal KMH的LVP/EStride配置及默认参数，并未接通MR的SMB。mr_native直接设置原生MemoryRenaming，能够通过145点DiffTest，但实际旁路覆盖为0；145点cycles与退休数逐点和OFF一致，SPEC06/INT/FP全部0变化。它是事实对照，不能称为SMB优化。

已有可复用基础包括rename的物理目的寄存器/早唤醒、IEW late prediction写回、scheduler真实值验证、commit训练及非选择性年轻指令冲刷。mem_dep_unit继续使用完整1024项Store Sets负责阻塞与RAW；本次没有用MASCOT替换其MDP策略。

## MASCOT-SMB与香山适配

设计依据本地MASCOT HPCA2025原文§IV-B–E与§V、固定主线及只读MASCOT-MDP参考。八张4-way、每表512项的TAGE-like表使用历史0/2/4/8/16/32/64/128；tag16、distance7、usefulness3、bypass2、valid1。最长命中提供store distance；0显式表示non-dependence。严格要求u=7且b=3；错误旁路b清零，在更长上下文学习正确依赖或non-dependence；只替换u=0项，采用try-again分配/老化。

预测发生在LSQ入队，保存过滤后的原生decode历史与实际活跃SQ窗口身份。原生Store Sets不变。R1标准/SQ control等待split STD写入SQ数据，且load尚未调度/发射才应用；这是较晚的数据源与较窄的应用时机。

R2在STA/STD拆分、原store的src1被移除前，将VirtRegId保存到SQ。只有live、未冲刷、尚未提交store的源物理寄存器通过真实bypass scoreboard就绪检查，才能使用CPU::getReg读取；复用IEOperand变换，计入RF读统计。SQ数据已经ready时优先用保存字节；store已提交时禁止读可能被复用的源PRF。load入队和完成前轮询均可应用，包括已发射但未完成的load；共享每周期4次预算。

| 变体 | 门控 | 数据源与时机 | 恢复 |
|---|---|---|---|
| off | 无 | 原生默认，无新增预测对象/stats | 原生路径 |
| mr_native | 原生SLC阈值8 | 无实际旁路 | 无SMB活动 |
| mascot_smb / sq_control | u7/b3 | SQ dataReady，preissue | 完整年轻指令冲刷 |
| mascot_smb_selective | u7/b3 | 同SQ | 原生选择性恢复；55阶段panic，拒绝 |
| register2 | u7/b3 | live ready源PRF或SQ，入队/完成前 | 完整年轻指令冲刷 |
| register5 | u7/b31 | 同register2 | 完整年轻指令冲刷 |

普通整数/FP标量load才参与。整数按真实宽度符号/零扩展，FLW执行NaN boxing，FLD保留位模式。atomic、LR/SC、vector和非标准load不注入。基本旁路支持同起始地址、load size≤store size；不把偏移或部分重叠作为有效旁路训练。大小、对齐、normal-memory、页面、producer身份/地址与真实load值参与验证。

所有load都实际执行翻译、权限、访存和异常处理。预测未知的未对齐/跨页/MMIO/异常不能跳过真实路径；正常无异常值失配复用完整年轻指令恢复，保留已经获得真实结果的load。分支与异常继续复用原生精确恢复。该实现复制源PRF值到load目的PRF，没有别名rename mapping，也没有消除真实load执行。

这不是论文完整时序的逐周期复现：lookup放在LSQ入队，地址验证在真实load完成，未实现论文可独立提前验证地址的电路。训练只用commit时可观测的完整SQ-forward，已离队store与部分重叠标签存在观察缺口，没有producer oracle。原生VP标记还会影响cacheAccessDepth及MLP/LLSR反馈；未改这些参数，但无法把所有时序变化只归于依赖链缩短。

## 正确性与保留的失败

原生14/16项C++ GTest覆盖TAGE预测、最长上下文、dependence/non-dependence、饱和双门控、错误旁路清零、替换/延迟更新、off、整数/FP转换、验证/恢复策略；R2增加源PRF寿命与SQ优先策略测试。管线行为另由真实DiffTest验证，未把策略单测当作整机证明。

额外boundary-smoke-fenced在OFF/register2/register5均正常m5_exit、DiffTest0，断言包括大小/扩展、较大store→较小load、部分覆盖、FP boxing、AMO/LRSC和稳定训练后一次错地址/值恢复。register2实际2986次源PRF/admission旁路、2985次正确校验、1次恢复；register5为2930/2929/1。失败自旋，只有比较全部通过才退出。

额外paged-boundary-traps也在三配置全部通过：UARTLite支持的4B MMIO读；跨4KiB未对齐LWU验证cause4且旧a0=42；Sv39 S-mode LD页异常验证cause13且旧a0=42；总trap数严格为3。register2有1972次实际旁路，register5有1888次；原生异常路径正确恢复。测试原始输入、stats、INI、日志与SHA随离线证据包保存，它们不计入SPEC成绩，也不构成所有输入的形式证明。

早期裸机输入漏dedup导致REF初始化fatal；第一份分页输入用UART64违反设备宽度契约而OFF也panic；第二份输入错误期待未对齐读取返回数据而命中maxinst。这些失败产物保留，修正的是测试输入/断言，没有修改已冻结GEM5或把失败当通过。原R2控制器保持blocked，新的u32_controller只验证成功测试回执并完成正式七阶段。

R1选择性恢复在gamess_cytosine/6705出现`FP instruction selected twice without cancellation`，returncode=-6、无闭合stats。框架difftest_failures=1包含panic，不是已观察到架构寄存器DiffTest错配；它仍是真实正确性失败，必须拒绝。未定位或修复这个原生FP取消根因，R2没有启用选择性恢复。失败原点不删除、不重跑覆盖、不授予55/145成绩。

## SMB观测与置信度取舍

| 轮次 / 正式点数 | 实际旁路 | 观测校验率 | 退休旁路覆盖 | commit VP冲刷 | VP冲刷/千退休指令 | DIP VP slots |
| --- | --- | --- | --- | --- | --- | --- |
| R1 SQ-SMB / 55 | 8457153 | 99.704127% | 2.597785% | 19066 | 0.017333 | 3176439 |
| R2 SQ control / 55 | 8457153 | 99.704127% | 2.597785% | 19066 | 0.017333 | 3176439 |
| R2 register2 / 145 | 46482141 | 99.805037% | 5.701478% | 72880 | 0.025131 | 13398239 |
| R2 register5 / 145 | 33534839 | 99.944800% | 4.220274% | 14753 | 0.005087 | 2205127 |

predictions是普通标量load查表；lowConfidence是低置信依赖被抑制；nondependentAllocations证明实际学习独立上下文。bypasses包含随后被其他原因冲刷的应用。correct/verified是已应用且正常完成实例的地址/值观测校验率，不是全历史producer唯一身份准确率；缺少原生forwardedFrom时，地址和值相符不能证明唯一producer。退休覆盖是VPpredicted/VPsupported，与错误路径旁路分母不同。

register2全量源PRF占实际旁路72.978149%，正确应用至真实验证平均提前7.355395周期；register5为78.834051%、7.289744周期。这个提前量不是关键路径节省。原生loadToUse精确口径为lastWakeDependents−firstIssue，只观察真实InstQueue唤醒，不包括SMB投机唤醒。

register2全量低置信抑制23760110次、nondependence分配2217753次。地址失配82973、值失配77983允许重叠；SMB恢复请求79304与实际commit VP冲刷72880不同，不能相加或互换。全量DIP VP份额register2为0.184300%，register5为0.030334%。这些都是切片计数求和，不是SPEC加权恢复周期。

提高门槛在共同29/55/145点均提高观测校验率、减少旁路覆盖与VP恢复，但总体性能没有超过register2。29点观测校验率99.787996%→99.937817%，退休覆盖4.233236%→3.101373%，commit VP13145→2838；55点为99.782624%→99.935564%、5.933878%→4.287802%、32067→6727。145点统计见上表。更高准确率本身不充分，覆盖损失与时序交互决定净收益；实际SQ-forward训练标签也随时序变化，单负载覆盖并不保证单调。

## 同二进制边际效果

以下只比较双方都通过原生审计的相同tier，公式为(1+candidate delta)/(1+control delta)−1。SQ未到145，不能声称其全量边际效果。当前SQ55相对OFF为SPEC06 -0.075003%。

| control → candidate | 共同正式点数 | SPEC06边际 | INT边际 | FP边际 |
| --- | --- | --- | --- | --- |
| sq_control → register2 | 29 | +0.312869% | +0.143781% | +0.432396% |
| sq_control → register5 | 29 | +0.266958% | +0.102025% | +0.383545% |
| register2 → register5 | 29 | -0.045767% | -0.041697% | -0.048640% |
| sq_control → register2 | 55 | +0.339696% | +0.175377% | +0.455848% |
| sq_control → register5 | 55 | +0.285326% | +0.123843% | +0.399470% |
| register2 → register5 | 55 | -0.054187% | -0.051444% | -0.056122% |
| register2 → register5 | 145 | -0.021795% | +0.022605% | -0.053124% |

因此本次适配的证据支持“早源PRF+更宽应用时机”优于晚SQ/preissue组合；本轮同时改变了数据源与应用时机，没有单独消融两者，不能把全部边际收益只归于PRF读取。两轮SQ已有共同点的cycles/retired一致检查，不被用来替代R2自己的正式OFF与SQ测量。

同一R1正式29点，标准/选择性恢复commit VP7581→3936、DIP VP份额0.085030%→0.045058%，但选择性相对标准SPEC06下降0.018540%。55阶段panic进一步否决该方案；减少冲刷不足以保证净收益，也不能替代正确性。

## 完整145点正负双端诊断

以下聚焦整体最优register2，register5双端保存在补充JSON和原生诊断中。按suite-log贡献选择端点，而非只选最大单点百分比。TEA观察退休采样，DIP观察dispatch slots，分母独立；不能相加。FL_MB/FL_MO等事件允许重叠，不等于可省周期。原生TEA没有FL_VP，直接VP恢复证据使用commit.squashDueToValuePrediction和DIP flush_reason=3；CSV slot_weight总和已核对native sampledSlots。

| 切片 | 单点IPC | 退休覆盖 | 观测校验率 | TEA Stalled：OFF→ON | DIP Stall slots：OFF→ON |
| --- | --- | --- | --- | --- | --- |
| bwaves/13153 | -0.995368% | 0.144110% | 100.000000% | 4628318→4688172 | 21424000→21940869 |
| cactusADM/163 | -0.633849% | 8.154886% | 99.752558% | 1930987→1905753 | 5899714→5743848 |
| tonto/22517 | +4.546984% | 22.546316% | 99.888787% | 3235655→3049913 | 3656513→2890080 |
| tonto/10669 | +2.934832% | 13.112537% | 99.874605% | 2696202→2584027 | 4785536→4296807 |

tonto完整benchmark加权+2.645942%，22517/10669/26200分别+4.546984%/+2.934832%/+1.437565%。22517真实loadToUse8.210810→7.921975，新增349469个VP slots（ON的0.830289%），但总DIP Misspeculation15176288→14338519、Stall3656513→2890080；TEA Flushed却580712→612705。10669也有Stalled2696202→2584027、DIP Stall4785536→4296807、loadToUse7.136889→6.989312。不同端的变化支持提前可用与净停顿收益并存，不能将全部误执行变化归于VP。

tonto/22517的热点PC0x225f1e的DIP non-Base slots3745901→3273330，0x225f2e为3014769→2728568；没有经过核验的ELF/源码映射，不编造函数名。最大正suite-log贡献为tonto/22517的0.0005119612与tonto/10669的0.0002287379，随后dealII/9896、mcf/6753。soplex_ref/17811单点+9.430649%但贡献0.0001524496，低于tonto；单点百分比不能相加。

bwaves回退0.995368%，commit VP为0，L1D demand misses953692→964344、L3 misses88502→85523、真实loadToUse10.548805→10.689623。没有恢复也会回退，不能用误预测单因解释；原生VP反馈、warmup与访存调度联动尚未分别消融。

cactusADM回退0.633849%，Stalled和DIP Stall下降，却新增493630个VP slots（1.624863%），总DIP Misspeculation2970→497255，表现出恢复代价抵消停顿收益。TEA Flushed167→15757，FL_MB只40.197→41.194、FL_MO只127→164，再次说明FL_*不能完整刻画VP。gobmk_nngs/28380回退0.729562%，DIP Stall下降但Misspeculation48812913→49422929，新增177114个VP slots（0.226905%），loadToUse基本不变。

原生通用诊断对SMB新字段的prediction_checks部分为null；补充analyze_smb和endpoint_summary直接解析原始stats并验证SHA、CPU分母及DIP守恒，没有把null改写成原生工具已通过。原生xs-perf双端工具回执、完整cache/DRAM证据与SMB补充统计共同保留。

完整29个benchmark不删负项：

| benchmark | 完整profile加权IPC |
| --- | --- |
| tonto | +2.645942% |
| soplex | +0.900484% |
| povray | +0.866760% |
| perlbench | +0.669597% |
| gamess | +0.626806% |
| bzip2 | +0.597294% |
| dealII | +0.563640% |
| h264ref | +0.562888% |
| mcf | +0.485277% |
| wrf | +0.293468% |
| xalancbmk | +0.282766% |
| gromacs | +0.227662% |
| sphinx3 | +0.141938% |
| gcc | +0.135013% |
| omnetpp | +0.111075% |
| hmmer | +0.077575% |
| lbm | +0.000000% |
| libquantum | +0.000000% |
| zeusmp | -0.006498% |
| GemsFDTD | -0.015858% |
| milc | -0.021476% |
| calculix | -0.042877% |
| namd | -0.054817% |
| gobmk | -0.074393% |
| astar | -0.099198% |
| leslie3d | -0.274072% |
| sjeng | -0.437914% |
| cactusADM | -0.633849% |
| bwaves | -0.995368% |

## 逻辑状态、微架构成本与未知PPA

| 组件 | 已知编码 |
|---|---|
| 4096项2-bit SMB表，含valid | 118784bit，14.5KiB |
| 4096项5-bit SMB表，含valid | 131072bit，16KiB |
| 每load的8组set/tag snapshot | 184bit |
| 每load provider/way/distance、实际距离、预测值 | 13+8+64bit |
| 每load绝对store-tail、大小/格式、控制位 | 64+6+8bit |
| 每load已知元数据 / 120项LQ | 347bit / 41640bit |
| 源PRF ID9+valid1，按64项SQ | 至少640bit |
| register2已知表+元数据+源ID小计 | 161064bit，19.661133KiB |
| register5对应小计 | 173352bit，21.161133KiB |
| producer离队保留、IE编码、更新/恢复队列、端口完整状态 | null |
| 完整逻辑硬件状态 | null |
| 物理面积、功耗、关键路径 | null |

复用原生decode历史；768bit只是历史槽位等价量，不计成新增实测分配。LQ在commitLoads时pop，因此120项可作为已知在途load快照预算。C++ producer DynInst引用不等于免费硬件，64位绝对store-tail是模型编码，未实现紧凑环形替代。

每周期4次是模型的旁路数量限制，未建模额外TAGE查询周期、SQ多读端口、RF读写/广播/唤醒争用、早地址校验与实际关键路径。原生PRF、LQ/SQ与Store Sets容量未变。当前+0.22%量级的收益可能被真实实现时序成本抵消；没有RTL综合或物理证据，不能宣称净PPA收益或默认可采纳。

## 七阶段终态与独立复核

有效R1 retained与R2 u32_controller均已依次完成spec、freeze、gate1、evaluate、diagnose、adapt、finalize。原选择性失败控制器和错误测试输入控制器保持blocked，拒绝历史、原配置与原始回执保留。两正收益候选的145签核为各自tier3_audit；原生全局full_signoff保留工具原值，因SQ只评到55，整体报告仍可能是completed_subset_report。没有提升全局标志或自动采纳。

最终独立复核passed=true：源码/二进制/构建身份、两工作树clean、基线祖先、两轮OFF145严格等价、逐候选覆盖/重复作业/原始闭合、已保存额外DiffTest输入/stats身份、七阶段终态与拒绝记录均核对。全部任务只使用允许节点，采样最高任务槽位40，最后合规节点probe确认本任务worker和GEM5剩余0。资源probe是采样证据，不是连续硬件利用率轨迹。

全任务max_jobs=40、编译≤-j24、use_history_db=false、agent_auto_accept=false；没有push或自动接受。主GEM5、所有参考/其他实验、env.json、baselines/、data/保持任务写入边界。临时文件在/nfs/home/wujiabin/.tmp，专属runtime隔离调度锁。失败和物理未知均未补造数字。

## 离线证据入口与结论范围

报告根`index.html`链接本中文结论、R1原生分组图表、`register-source/index.html`的R2独立比较，以及`evidence/formal_stage_results.json`、`final_integrity.json`、原生tier审计与`r2-variant_marginals.json`。`supplement_manifest.json`保存补充输入SHA/字节数；`offline_audit.json`核对所有HTML/SVG/CSS链接与本地资源。源patch、构建/GTest回执、额外功能输入/stats/INI/log和选择性失败日志在证据目录。完整二进制/checkpoint/raw仍在记录的NFS路径，离线包不替代完整仿真归档。

推荐保留register2作为本次总体最优的研究候选，记录INT略好的register5作为门槛对照；两者均不自动改变默认配置。证据支持MDP与SMB解耦、提前取store源数据可跨过单纯MDP策略近零收益的局限，但本次整体增益仍小。要判断能否形成可实现的性能突破，还需要显式延迟/端口成本，以及将早数据源、应用时机和原生VP反馈分别消融；本报告没有替这些未执行工作预先作结论。
