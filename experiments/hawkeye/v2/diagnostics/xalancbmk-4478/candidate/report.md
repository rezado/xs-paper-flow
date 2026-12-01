# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v2-l2-fd597ba03b144e09/xalancbmk/4478/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 12384314; committed instructions: 20000004; CPI: 0.619216.

### DIP

Samples: 12384314; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 20.1714% | 0.124904 |
| Stall | 33.3854% | 0.206728 |
| FrontEnd | 20.3698% | 0.126133 |
| Misspeculation | 26.0731% | 0.161449 |
| Pending | 0.0002% | 0.000001 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 12384314; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 20.7592% |
| Stalled | 69.4212% |
| Flushed | 3.9304% |
| Drained | 5.8893% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 3.0896% |
| DR_TLB | 0.0656% |
| DR_SQ | 0.0000% |
| FL_MB | 3.9689% |
| FL_EX | 0.0000% |
| FL_MO | 0.0428% |
| ST_L1 | 60.8841% |
| ST_TLB | 7.4754% |
| ST_LLC | 7.8308% |

Attribution: attributed=12384314.000816145912, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
