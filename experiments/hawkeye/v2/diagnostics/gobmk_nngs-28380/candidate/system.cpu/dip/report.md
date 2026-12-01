# DIP analysis

CSV/config/latest-stats accounting checks passed for every run.

State shares include finalized resolved and unresolved slots; Pending is a separate, provisional bucket. Cause bits overlap and exclude pending. Unresolved slots are already included in the final states.

CPI estimates use slots / renameWidth * max(1, sample period) / committedInsts. Period > 1 retains sampling error. Actual CPI uses numCycles / committedInsts. PC tables include finalized resolved slots only, sorted by non-Base slots; tentative PCs are excluded.

## system.cpu

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v2-l2-fd597ba03b144e09/gobmk_nngs/28380/m5out/system.cpu.dip.csv`

Width: 8; sample period: 1; samples: 10634590; sampled slots: 85076720.

Actual CPI: 0.531729; DIP estimated CPI: 0.531729.

Unresolved: 0.0000% of all slots (included in finalized states).

| State | Slots | Share of all slots | Estimated CPI |
| --- | ---: | ---: | ---: |
| Base | 19755781 | 23.2211% | 0.123474 |
| Stall | 2550592 | 2.9980% | 0.015941 |
| FrontEnd | 12737184 | 14.9714% | 0.079607 |
| Misspeculation | 50033065 | 58.8093% | 0.312707 |
| Pending | 98 | 0.0001% | 0.000001 |

Top PCs by finalized non-Base slots:

| PC | Non-Base slots | Share of all slots (all states) |
| --- | ---: | ---: |
| 0x24bea | 3205293 | 3.7743% |
| 0x24bf2 | 1939090 | 2.2845% |
| 0x16948 | 1258223 | 1.6154% |
| 0x1b452 | 992520 | 1.1914% |
| 0x24bfa | 847481 | 0.9983% |
| 0x1b36c | 736209 | 0.8785% |
| 0x1357c | 709045 | 0.8526% |
| 0x24d12 | 682122 | 0.8055% |
| 0x1b46a | 661530 | 0.7939% |
| 0x12b6a | 606430 | 0.7298% |

Auxiliary context: decodeStrandedSlots=4557762, readyBranchWaits=1220948. These are outside the DIP budget.
