# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-off-dd40f88746da09ac/xalancbmk/4478/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 11958353; committed instructions: 19999999; CPI: 0.597918.

### DIP

Samples: 11958353; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 20.8899% | 0.124905 |
| Stall | 33.8594% | 0.202452 |
| FrontEnd | 18.3847% | 0.109925 |
| Misspeculation | 26.8657% | 0.160635 |
| Pending | 0.0003% | 0.000002 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 11958353; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 21.5320% |
| Stalled | 69.2749% |
| Flushed | 4.0636% |
| Drained | 5.1295% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 2.5800% |
| DR_TLB | 0.0464% |
| DR_SQ | 0.0000% |
| FL_MB | 4.0994% |
| FL_EX | 0.0000% |
| FL_MO | 0.0466% |
| ST_L1 | 60.4427% |
| ST_TLB | 6.4188% |
| ST_LLC | 3.8242% |

Attribution: attributed=11958353.000784769654, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
