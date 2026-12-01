# DIP analysis

CSV/config/latest-stats accounting checks passed for every run.

State shares include finalized resolved and unresolved slots; Pending is a separate, provisional bucket. Cause bits overlap and exclude pending. Unresolved slots are already included in the final states.

CPI estimates use slots / renameWidth * max(1, sample period) / committedInsts. Period > 1 retains sampling error. Actual CPI uses numCycles / committedInsts. PC tables include finalized resolved slots only, sorted by non-Base slots; tentative PCs are excluded.

## system.cpu

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-off-dd40f88746da09ac/xalancbmk/4478/m5out/system.cpu.dip.csv`

Width: 8; sample period: 1; samples: 11958353; sampled slots: 95666824.

Actual CPI: 0.597918; DIP estimated CPI: 0.597918.

Unresolved: 0.0000% of all slots (included in finalized states).

| State | Slots | Share of all slots | Estimated CPI |
| --- | ---: | ---: | ---: |
| Base | 19984734 | 20.8899% | 0.124905 |
| Stall | 32392244 | 33.8594% | 0.202452 |
| FrontEnd | 17588016 | 18.3847% | 0.109925 |
| Misspeculation | 25701536 | 26.8657% | 0.160635 |
| Pending | 294 | 0.0003% | 0.000002 |

Top PCs by finalized non-Base slots:

| PC | Non-Base slots | Share of all slots (all states) |
| --- | ---: | ---: |
| 0xddc3c | 23465855 | 25.5249% |
| 0x7ae52 | 7854354 | 9.0058% |
| 0xddc10 | 3582973 | 4.7531% |
| 0x7ae48 | 3335030 | 4.1764% |
| 0xddc3a | 3202798 | 4.3440% |
| 0x7ae4c | 2973528 | 3.7985% |
| 0x7ae4a | 1924485 | 2.7020% |
| 0xddc38 | 1294032 | 2.3488% |
| 0x11bb8e | 1088220 | 1.1499% |
| 0xddc14 | 936776 | 1.9870% |

Auxiliary context: decodeStrandedSlots=1657978, readyBranchWaits=3975580. These are outside the DIP budget.
