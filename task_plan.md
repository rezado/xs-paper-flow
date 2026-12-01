# xs-paper-flow Hawkeye MVP

## Scope and invariants
Build independent Python flow, preserve all reference checkouts/database, freeze fresh same-source baseline, implement Hawkeye, execute audited Full tiers, diagnose and test a measured adaptation, deliver honest Chinese report. OFF must be equivalent. No auto accept; unmeasured values null. node035 prohibited; <=24 per node, <=64 total, <=70% busy, >=100 GiB available, compile -j32. Native 20M+20M seed1 DiffTest mem-dedup TEA/DIP.

## Milestones
1. complete: inspect dependencies; build typed contracts, DB copy/migrations, scheduler, diagnostics, auditor, orchestrator, CLI and unittest; commit.
2. complete: isolated latest xs-dev plus 11 optimized commits; build/test; fresh baseline 145/145; registry and ingest.
3. complete: source-based paper spec and implementation plan; isolated faithful Hawkeye v1; GTest and Gate1.
4. in_progress: incremental 29 -> 55 -> 145 without duplicate jobs; actual diagnostics; falsifiable v2; repeat gates and tiers.
5. pending: DB knowledge, independent audit, final reports, cleanup and clean commits.

## Errors and blockers
- M1 first unit run: two NFS cleanup errors from unclosed SQLite connections; fixed with explicit contextmanager closure; all 30 tests passed on rerun.
- quota binary unavailable; using filesystem available capacity.

M2 execution notes: worktree initialization had not finished before first cherry attempt; no source changes applied, quit only task-owned empty sequencer and reran after completion. ThinLTO cherry is empty because already upstream; skipped with source verification. warmup_fingerprint is not a Git checkout; protected snapshot records that fact.
