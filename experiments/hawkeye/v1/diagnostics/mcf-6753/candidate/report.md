# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v1-6ee925d1ec46a698/mcf/6753/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 32687465; committed instructions: 19999991; CPI: 1.634374.

### DIP

Samples: 32687465; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 7.6481% | 0.124999 |
| Stall | 29.4768% | 0.481762 |
| FrontEnd | 3.3770% | 0.055193 |
| Misspeculation | 59.4975% | 0.972412 |
| Pending | 0.0005% | 0.000008 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 32687465; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 8.8779% |
| Stalled | 83.2093% |
| Flushed | 7.9127% |
| Drained | 0.0000% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 0.0000% |
| DR_TLB | 0.0000% |
| DR_SQ | 0.0000% |
| FL_MB | 8.0901% |
| FL_EX | 0.0000% |
| FL_MO | 0.0001% |
| ST_L1 | 75.1928% |
| ST_TLB | 59.2148% |
| ST_LLC | 51.2414% |

Attribution: attributed=32687465.001452982426, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
