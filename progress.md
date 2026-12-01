# Progress

2026-12-01: Started M1. Checked repository status/worktrees before first write. Read measurement and planning skills. No measurements completed yet.

M1 completed: 30/30 offline unittest pass; copied 18-table DB independently and added exactly 2 paper tables. Verified original DB SHA unchanged and all original table row counts retained. Fixed SQLite connection closure found by NFS cleanup tests. No GEM5 result claimed.

M2 in progress: isolated port head aeb5bb848d (10 nonempty cherries, ThinLTO already upstream). Clang19 ThinLTO fast build passed in 219.687s, binary f35fd356386a3995bc5963016805405374da6828323fab12017be89d5c5adcf4. Targeted GTests 2+5+25 pass, 1 existing disabled. Default REF smoke failed dedup attachment; retained logs; correct Phase3 normal-dedup REF succeeds. First native Full hmmer_nph3/7894 passed and independently audited. Remaining 144 queued across node033/030 max48, no reuse of historical performance. Source verification 7556/7556 exact.

Independent M1 audit confirms original 18 schemas and every row intact; found provenance, profile/INI binding, closure, orchestration and DB immutability gaps. Follow-up repairs and regression tests underway; no full signoff claimed. Native O3 group retirement overshoots nominal instruction limits: retain real raw counts and verify complete warmup+ROI blocks (20M target each), never hardcode the CPI denominator.

Baseline batch: all 145 distinct IDs have been submitted exactly once; at last checkpoint 130 returned success, 14 running, one normal run retained with old parser classification awaiting final reconciliation. No native reruns. Recovered SSH refusal using detached submission; tested reserved-before-submit recovery and duplicate worker rejection. Foundation audit repairs verified 42 tests; further DB aggregation verification running. Real CPI uses actual retirement counts; no performance gains claimed.

Foundation follow-up complete: 42/42 tests pass in 96.438s. Independent audit findings addressed: xs-perf adapter/build proof, actual checkpoint/profile/restorer and command/seed binding, specification-bound RP-only INI allowlist, complete raw dump/final-terminal validation, reserved launch recovery/orphan budgets, DB immutability and publication gate. Workload and benchmark CPI aggregates use actual raw denominators and canonical weights. Baseline has 144 normal native completions and only milc/30106 still active; one prior parser-only rejection is retained and will be reconciled after controller closes.
