# DIP analysis

CSV/config/latest-stats accounting checks passed for every run.

State shares include finalized resolved and unresolved slots; Pending is a separate, provisional bucket. Cause bits overlap and exclude pending. Unresolved slots are already included in the final states.

CPI estimates use slots / renameWidth * max(1, sample period) / committedInsts. Period > 1 retains sampling error. Actual CPI uses numCycles / committedInsts. PC tables include finalized resolved slots only, sorted by non-Base slots; tentative PCs are excluded.

## system.cpu

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v2-l2-fd597ba03b144e09/xalancbmk/4478/m5out/system.cpu.dip.csv`

Width: 8; sample period: 1; samples: 12384314; sampled slots: 99074512.

Actual CPI: 0.619216; DIP estimated CPI: 0.619216.

Unresolved: 0.0000% of all slots (included in finalized states).

| State | Slots | Share of all slots | Estimated CPI |
| --- | ---: | ---: | ---: |
| Base | 19984711 | 20.1714% | 0.124904 |
| Stall | 33076463 | 33.3854% | 0.206728 |
| FrontEnd | 20181272 | 20.3698% | 0.126133 |
| Misspeculation | 25831845 | 26.0731% | 0.161449 |
| Pending | 221 | 0.0002% | 0.000001 |

Top PCs by finalized non-Base slots:

| PC | Non-Base slots | Share of all slots (all states) |
| --- | ---: | ---: |
| 0xddc3c | 23260282 | 24.4395% |
| 0x7ae52 | 7656830 | 8.4967% |
| 0xddc10 | 3559412 | 4.5658% |
| 0x7ae48 | 3248612 | 3.9456% |
| 0xddc3a | 3160366 | 4.1518% |
| 0x7ae4c | 2862120 | 3.5554% |
| 0x7ae4a | 1911916 | 2.5964% |
| 0xddc38 | 1248535 | 2.2221% |
| 0x11bb8e | 1041493 | 1.0632% |
| 0x11bbce | 944999 | 0.9654% |

Auxiliary context: decodeStrandedSlots=1660538, readyBranchWaits=3989484. These are outside the DIP budget.
