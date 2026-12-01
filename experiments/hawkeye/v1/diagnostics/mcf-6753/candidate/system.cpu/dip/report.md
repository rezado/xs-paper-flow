# DIP analysis

CSV/config/latest-stats accounting checks passed for every run.

State shares include finalized resolved and unresolved slots; Pending is a separate, provisional bucket. Cause bits overlap and exclude pending. Unresolved slots are already included in the final states.

CPI estimates use slots / renameWidth * max(1, sample period) / committedInsts. Period > 1 retains sampling error. Actual CPI uses numCycles / committedInsts. PC tables include finalized resolved slots only, sorted by non-Base slots; tentative PCs are excluded.

## system.cpu

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v1-6ee925d1ec46a698/mcf/6753/m5out/system.cpu.dip.csv`

Width: 8; sample period: 1; samples: 32687465; sampled slots: 261499720.

Actual CPI: 1.634374; DIP estimated CPI: 1.634374.

Unresolved: 0.0000% of all slots (included in finalized states).

| State | Slots | Share of all slots | Estimated CPI |
| --- | ---: | ---: | ---: |
| Base | 19999825 | 7.6481% | 0.124999 |
| Stall | 77081835 | 29.4768% | 0.481762 |
| FrontEnd | 8830952 | 3.3770% | 0.055193 |
| Misspeculation | 155585830 | 59.4975% | 0.972412 |
| Pending | 1278 | 0.0005% | 0.000008 |

Top PCs by finalized non-Base slots:

| PC | Non-Base slots | Share of all slots (all states) |
| --- | ---: | ---: |
| 0x10fe2 | 40945234 | 15.7155% |
| 0x11002 | 32744343 | 12.6371% |
| 0x108f2 | 32495249 | 12.5664% |
| 0x108be | 10286691 | 4.0640% |
| 0x10e14 | 8922687 | 3.4398% |
| 0x10ffc | 7143706 | 2.7895% |
| 0x10d78 | 6999869 | 2.7159% |
| 0x10e20 | 6733253 | 2.6025% |
| 0x11762 | 5478516 | 2.1802% |
| 0x108da | 5225244 | 2.1381% |

Auxiliary context: decodeStrandedSlots=4965335, readyBranchWaits=965868. These are outside the DIP budget.
