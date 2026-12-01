# DIP and TEA profile report

Source: `/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201/runs/paperflow-hawkeye-off-dd40f88746da09ac/mcf/6753/m5out`; latest statistics block.

DIP observes dispatch slots; TEA observes architectural retirement. Their stacks describe separate observation points and must not be added. Cause/event bits overlap and are observations, not removable cycle costs.

## system.cpu

Cycles: 28135243; committed instructions: 20000009; CPI: 1.406762.

### DIP

Samples: 28135243; period: 1. Pending is provisional; unresolved slots are included in finalized states. CPI estimates scale sampled slots by the period and retain sampling error.

| State | Share of all slots | Estimated CPI |
| --- | ---: | ---: |
| Base | 8.8856% | 0.124999 |
| Stall | 24.9253% | 0.350639 |
| FrontEnd | 3.8746% | 0.054506 |
| Misspeculation | 62.3133% | 0.876600 |
| Pending | 0.0012% | 0.000017 |

[DIP details and top PCs](system.cpu/dip/report.md) · [PC table](system.cpu/dip/pcs.csv) · [Admission context](system.cpu/dip/contexts.csv)

### TEA

Samples: 28135243; period: 1. State shares include all samples. Event weights overlap.

| State | Share of all samples |
| --- | ---: |
| Computing | 11.3216% |
| Stalled | 81.0941% |
| Flushed | 7.5843% |
| Drained | 0.0000% |

| Event | Share of all samples |
| --- | ---: |
| DR_L1 | 0.0000% |
| DR_TLB | 0.0000% |
| DR_SQ | 0.0000% |
| FL_MB | 7.7979% |
| FL_EX | 0.0000% |
| FL_MO | 0.0000% |
| ST_L1 | 71.5878% |
| ST_TLB | 54.5081% |
| ST_LLC | 16.1708% |

Attribution: attributed=28135243.001377679408, cancelled=0, pending=0, unresolved=0. These resolution counts are already part of the state stack.

PC-by-state breakdown unavailable (requires raw TEA CSV with sampled state).

Generate the image report manually with `python3 03_hotspots/profile_report.py <outdir> --plots`.
