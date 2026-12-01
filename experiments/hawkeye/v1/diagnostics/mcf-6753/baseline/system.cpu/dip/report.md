# DIP analysis

CSV/config/latest-stats accounting checks passed for every run.

State shares include finalized resolved and unresolved slots; Pending is a separate, provisional bucket. Cause bits overlap and exclude pending. Unresolved slots are already included in the final states.

CPI estimates use slots / renameWidth * max(1, sample period) / committedInsts. Period > 1 retains sampling error. Actual CPI uses numCycles / committedInsts. PC tables include finalized resolved slots only, sorted by non-Base slots; tentative PCs are excluded.

## system.cpu

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-off-dd40f88746da09ac/mcf/6753/m5out/system.cpu.dip.csv`

Width: 8; sample period: 1; samples: 28135243; sampled slots: 225081944.

Actual CPI: 1.406762; DIP estimated CPI: 1.406762.

Unresolved: 0.0000% of all slots (included in finalized states).

| State | Slots | Share of all slots | Estimated CPI |
| --- | ---: | ---: | ---: |
| Base | 19999818 | 8.8856% | 0.124999 |
| Stall | 56102266 | 24.9253% | 0.350639 |
| FrontEnd | 8721021 | 3.8746% | 0.054506 |
| Misspeculation | 140256064 | 62.3133% | 0.876600 |
| Pending | 2775 | 0.0012% | 0.000017 |

Top PCs by finalized non-Base slots:

| PC | Non-Base slots | Share of all slots (all states) |
| --- | ---: | ---: |
| 0x10fe2 | 34559011 | 15.4210% |
| 0x108f2 | 31963594 | 14.3635% |
| 0x11002 | 27196505 | 12.2170% |
| 0x108be | 9521710 | 4.3817% |
| 0x10e14 | 8046193 | 3.6069% |
| 0x10d78 | 6670356 | 3.0089% |
| 0x10e20 | 6008375 | 2.7015% |
| 0x10ffc | 5565729 | 2.5397% |
| 0x11762 | 5437464 | 2.5147% |
| 0x10fdc | 5186667 | 2.3714% |

Auxiliary context: decodeStrandedSlots=5060187, readyBranchWaits=961993. These are outside the DIP budget.
