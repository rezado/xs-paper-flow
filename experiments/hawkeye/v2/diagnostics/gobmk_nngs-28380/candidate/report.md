# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-v2-l2-fd597ba03b144e09/gobmk_nngs/28380/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 10634590; committed instructions: 20000001; CPI: 0.531729.

### DIP

Samples: 10634590; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 23.2211% | 0.123474 |
| Stall | 2.9980% | 0.015941 |
| FrontEnd | 14.9714% | 0.079607 |
| Misspeculation | 58.8093% | 0.312707 |
| Pending | 0.0001% | 0.000001 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 10634590; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 23.8565% |
| Stalled | 45.2974% |
| Flushed | 23.6206% |
| Drained | 7.2254% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 1.7277% |
| DR_TLB | 0.0018% |
| DR_SQ | 0.0000% |
| FL_MB | 24.2148% |
| FL_EX | 0.0000% |
| FL_MO | 0.1301% |
| ST_L1 | 9.8840% |
| ST_TLB | 7.4044% |
| ST_LLC | 9.1038% |

Attribution: attributed=10634590.000738209113, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
