# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-off-dd40f88746da09ac/gobmk_nngs/28380/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 9660812; committed instructions: 20000001; CPI: 0.483041.

### DIP

Samples: 9660812; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 25.5616% | 0.123473 |
| Stall | 3.4987% | 0.016900 |
| FrontEnd | 8.0040% | 0.038663 |
| Misspeculation | 62.9355% | 0.304004 |
| Pending | 0.0001% | 0.000001 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 9660812; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 26.0603% |
| Stalled | 48.7406% |
| Flushed | 24.8884% |
| Drained | 0.3107% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 0.1671% |
| DR_TLB | 0.0020% |
| DR_SQ | 0.0000% |
| FL_MB | 25.4501% |
| FL_EX | 0.0000% |
| FL_MO | 0.1358% |
| ST_L1 | 10.5943% |
| ST_TLB | 8.0485% |
| ST_LLC | 9.7107% |

Attribution: attributed=9660812.000674629584, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
